"""Check a finite center or compare methods. See README.md for the numerical contract."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from fractions import Fraction
from functools import partial

if __package__:
    from . import geometry as geo
else:
    import geometry as geo

METHODS = ("dense-sorted", "sparse-sorted", "sparse-fused")
HERE = Path(__file__).resolve().parent
stopping = False


class Stopped(Exception):
    """The current center has no published result yet."""


def request_stop(*_):
    global stopping
    stopping = True


def canonical(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True, allow_nan=False).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _replace_synced_file(path, data):
    """The caller must synchronize the directory before acknowledging a group."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def publish(path, data):
    """Durable same-directory replacement. Only the locked run uses these names."""
    _replace_synced_file(path, data)
    sync_directory(path.parent)


def sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def checked_json(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("expected regular checkpoint")
    return json.loads(path.read_bytes())


def prior_comparison(path):
    """Load only passive paired evidence. The saved winner is never used."""
    if path.is_symlink() or not path.is_file():
        raise ValueError("expected a regular prior center report")
    data = path.read_bytes()
    report = json.loads(data)
    try:
        if report["schema"] != "center-comparison.v1" or report["profile"] != "jet":
            raise ValueError("reuse requires a jet comparison report")
        case, = report["cases"]
        measured = case["comparison"]["measured"]
        if set(measured) != {"action", "evidence"} or measured["action"] != "compare":
            raise ValueError("only passive measurements may be reused")
        evidence = measured["evidence"]
        if (not isinstance(evidence, dict)
                or not {"baseline", "oracle_sha256", "series"} <= evidence.keys()
                or not isinstance(evidence["series"], list)
                or any(not isinstance(run, dict) or not isinstance(run.get("name"), str)
                       or not isinstance(run.get("key"), dict) for run in evidence["series"])):
            raise ValueError("invalid prior comparison series")
    except (KeyError, TypeError) as exc:
        raise ValueError("prior report has no paired jet measurement") from exc
    return {"report_sha256": sha(data), "measured": measured}


class Checkpoints:
    def __init__(self, out, identity, keys):
        self.out = out
        self.start = time.perf_counter()
        self.done = {}
        self.total = len(keys)
        binding = out / "binding.json"
        if binding.exists():
            if checked_json(binding) != identity:
                raise ValueError("source, binary or fixture differs from checkpoint")
        else:
            if any(out.iterdir()):
                raise ValueError("refusing to initialize an occupied directory")
            publish(binding, canonical(identity))
        self.identity = sha(canonical(identity))
        # Checkpoints distinguish replay evidence, paired rounds and exported
        # artifacts. Those choices do not alter the measured native call.
        self.trial_binding = sha(canonical({k: v for k, v in identity.items()
                                            if k not in ("reuse_sha256", "rounds", "emit_folded")}))
        self.jet_count = sum(map(len, identity["blocks"].values()))
        keys = set(keys)
        self.parts = out / "partial"
        self.parts.mkdir(exist_ok=True)
        for path in self.parts.glob("*.json"):
            self._restore(path, keys)
        self.finished_jets = sum(len(v.get("errors", [])) for v in self.done.values())
        self.initial = len(self.done)
        self.progress("ready")

    def _restore(self, path, keys):
        item = checked_json(path)
        entry = item["entry"]
        key = entry["key"]
        if (key not in keys or key in self.done or path.name != key + ".json"
                or entry["run"] != self.identity or item["sha256"] != sha(canonical(entry))):
            raise ValueError("checkpoint coverage or digest mismatch")
        self.done[key] = entry["result"]

    def restore_jets(self, keys):
        """Recover an isolated producer's committed groups without resetting progress."""
        for key in keys:
            self._restore(self.parts / (key + ".json"), {key})
            self.finished_jets += len(self.done[key]["errors"])

    def progress(self, phase, failure=None):
        snap, event = self._snapshot(phase, failure)
        self._progress(snap, event)

    def _snapshot(self, phase, failure=None):
        snap = {"completed": len(self.done), "initialCompleted": self.initial,
                "total": self.total, "unit": "center_steps",
                "elapsedSeconds": round(time.perf_counter() - self.start, 6)}
        if failure:
            snap["failureCode"] = failure
        event = canonical({**snap, "phase": phase, "unixTime": time.time(),
                           "completed_jets": self.finished_jets,
                           "planned_jets": self.jet_count}) + b"\n"
        return snap, event

    def _progress(self, snap, events):
        publish(self.out / "progress.json", canonical(snap))
        with (self.out / "progress.jsonl").open("ab") as stream:
            stream.write(events)

    def _record(self, key, result):
        if key in self.done:
            raise RuntimeError("checkpoint already committed")
        entry = {"run": self.identity, "key": key, "result": result}
        return canonical({"entry": entry, "sha256": sha(canonical(entry))})

    def save(self, key, result):
        publish(self.parts / (key + ".json"), self._record(key, result))
        self.done[key] = result
        self.finished_jets += len(result.get("errors", []))
        self.progress(key)

    def save_jets(self, group, pool):
        # Commit every payload before publishing any of its manifests.
        # On failure, only fully written manifests can be recovered. A
        # payload without a manifest may be replaced on the next attempt.
        if not group:
            raise ValueError("empty jet group")
        payloads, records = {}, {}
        for key, count, payload, record in group:
            if (key in payloads or len(record["errors"]) != count
                    or len(payload) != count*geo.COLUMNS*geo.WIDTH):
                raise ValueError("invalid jet group coverage")
            if sha(payload) != record["sha256"]:
                raise ValueError("invalid jet group digest")
            payloads[key] = payload
            records[key] = self._record(key, record)
        for suffix, values in ((".q144", payloads), (".json", records)):
            paths = (self.parts / (k+suffix) for k in values)
            list(pool.map(_replace_synced_file, paths, values.values()))
            sync_directory(self.parts)
        # Keep every observation in completion order. Readers only need
        # one replacement of the live snapshot per durable group.
        events = bytearray()
        for key, count, _, record in group:
            self.done[key] = record
            self.finished_jets += count
            snap, event = self._snapshot(key)
            events.extend(event)
        self._progress(snap, events)


def jets_module():
    if __package__:
        from . import jet_inputs
    else:
        import jet_inputs
    return jet_inputs


def chart_driver():
    # Generated controls and literal jobs do not require any optional files.
    if __package__:
        from . import chart_driver as driver
    else:
        import chart_driver as driver
    return driver


def tensor_module():
    if __package__:
        from . import tensor_inputs
    else:
        import tensor_inputs
    return tensor_inputs


def projected_module():
    if __package__:
        from . import projected
    else:
        import projected
    return projected


def jet_binding(library):
    if library is not None:
        return chart_driver().binding(library)
    return {"method": "literal", "model": str(jets_module().MODEL_ERROR)}


def chart_keys(bounds, center):
    """An exact chart key lets a worker reuse its 320-bit polynomial."""
    module = jets_module()
    lo, hi = bounds
    results = []
    for i in range(lo, hi):
        _, m, k = geo.orbit()[i]
        (a, _, c, _), x, y = module._reduce(m, k, center)
        sheet = module._representative(-c % module.LEVEL, a % module.LEVEL)
        results.append(((sheet, *module._chart_center(x, y)), i))
    return results


def partition(count, center):
    # Cover every original wire row exactly once. Limit replay on a stopped
    # block to 64 jets, and keep enough ready blocks to use the whole guest.
    geo.orbit()
    jets_module()
    workers = min(count, len(os.sched_getaffinity(0)))
    width = math.ceil(count / workers)
    size = min(64, width)
    groups = {}
    if count <= workers:
        return {f"jet-{i}": [i] for i in range(count)}, None
    ranges = [(i, min(count, i+width)) for i in range(0, count, width)]
    for chunk in geo.ordered_blocks(ranges, partial(chart_keys, center=center)):
        for chart, index in chunk:
            groups.setdefault(chart, []).append(index)
    bins = []
    for group in sorted(groups.values(), key=len, reverse=True):
        for i in range(0, len(group), size):
            piece = group[i:i+size]
            if not bins or len(bins[-1]) + len(piece) > size:
                bins.append([])
            bins[-1].extend(piece)
    if sorted(i for block in bins for i in block) != list(range(count)):
        raise ValueError("non-exhaustive chart partition")
    return {f"jet-{i}": numbers for i, numbers in enumerate(bins)}, len(groups)


def jet_part(numbers, center):
    from flint import ctx
    ctx.prec = 320
    ctx.threads = 1
    module = jets_module()
    start = time.perf_counter()
    payload = bytearray()
    errors = []
    for i in numbers:
        index, m, k = geo.orbit()[i]
        values, error = geo.quantize(module.jet(index, m, k, center), module.MODEL_ERROR)
        payload.extend(geo.encode(values))
        errors.append(str(error))
    return payload, {"errors": errors, "sha256": sha(payload), "seconds": time.perf_counter() - start}


def generate_jets(state, blocks, center):
    # Each flushed block is independent. If stopped, finish active blocks,
    # skip undispatched ones and reconstruct the same ordered prefix at resume.
    remaining = [(name, bounds) for name, bounds in blocks.items() if name not in state.done]
    if not remaining or stopping:
        return

    # ThreadPoolExecutor starts threads on first submission. All compute
    # workers have forked before the coordinator receives the first group.
    with ThreadPoolExecutor(max_workers=min(len(remaining), len(os.sched_getaffinity(0)))) as pool:
        def commit(results):
            group = [(remaining[i][0], len(remaining[i][1]), data, record)
                     for i, (data, record) in results]
            state.save_jets(group, pool)

        geo.process_blocks(remaining, lambda item: jet_part(item[1], center), commit,
                           lambda: stopping, grouped=True)


def collect_jets(state, blocks, *, contiguous=False):
    stride = geo.COLUMNS * geo.WIDTH
    values = bytearray(state.jet_count * stride)
    errors = [None] * state.jet_count
    for key, numbers in blocks.items():
        record = state.done[key]
        path = state.parts / (key + ".q144")
        if path.is_symlink() or not path.is_file() or path.stat().st_size != len(numbers)*stride:
            raise ValueError("invalid jet block")
        if contiguous:
            # The Cartesian producer stores consecutive wire runs. Read
            # directly into the final matrix, including on partial recovery.
            begin, end = numbers[0], numbers[-1] + 1
            if not 0 <= begin < end <= state.jet_count or numbers != list(range(begin, end)):
                raise ValueError("expected consecutive Cartesian wires")
            saved = memoryview(values)[begin*stride:end*stride]
            with path.open("rb") as source:
                if source.readinto(saved) != len(saved):
                    raise ValueError("short Cartesian jet block")
        else:
            saved = path.read_bytes()
        if sha(saved) != record["sha256"] or len(record["errors"]) != len(numbers):
            raise ValueError("incorrect orbit sample on resume")
        if contiguous:
            errors[begin:end] = map(int, record["errors"])
        else:
            for pos, index in enumerate(numbers):
                values[index*stride:(index+1)*stride] = saved[pos*stride:(pos+1)*stride]
                errors[index] = int(record["errors"][pos])
    if any(e is None or e < 0 for e in errors):
        raise ValueError("missing or invalid enclosure radius")
    if contiguous:
        chart_driver().check_errors(errors)
    return values, errors


def analytic_error(masks, count, seed, distinct, outer, terms=None, *, producer=None, compact=False):
    """Split the chart-model allowance from input and fixed-point errors."""
    by_norm = {}
    if terms is None:
        occurrences = sum(len(masks[p]) for p, _ in geo.labels(len(masks), count, seed, distinct))
    else:
        for p, x, y, _ in terms:
            norm = x*x + y*y
            # The compact control has checked every local support and
            # the entire Cartesian permutation before charging terms.
            by_norm[norm] = by_norm.get(norm, 0) + (geo.SUPPORT if compact else len(masks[p]))
        occurrences = sum(by_norm.values())
    tail = None
    if terms is not None:
        tail = 0
        for norm, multiplicity in by_norm.items():
            # Compute an exact upward rational bound on sqrt(norm)/128.
            # Round each group outward before adding, avoiding a product of
            # unrelated large denominators across many different points.
            square = norm << 64
            root = math.isqrt(square)
            radius = Fraction(root + (root*root < square), 128 << 32)
            tail += math.ceil(jets_module().taylor_tail(radius) * multiplicity * (1 << geo.ERROR_BITS))
    return _charge_error(occurrences, tail, outer, producer)


def _charge_error(occurrences, tail, outer, producer):
    """Apply the model allowance and an optional outward-rounded Taylor tail."""
    per_jet = producer["model"] if producer else jets_module().MODEL_ERROR
    supplied = Decimal(per_jet) * occurrences
    units = Fraction(supplied) * (1 << geo.ERROR_BITS)
    combined = int(outer["error_numerator"])
    if combined < units or outer["error_denominator_bits"] != geo.ERROR_BITS:
        raise ArithmeticError("jet model allowance missing from outer bound")
    scope = {
        "charged_jet_occurrences": occurrences,
        "model_allowance_per_jet": per_jet,
        "model_allowance_total": format(supplied, "e"),
        "remaining_radius_upper_numerator": str(combined - math.floor(units)),
        "remaining_radius_denominator_bits": geo.ERROR_BITS,
        "scope": "Absolute error of the signed finite degree-105 sum on |4v| <= 1",
        "includes": ["chart truncation and DFT alias", "input balls", "Q144 and outward rounding"],
        "excludes": ["Taylor terms above degree 105", "unselected rows", "outer quadrature"],
    }
    if producer and producer["method"] == "chart-fixed":
        scope["includes"] = ["Cartesian Fourier alias and secondary chart tail",
                             "320-bit input balls and Q180 transport", "Q144 and outward rounding"]
    if tail is not None:
        scope.update(scope="Absolute error of the signed normalized analytic evaluations in this plan",
                     finite_error_numerator=str(combined), taylor_tail_upper_numerator=str(tail),
                     excludes=["unlisted terms or centers", "outer quadrature"])
        scope["includes"].append("Taylor terms above degree 105")
        outer["error_numerator"] = str(combined + tail)
    return scope


def schedule_arguments(case, directory):
    return [directory / "terms.le"] if case["labels"] == "plan" else []


def native_call(config, case, result, request, answer, method):
    labels = case["labels"]
    fields = ("real", "imag", "denominator_bits")
    reader = "serial" if method.endswith("-serial") or config.reader == "serial" else "parallel"
    trial = subprocess.run(
        [config.binary, "run", *method.removesuffix("-serial").split("-"), request, answer,
         request.parent, str(case["seed"]), str(case["records"]), reader, labels,
         *schedule_arguments(case, request.parent)],
        check=True, stdout=subprocess.PIPE)
    stats = json.loads(trial.stdout)
    factor = 4 if method == "folded-fused" else 1
    if (stats["reader"] != reader or stats["labels"] != labels
            or stats["rows"] != case["rows"] or stats["columns"] != geo.COLUMNS
            or stats["patterns"] != case["patterns"] or stats["outer_records"] != case["records"]
            or stats["terms"] != result["nonzeros"] or stats["schedule_bytes"] != result["schedule_bytes"]
            or stats["effective_terms"] * factor != result["nonzeros"]):
        raise ArithmeticError("native shape or coverage mismatch")
    observed = canonical({k: stats.pop(k) for k in fields})
    return stats, observed


def compare(config, state, case, result, request, answer, expected, outer):
    """Run each implementation against exactly the same checked target."""
    fields = ("real", "imag", "denominator_bits")
    suffix = canonical({k: outer[k] for k in fields})
    target = expected + suffix
    generation = result["prepare_seconds"] + result["oracle_seconds"]
    methods = METHODS + (("sparse-fused-serial",) if config.reader == "compare" else ())
    labels = case["labels"]
    if labels in ("distinct", "plan"):
        methods += ("folded-fused",)

    def invoke(method):
        if stopping:
            raise Stopped()
        begin = time.perf_counter()
        stats, observed = native_call(config, case, result, request, answer, method)
        payload = answer.read_bytes()
        actual = payload + observed
        if len(payload) != len(expected) or actual != target:
            raise ArithmeticError("native result disagrees with exact independent control")
        answer.unlink()
        elapsed = time.perf_counter() - begin
        stats.update(method=method, measured_call_seconds=elapsed,
                     prepared_through_check_seconds=generation + elapsed)
        result["trials"].append(stats)
        return actual

    def retain(method, i, _actual):
        result["trials"][-1]["round"] = i + 1
        state.progress(f'{case["name"]}.{method}.{i+1}')

    if config.comparator:
        if __package__:
            from ..choice import Trial
        else:
            sys.path.insert(0, str(HERE.parent))
            try:
                from choice import Trial
            finally:
                sys.path.pop(0)
        trial = Trial(
            comparator=config.comparator,
            inputs=canonical([case, result["input_sha256"], outer]),
            versions={"binding": state.trial_binding, "filesystem": request.stat().st_dev},
            shape=f'{case["rows"]}x{geo.COLUMNS}, {case["patterns"]} patterns, {case["records"]} labels',
            meaning="Q144 signed LE 192-bit coefficients, exact Q879 complex sum",
            scope="CPU launch, validated request, contraction, routing, evaluation, synced output and exact comparison",
            implementations={method: partial(invoke, method) for method in methods},
            baseline="sparse-fused", oracle=target, verify=lambda exact: exact)
        if config.prior is None:
            comparison = trial.compare(config.rounds, retain=retain)
            result["comparison"] = comparison
            measured = comparison["measured"]
        else:
            result["reuse"] = {"report_sha256": config.prior["report_sha256"]}
            measured = config.prior["measured"]
        state.progress(case["name"] + ".dispatch")
        started = time.perf_counter()
        name, actual = trial.execute(measured)
        dispatched = time.perf_counter() - started
        # A fresh checked invocation is distinct from measurements used to select it.
        result["executed"] = {"method": name, "sha256": sha(actual), "dispatch_seconds": dispatched,
                              "trial": result["trials"].pop()}
    elif config.method:
        started = time.perf_counter()
        actual = invoke(config.method)
        result["executed"] = {"method": config.method, "sha256": sha(actual),
                              "dispatch_seconds": time.perf_counter() - started,
                              "trial": result["trials"].pop()}
    else:
        for i in range(config.rounds):
            pivot = i % len(methods)
            for method in methods[pivot:] + methods[:pivot]:
                retain(method, i, invoke(method))


def export_folded(config, case, request, answer, expected, outer):
    """Produce an ordinary, independently checked operation 3 input."""
    folded = request.with_name("folded")
    start = time.perf_counter()
    trial = subprocess.run([config.binary, "fold", request, folded], stdout=subprocess.PIPE)
    elapsed = time.perf_counter() - start
    if trial.returncode == 3:
        if folded.exists() or json.loads(trial.stdout) != {"eligible": False, "reason": "component_bound"}:
            raise ArithmeticError("unexpected folded export failure")
        return {"eligible": False, "reason": "component_bound", "export_call_seconds": elapsed}
    trial.check_returncode()
    export = json.loads(trial.stdout)
    if (not export["eligible"] or export["input_bytes"] != folded.stat().st_size
            or export["rows"] != geo.ROWS // 2 or export["patterns"] != case["patterns"]
            or export["columns"] != geo.COLUMNS or export["terms"] * 4 != geo.SUPPORT * case["patterns"]):
        raise ArithmeticError("folded input coverage mismatch")
    # Reopen the serialized bytes through the ordinary sparse reader. Check
    # the independent expected coefficients and exact signed sum from the
    # original, uncompressed calculation before publishing either artifact.
    check = subprocess.run(
        [config.binary, "run", "sparse", "fused", folded, answer, request.parent,
         str(case["seed"]), str(case["records"]), "parallel", case["labels"],
         *schedule_arguments(case, request.parent)],
        check=True, stdout=subprocess.PIPE)
    actual = json.loads(check.stdout)
    if (answer.read_bytes() != expected
            or any(actual[k] != outer[k] for k in ("real", "imag", "denominator_bits"))
            or any(actual[k] != export[k] for k in ("rows", "columns", "patterns", "terms"))
            or actual["outer_records"] != case["records"] or actual["labels"] != case["labels"]):
        raise ArithmeticError("folded tile disagrees with original exact oracle")
    export.update(input_sha256=file_sha(folded), response_sha256=sha(expected),
                  export_call_seconds=elapsed, folded_replay_seconds=actual["native_seconds"])
    os.replace(folded, config.out / "center.folded.request")
    publish(config.out / "center.folded.expected", expected)
    export["checked_export_seconds"] = time.perf_counter() - start
    return export


def run_case(config, state, case, jets, last):
    if config.method == "projected":
        # Only a complete signed plan can use the grouped answer format.
        # The supplied program sees no provisional result after a soft stop.
        def phase(name):
            if stopping:
                raise Stopped()
            state.progress(case["name"] + "." + name)

        return projected_module().run(config, case, jets, phase)
    seed, rows, patterns, count = (case[k] for k in ("seed", "rows", "patterns", "records"))
    research = config.research
    n = research.n if research else jets_module().ODDFAC if jets is not None else 1009
    terms = research.terms if research else None
    distinct = case["labels"] == "distinct"
    parallel = distinct or (research is not None and patterns > 1)
    compact = config.method == "tensor-fused"
    with tempfile.TemporaryDirectory(dir=config.out) as scratch:
        directory = Path(scratch)
        request = directory / "input"
        answer = directory / "actual"
        state.progress(case["name"] + ".prepare")
        begin = time.perf_counter()
        ids = geo.distinct_charts(patterns, n) if distinct else None
        if compact:
            masks = tensor_module().encode(research)
        else:
            masks = geo.supports(rows, patterns, n, chart_ids=ids,
                                 characters=research.characters if research else None, parallel=parallel)
        support_seconds = time.perf_counter() - begin
        if stopping:
            raise Stopped()
        schedule_bytes = 0
        if terms is not None:
            with (directory / "terms.le").open("xb") as stream:
                for term in terms:
                    stream.write(geo.TERM.pack(*term))
                schedule_bytes = stream.tell()
            if schedule_bytes != count * geo.TERM.size:
                raise ArithmeticError("incomplete evaluation schedule")
        with request.open("xb") as stream:
            if compact:
                tensor_module().write_header(stream, patterns, masks)
            else:
                geo.write_header(stream, rows, masks)
            if jets is None:
                stream.flush()
                subprocess.run([config.binary, "fixture", str(rows), str(seed)],
                               check=True, stdout=stream)
            else:
                stream.write(jets[0])
            stream.flush()
            os.fsync(stream.fileno())
        request_digest = file_sha(request)
        generation = time.perf_counter() - begin
        result = {**case, "schedule_bytes": schedule_bytes,
                  "nonzeros": geo.SUPPORT*patterns if compact else sum(map(len, masks)),
                  "input_bytes": request.stat().st_size, "input_sha256": request_digest,
                  "prepare_seconds": generation, "support_seconds": support_seconds,
                  "trials": []}
        if compact:
            if stopping:
                raise Stopped()
            state.progress(case["name"] + ".contract")
            start = time.perf_counter()
            stats, observed = native_call(config, case, result, request, answer, config.method)
            elapsed = time.perf_counter() - start
        state.progress(case["name"] + ".oracle")
        start = time.perf_counter()
        if compact:
            outer, response, checked = tensor_module().verify(
                research, masks, jets, config.jet_library, answer, observed, canonical)
        else:
            if research:
                geo.verify_plan_supports(research, masks, parallel=parallel)
            expected, outer = geo.oracle(rows, masks, count, seed, jets, distinct=distinct,
                                         parallel=parallel, terms=terms)
        if jets is not None:
            outer["error_scope"] = analytic_error(masks, count, seed, distinct, outer, terms,
                                                   producer=config.jet_binding, compact=compact)
        verification = time.perf_counter() - start
        result.update(outer=outer, oracle_seconds=verification)
        if compact:
            # One checked native dispatch. The coefficient comparison and
            # overlapping digest are both included in oracle_seconds.
            stats.update(method=config.method, measured_call_seconds=elapsed,
                         prepared_through_check_seconds=generation + elapsed + verification)
            result["response_sha256"] = response
            result["executed"] = dict(method=config.method, sha256=checked,
                                      dispatch_seconds=elapsed, trial=stats)
        else:
            result["response_sha256"] = sha(expected)
            if not research:
                result.update(n=n, chart_ids=ids if distinct else list(range(patterns)))
            compare(config, state, case, result, request, answer, expected, outer)
        if last:
            if config.emit_folded:
                if stopping:
                    raise Stopped()
                state.progress(case["name"] + ".export")
                result["folded_export"] = export_folded(config, case, request, answer, expected, outer)
            # Only the original operation 3 can also serve as a GPU tile.
            os.replace(request, config.out / "center.request")
            destination = config.out / "center.expected"
            if compact:
                # The native writer already synced this private file. Every
                # byte matched the independent result. A recovered run checks
                # the final file against the same digest before reporting.
                os.replace(answer, destination)
                sync_directory(config.out)
            else:
                publish(destination, expected)
        return result


def median(case, method, metric):
    return statistics.median(t[metric] for t in case["trials"] if t["method"] == method)


def forecast(first, second, held):
    # Keep the two axes separate. Row count stays fixed. Only sorting has the
    # n log n term. The model is published before the held input is constructed.
    def grow(left, right, field):
        size = (held[field] - second[field]) / (second[field] - first[field])
        return right + max(0, right - left) * size

    predictions = {}
    for method in (t["method"] for t in first["trials"] if t["round"] == 1):
        def mid(field):
            return median(second, method, field)
        contract = grow(median(first, method, "contract_seconds"),
                        mid("contract_seconds"), "patterns")
        evaluate = grow(median(first, method, "evaluate_seconds"),
                        mid("evaluate_seconds"), "records")
        route = mid("routing_seconds")
        if method.endswith("sorted"):
            def cost(case):
                return case["records"] * math.log2(case["records"])
            route *= cost(held) / cost(second)
        other = max(0, mid("measured_call_seconds") - mid("contract_seconds")
                    - mid("evaluate_seconds") - mid("routing_seconds"))
        setup = grow(first["prepare_seconds"], second["prepare_seconds"], "patterns")
        check = grow(first["oracle_seconds"], second["oracle_seconds"], "records")
        predictions[method] = {"contract_seconds": contract,
                               "measured_call_seconds": other + route + evaluate + contract,
                               "prepared_through_check_seconds": setup+check+other+route+evaluate+contract}
    return predictions


def plan(config):
    if config.profile == "jet":
        count = config.samples
        if config.jet_library:
            if not config.research or count != geo.ROWS:
                raise ValueError("Cartesian charts require a complete supplied plan")
            blocks, charts = chart_driver().partition(), None
        else:
            blocks, charts = partition(count, config.center)
        if config.research:
            if config.method == "projected":
                plans = config.research
                return blocks, [dict(name="jets", seed=1, rows=count, patterns=plans.characters,
                                     records=plans.count, labels="plan", distinct_charts=charts,
                                     plan_sha256=plans.terms[0][0])]
            return blocks, [dict(name="jets", seed=1, rows=count, patterns=len(config.research.characters),
                                 records=len(config.research.terms), labels="plan", distinct_charts=charts,
                                 plan_sha256=config.research.sha256)]
        return blocks, [dict(name="jets", seed=19, rows=count, patterns=config.patterns or 8,
                            records=config.patterns or 512, labels="distinct" if config.patterns else "repeated",
                            distinct_charts=charts)]
    smoke = config.profile == "smoke"
    rows = 513 if smoke else geo.ROWS
    sizes = ((2, 31), (4, 127), (7, 257)) if smoke else ((3, 512), (24, 8192), (48, 32768))
    if config.profile == "diversity":
        sizes = ((64, 64), (256, 256), (1024, 1024))
    return {}, [dict(name=name, seed=seed, rows=rows, patterns=p, records=n,
                     labels="distinct" if config.profile == "diversity" else "repeated")
                for name, seed, (p, n) in zip(("sparse", "heavy", "held"), (11, 17, 29), sizes)]


def run(config):
    begin_partition = time.perf_counter()
    blocks, cases = plan(config)
    partition_seconds = time.perf_counter() - begin_partition
    owner_files = [Path(__file__), Path(geo.__file__), config.binary]
    if config.method == "tensor-fused":
        owner_files.append(Path(tensor_module().__file__))
    elif config.method == "projected":
        owner_files.extend(projected_module().dependencies(config.binary, config.jet_library))
    identity = {"schema": "center-comparison.v1", "profile": config.profile,
                "rounds": config.rounds, "cases": cases, "blocks": {k: list(v) for k, v in blocks.items()},
                "python": sys.version, "reader": config.reader, "emit_folded": config.emit_folded}
    if blocks:
        import flint
        owner_files.append(Path(jets_module().__file__))
        config.jet_binding = jet_binding(config.jet_library)
        identity.update(flint=flint.__version__, jet=config.jet_binding, model=config.jet_binding["model"])
    if config.comparator:
        owner_files.extend((config.comparator, HERE.parent / "choice.py"))
        identity.update(comparator="vm-performance", affinity=sorted(os.sched_getaffinity(0)),
                        omp={k: os.getenv(k) for k in ("OMP_NUM_THREADS", "OMP_PLACES", "OMP_PROC_BIND")})
    identity["digests"] = [file_sha(f) for f in owner_files]
    if config.prior is not None:
        identity["reuse_sha256"] = config.prior["report_sha256"]
    if config.method:
        identity["method"] = config.method
    keys = list(blocks) + [c["name"] for c in cases]
    if not blocks:
        keys.append("forecast")
    state = Checkpoints(config.out, identity, keys)
    generation = 0.0
    try:
        if blocks:
            start = time.perf_counter()
            if config.jet_library:
                chart_work = chart_driver().generate(state, blocks, config.center, config.jet_library,
                                                     config.jet_binding, lambda: stopping)
            else:
                generate_jets(state, blocks, config.center)
            generation = time.perf_counter() - start
        collect_start = time.perf_counter()
        jets = (collect_jets(state, blocks, contiguous=bool(config.jet_library))
                if blocks and not stopping else None)
        collect_seconds = time.perf_counter() - collect_start
        input_seconds = time.perf_counter() - begin_partition
        for i, case in enumerate(cases):
            if stopping:
                break
            key = case["name"]
            if key == "held" and "forecast" not in state.done:
                state.save("forecast", forecast(state.done["sparse"], state.done["heavy"], case))
            if key in state.done:
                continue
            data = run_case(config, state, case, jets, i == len(cases) - 1)
            if blocks:
                if config.jet_library:
                    data["chart_invocation"] = chart_work
                    # Count only a complete layout. A partial call can share
                    # charts with the retained rows, so counts cannot be added.
                    if chart_work["rows"] == geo.ROWS:
                        data["distinct_charts"] = chart_work["charts"]
                data["generation_last_invocation_seconds"] = generation
                data["partition_seconds"] = partition_seconds
                data["collect_seconds"] = collect_seconds
                data["resumed_blocks"] = state.initial
                data["cold_input_seconds"] = None if state.initial else input_seconds
                for trial in data["trials"]:
                    trial["cold_through_check_seconds"] = (
                        None if state.initial else input_seconds + trial["prepared_through_check_seconds"])
                if "executed" in data:
                    data["executed"]["cold_through_check_seconds"] = (
                        None if state.initial else input_seconds + data["prepare_seconds"]
                        + data["oracle_seconds"] + data["executed"]["dispatch_seconds"])
            state.save(key, data)
        if len(state.done) != state.total:
            if not stopping:
                raise RuntimeError("incomplete checkpoint coverage")
            state.progress("saved")
            return 75
        last = state.done[cases[-1]["name"]]
        if (file_sha(config.out / "center.request") != last["input_sha256"]
                or file_sha(config.out / "center.expected") != last["response_sha256"]):
            raise ValueError("retained request or answer corrupted")
        if config.emit_folded and last["folded_export"]["eligible"]:
            folded = last["folded_export"]
            if (file_sha(config.out / "center.folded.request") != folded["input_sha256"]
                    or file_sha(config.out / "center.folded.expected") != last["response_sha256"]
                    or folded["response_sha256"] != last["response_sha256"]):
                raise ValueError("retained folded request or answer corrupted")
        result = {"schema": identity["schema"], "profile": config.profile,
                  "binding_sha256": state.identity,
                  "input_kind": ("level-90-research-center" if config.research else
                                 "exact-geometric-control" if not blocks else
                                 "level-90-full-center" if config.samples == geo.ROWS
                                 else "level-90-sampled-jets"),
                  "outer_kind": ("research-plan" if config.research else
                                 "distinct-pattern-per-dyadic-record" if last["labels"] == "distinct"
                                 else "deterministic-dyadic-fixture"),
                  "cases": [state.done[c["name"]] for c in cases]}
        if blocks:
            result["generation"] = {"method": config.jet_binding["method"],
                                    "rows": config.samples, "total_rows": geo.ROWS,
                                    "distinct_charts": last["distinct_charts"],
                                    "blocks": len(blocks),
                                    "partition_seconds": last["partition_seconds"],
                                    "collect_seconds": last["collect_seconds"],
                                    "resumed_blocks": last["resumed_blocks"],
                                    "cold_input_seconds": last["cold_input_seconds"],
                                    "model_error_per_jet": identity["model"],
                                    "generation_last_invocation_seconds": last["generation_last_invocation_seconds"],
                                    "aggregate_shard_seconds": (None if config.jet_library else
                                                                sum(state.done[k]["seconds"] for k in blocks))}
            if config.jet_library:
                result["generation"].update(library_sha256=config.jet_binding["library_sha256"],
                                            chart_invocation=last["chart_invocation"])
        else:
            result["held_out"] = {
                method: {metric: {"predicted": prediction,
                                  "observed": median(last, method, metric),
                                  "relative_error": prediction / median(last, method, metric) - 1}
                         for metric, prediction in values.items()}
                for method, values in state.done["forecast"].items()}
        encoded = canonical(result)
        publish(config.out / "report.json", encoded)
        state.progress("completed")
        print(json.dumps({"status": "completed", "profile": config.profile,
                          "report": str(config.out / "report.json"), "sha256": sha(encoded),
                          "verified_cases": len(cases), "resumed_steps": state.initial}))
        return 0
    except Stopped:
        state.progress("saved")
        return 75
    except Exception as exc:
        # A group stop reaches both this coordinator and the native program.
        # An unrelated native crash must still surface during a requested stop.
        if (stopping and isinstance(exc, subprocess.CalledProcessError)
                and exc.returncode in (-signal.SIGINT, -signal.SIGTERM)):
            state.progress("saved")
            return 75
        state.progress("failed", type(exc).__name__)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path, help="compiled contract executable")
    parser.add_argument("--out", required=True, type=Path, help="dedicated directory, also used for resume")
    parser.add_argument("--profile", choices=("smoke", "benchmark", "diversity", "jet"), default="smoke",
                        help="public controls, many repeated labels, unique labels or analytic jets")
    parser.add_argument("--samples", type=int, help="physical jets, default 256 or all 64512 with --patterns or --plan")
    parser.add_argument("--plan", type=Path,
                        help="jet only, private level90-plan.v1 JSON describing one complete analytic center, "
                             "its character transformations and signed dyadic terms")
    parser.add_argument("--jet-library", type=Path,
                        help="opt in to the staged fixed Cartesian library for a complete --plan")
    parser.add_argument("--patterns", type=int,
                        help="jet only, distinct character patterns used once each on the complete orbit, "
                             "positive power of two fitting u32 total indices, e.g. 1024. "
                             "Omit for 8 patterns with 512 repeated labels")
    parser.add_argument("--emit-folded", action="store_true",
                        help="export the last complete orbit as an additional checked dyadic-folded tile")
    parser.add_argument("--comparator", type=Path, help="vm-performance for paired selection and checked dispatch")
    parser.add_argument("--method", choices=("sparse-fused", "folded-fused", "tensor-fused", "projected"),
                        help="execute a single checked route for a declared plan. With --jet-library, "
                             "projected retains signed sums per group instead of per-character coefficients. "
                             "It uses project-cpu beside --binary and libproject_oracle.so beside --jet-library.")
    parser.add_argument("--reuse", type=Path,
                        help="prior paired jet report.json, requires --comparator. Recompute the oracle "
                             "and dispatch one checked method, falling back to sparse-fused on mismatch")
    parser.add_argument("--reader", choices=("parallel", "serial", "compare"), default="parallel",
                        help="private row copy method, or add a serial-read control to paired trials")
    parser.add_argument("--rounds", type=int, help="eight paired rounds with --comparator, else three for benchmark/diversity and one for smoke/jet")
    config = parser.parse_args()
    if config.jet_library and not config.plan:
        parser.error("--jet-library requires --plan")
    if config.method and (not config.plan or config.comparator or config.rounds is not None
                          or config.reuse or config.reader == "compare"):
        parser.error("--method requires --plan without comparisons, reuse or rounds")
    compact = config.method in ("tensor-fused", "projected")
    if compact and (not config.jet_library or config.reader != "parallel" or config.emit_folded):
        parser.error(f"{config.method} requires the fixed library and parallel reader without tile export")
    if config.reuse and (config.profile != "jet" or not config.comparator):
        parser.error("--reuse requires --profile jet and --comparator")
    if config.reuse and config.rounds is not None:
        parser.error("--rounds applies only to new measurements")
    config.prior = prior_comparison(config.reuse) if config.reuse else None
    config.research = None
    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    if config.plan:
        if config.profile != "jet" or config.patterns is not None or config.samples not in (None, geo.ROWS):
            parser.error("--plan requires a full jet center without --patterns")
        if config.plan.is_symlink() or not config.plan.is_file():
            parser.error("expected a regular private plan")
        if config.method == "projected":
            config.research = projected_module().load(config.plan, config.jet_library)
        else:
            config.research = geo.parse_plan(config.plan.read_bytes(), compact=compact)
        config.samples = geo.ROWS
    if config.profile == "jet":
        module = jets_module()
        config.center = module.validate_center(config.research.center if config.research else (module.X0, module.Y0))
    if config.profile != "jet" and (config.samples is not None or config.patterns is not None):
        parser.error("--samples and --patterns are specific to the jet profile")
    if config.patterns is not None:
        n = config.patterns
        if n < 1 or n & (n - 1) or n * geo.SUPPORT >= 1 << 32:
            parser.error("--patterns must be a positive power of two fitting the u32 support offsets")
        if config.samples is not None and config.samples != geo.ROWS:
            parser.error("--patterns requires all 64512 rows")
        config.samples = geo.ROWS
    if config.samples is None:
        config.samples = 256
    if config.emit_folded and (config.profile == "smoke" or
                               (config.profile == "jet" and config.samples != geo.ROWS)):
        parser.error("--emit-folded requires a complete 64512-row orbit")
    if config.rounds is None:
        config.rounds = 8 if config.comparator else (3 if config.profile in ("benchmark", "diversity") else 1)
    if config.comparator and (config.rounds < 8 or config.rounds % 2):
        parser.error("paired comparison requires at least eight rounds and an even count")
    if config.rounds < 1 or not 8 <= config.samples <= geo.ROWS:
        parser.error("use positive rounds and a valid HNF sample count in 8..64512")
    if config.prior is not None:
        config.rounds = 0
    config.binary = config.binary.resolve(strict=True)
    config.out.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(config.out, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return run(config)
    finally:
        os.close(fd)


if __name__ == "__main__":
    raise SystemExit(main())
