"""Evaluate ordered private level-90 plans with one active center at a time."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
if __package__:
    from . import geometry as geo, qualify as q
    from ..managed import BOOTSTRAP
else:
    import geometry as geo
    import qualify as q
    sys.path.insert(0, str(HERE.parent))
    try:
        from managed import BOOTSTRAP
    finally:
        sys.path.pop(0)


STEPS = geo.ROWS + 1
VALUE_BITS = geo.Q + 7 * geo.DEGREE
PART = re.compile(r"partial/jet-[0-9]+\.(?:json|q144)")
FIXED = {"binding.json", "progress.json", "progress.jsonl", "partial/jets.json",
         "report.json", "center.request", "center.expected"}
stopping = False


def request_stop(*_):
    global stopping
    stopping = True


def require(condition, message):
    if not condition:
        raise ValueError(message)


def regular(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "unexpected shared or nonregular state file")
    return info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns


def directory(path):
    require(stat.S_ISDIR(path.lstat().st_mode), "unexpected state directory")


def read(path):
    regular(path)
    return json.loads(path.read_bytes())


def envelope(entry):
    return {"entry": entry, "sha256": q.sha(q.canonical(entry))}


def unpack(path):
    obj = read(path)
    require(obj == envelope(obj["entry"]), "partial digest mismatch")
    return obj["entry"]


def parse_batch(raw, *, compact=False):
    def decode_object(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "duplicate batch or plan field")
        if obj.get("schema") != "level90-plan.v1":
            return obj
        # JSON decodes bottom up. Retain only the immutable payload and
        # validated counts as each center closes, so its character and term
        # dictionaries can be released before the next center is decoded.
        _, _, characters, terms = geo.plan_fields(obj, compact=compact)
        payload = q.canonical(obj)
        return payload, q.sha(payload), len(characters), len(terms)

    data = json.loads(raw.decode("utf-8"), object_pairs_hook=decode_object)
    # Only decode_object can produce a tuple. Arrays on the wire are lists.
    require(type(data) is dict and set(data) == {"schema", "plans"}
            and data["schema"] == "level90-batch.v1" and type(data["plans"]) is list
            and data["plans"] and all(type(plan) is tuple for plan in data["plans"]),
            "expected a nonempty level90-batch.v1")
    return data["plans"]


def identity(args, raw):
    return identity_for_digest(args, q.sha(raw))


def identity_for_digest(args, batch_sha):
    import flint
    files = [Path(__file__), Path(geo.__file__), Path(q.__file__),
             Path(q.jets_module().__file__), args.binary, Path(sys.executable)]
    if args.comparator:
        files += [args.comparator, HERE.parent / "choice.py"]
    elif getattr(args, "jet_library", None):
        files.append(Path(q.tensor_module().__file__))
    return {"schema": "level90-stream.v1", "batch_sha256": batch_sha,
            "python": sys.version, "flint": flint.__version__,
            "bootstrap": q.sha(BOOTSTRAP.encode()) if sys.flags.isolated else None,
            "versions": [q.file_sha(path) for path in files],
            "jet": q.jet_binding(getattr(args, "jet_library", None)),
            "paired": bool(args.comparator)}


class Progress:
    def __init__(self, out, initial, total):
        self.out = out
        self.start = time.monotonic()
        self.initial = self.completed = initial
        self.total = total
        self.last_bucket = None
        self.publish(initial, "ready")

    def publish(self, completed, phase, failure=None):
        require(self.completed <= completed <= self.total, "inconsistent center progress")
        self.completed = completed
        item = dict(unit="center_steps", completed=completed, total=self.total,
                    initialCompleted=self.initial, elapsedSeconds=time.monotonic() - self.start)
        if failure:
            item["failureCode"] = failure
        q.publish(self.out / "progress.json", q.canonical(item))
        # Keep high-resolution readback while the center is active. Long
        # batches retain just four milestones per center and lifecycle events.
        bucket = 4 * completed // STEPS
        if bucket == self.last_bucket and phase not in ("ready", "saved", "failed", "committed", "completed"):
            return
        self.last_bucket = bucket
        with (self.out / "progress.jsonl").open("ab") as stream:
            stream.write(q.canonical(dict(item, phase=phase, unixTime=time.time())) + b"\n")


def inventory(active):
    """Reject strangers before any cleanup, including links inside the active tree."""
    if not active.exists() and not active.is_symlink():
        return set()
    directory(active)
    members = set()
    for item in active.iterdir():
        if item.name == "partial":
            directory(item)
            files = item.iterdir()
        else:
            files = (item,)
        for path in files:
            relative = str(path.relative_to(active))
            require(relative in FIXED or PART.fullmatch(relative), "unexpected active center member")
            regular(path)
            members.add(relative)
    return members


def active_state(active, plan_sha, *, jet, complete=False):
    members = inventory(active)
    if not members:
        require(not complete, "missing completed center")
        return 0, {}
    binding = read(active / "binding.json")
    if jet["method"] != "literal" or "jet" in binding:
        require(binding.get("jet") == jet, "active center uses another jet producer")
    case, = binding["cases"]
    require(case["plan_sha256"] == plan_sha and case["rows"] == geo.ROWS
            and case["labels"] == "plan", "active center differs from declared plan")
    blocks = binding["blocks"]
    require(type(blocks) is dict
            and all(type(block) is list and block and all(type(i) is int for i in block)
                    for block in blocks.values())
            and sorted(i for block in blocks.values() for i in block) == list(range(geo.ROWS)),
            "incorrect active orbit")
    digests = {"binding.json": q.sha(q.canonical(binding))}
    finalized = complete or bool(members & {"partial/jets.json", "report.json",
                                          "center.request", "center.expected"})
    uncommitted = set()
    rows = committed = 0
    # Reuse the numerical owner's checked block contents and exact identities.
    for key, indices in blocks.items():
        meta, data = f"partial/{key}.json", f"partial/{key}.q144"
        require(PART.fullmatch(meta) and PART.fullmatch(data), "invalid chart block name")
        size = len(indices) * geo.WIDTH * geo.COLUMNS
        if meta not in members:
            require(not finalized, "missing chart manifest after center evaluation")
            if data in members:
                # save_jets syncs the payloads before writing the manifests.
                # A named, full-size payload alone gets neither credit nor a
                # digest. The numerical owner regenerates and replaces it.
                require(regular(active / data)[2] == size, "incorrect uncommitted chart size")
                uncommitted.add(data)
            continue
        entry = unpack(active / meta)
        result = entry["result"]
        require(entry["run"] == digests["binding.json"] and entry["key"] == key
                and len(result["errors"]) == len(indices) and data in members
                and regular(active / data)[2] == size,
                "active chart checkpoint differs")
        if not complete:
            require(q.file_sha(active / data) == result["sha256"], "active chart data differs")
        digests[meta] = q.sha(q.canonical(envelope(entry)))
        digests[data] = result["sha256"]
        rows += len(indices)
        committed += 1
    require(members - FIXED - uncommitted == set(digests) - FIXED, "orphan chart data")
    if committed < len(blocks) and "progress.json" in members:
        # The local snapshot may lag a manifest barrier, never lead it.
        # Transferred checkpoints contain only bindings and partials.
        saved = read(active / "progress.json")["completed"]
        require(type(saved) is int and 0 <= saved <= committed, "missing acknowledged chart manifest")
    if complete:
        require(rows == geo.ROWS and FIXED <= members, "incomplete center output")
    return rows, digests


def validate(entry, run, index, plan):
    _, digest, patterns, records = plan
    require(entry["run"] == run and entry["index"] == index and entry["plan_sha256"] == digest
            and entry["records"] == records and entry["patterns"] == patterns
            and entry["charged_jet_occurrences"] == geo.SUPPORT * records, "center coverage mismatch")
    outer = entry["outer"]
    require(outer["denominator_bits"] == VALUE_BITS and outer["error_denominator_bits"] == geo.ERROR_BITS,
            "center denominator mismatch")
    for key in ("real", "imag", "error_numerator", "finite_error_numerator", "taylor_tail_upper_numerator"):
        number = outer[key]
        require(type(number) is str and str(int(number)) == number, "invalid signed numerator")
    finite, tail = int(outer["finite_error_numerator"]), int(outer["taylor_tail_upper_numerator"])
    require(finite >= 0 and tail >= 0 and int(outer["error_numerator"]) == finite + tail,
            "inconsistent center enclosure")


def checked_result(active, run, index, plan, receipt, jet):
    _, hashes = active_state(active, plan[1], jet=jet, complete=True)
    report = read(active / "report.json")
    require(receipt["status"] == "completed" and receipt["verified_cases"] == 1
            and receipt["sha256"] == q.sha(q.canonical(report))
            and report["binding_sha256"] == hashes["binding.json"]
            and report["input_kind"] == "level-90-research-center"
            and report["outer_kind"] == "research-plan", "unexpected analytic report")
    case, = report["cases"]
    final = unpack(active / "partial/jets.json")
    require(final["run"] == report["binding_sha256"] and final["key"] == "jets"
            and final["result"] == case, "center result disagrees with committed calculation")
    outer = case["outer"]
    scope = outer["error_scope"]
    if jet["method"] == "chart-fixed":
        generation = report["generation"]
        require(generation["method"] == jet["method"]
                and generation["library_sha256"] == jet["library_sha256"]
                and generation["model_error_per_jet"] == scope["model_allowance_per_jet"] == jet["model"],
                "incorrect Cartesian producer or analytic charge")
    compact = {k: outer[k] for k in ("real", "imag", "denominator_bits",
                                      "error_numerator", "error_denominator_bits")}
    compact.update({k: scope[k] for k in ("finite_error_numerator", "taylor_tail_upper_numerator")})
    dispatch = case["executed"]
    entry = dict(run=run, index=index, plan_sha256=case["plan_sha256"],
                 records=case["records"], patterns=case["patterns"], method=dispatch["method"],
                 input_sha256=case["input_sha256"], response_sha256=case["response_sha256"],
                 checked_sha256=dispatch["sha256"], report_sha256=receipt["sha256"],
                 charged_jet_occurrences=scope["charged_jet_occurrences"], outer=compact)
    validate(entry, run, index, plan)
    progress = read(active / "progress.json")
    require(progress["completed"] == progress["total"], "incomplete jet progress")
    hashes.update({"report.json": receipt["sha256"], "partial/jets.json": q.sha(q.canonical(envelope(final))),
                   "center.request": entry["input_sha256"], "center.expected": entry["response_sha256"],
                   "progress.json": q.sha(q.canonical(progress)),
                   "progress.jsonl": q.file_sha(active / "progress.jsonl")})
    entry["active_allocated_bytes_before_release"] = sum((active / p).lstat().st_blocks * 512 for p in hashes)
    return {"result": entry, "files": hashes}


def retire(out, run, plans, entries):
    """Finish one durable commit, including recovery from interrupted cleanup."""
    journal = out / "commit.json"
    original = regular(journal)
    intent = unpack(journal)
    entry, files = intent["result"], intent["files"]
    index = entry["index"]
    require(type(index) is int and 0 <= index < len(plans) and index in (len(entries), len(entries)-1),
            "out-of-order center commit")
    validate(entry, run, index, plans[index])
    active = out / "active"
    members = inventory(active)
    require(members <= files.keys() and FIXED <= files.keys(), "unexpected center contents")
    if index == len(entries):
        require(members == files.keys(), "missing uncommitted center contents")
    else:
        require(entries[index] == entry, "different committed center")

    # Verify the entire remaining set before removing any member. Keep the
    # short-lived digest list until all removals have landed on disk.
    approved = {}
    for name in members:
        path = active / name
        before = regular(path)
        require(q.file_sha(path) == files[name] and regular(path) == before, "changed center scratch")
        approved[path] = before
    if index == len(entries):
        q.publish(out / "partial" / f"center-{index}.json", q.canonical(envelope(entry)))
        entries.append(entry)
    for path, before in approved.items():
        require(regular(path) == before, "center file replaced during cleanup")
        path.unlink()
    if (active / "partial").exists():
        (active / "partial").rmdir()
    if active.exists():
        active.rmdir()
    q.sync_directory(out)
    require(regular(journal) == original, "center cleanup record was replaced")
    journal.unlink()
    q.sync_directory(out)


def summarize(entries, batch_sha, binding):
    totals = {k: str(sum(int(e["outer"][k]) for e in entries))
              for k in ("real", "imag", "error_numerator",
                        "finite_error_numerator", "taylor_tail_upper_numerator")}
    totals.update(denominator_bits=VALUE_BITS, error_denominator_bits=geo.ERROR_BITS)
    return dict(schema="level90-sum.v1", batch_sha256=batch_sha, binding_sha256=binding,
                centers=len(entries), records=sum(e["records"] for e in entries),
                max_active_allocated_bytes_before_release=max(e["active_allocated_bytes_before_release"]
                                                              for e in entries),
                outer=totals, center_results=entries,
                scope="Signed sum of the supplied normalized analytic evaluations only, including Taylor tails")


def invoke(args, index, plan, progress):
    payload, digest, patterns, _ = plan
    active = args.out / "active"
    source = args.out / "current.plan"
    if source.exists():
        regular(source)
        require(q.file_sha(source) == digest, "changed active plan")
    else:
        q.publish(source, payload)
    key = regular(source)
    if sys.flags.isolated:
        cmd = [sys.executable, "-I", "-B", "-c", BOOTSTRAP]
    else:
        cmd = [sys.executable, "-B"]
    cmd.extend([str(HERE / "qualify.py"), "--binary", str(args.binary), "--out", str(active),
                "--profile", "jet", "--plan", str(source)])
    if args.jet_library:
        cmd.extend(["--jet-library", str(args.jet_library)])
    if args.comparator:
        cmd.extend(["--comparator", str(args.comparator)])
    else:
        cmd.extend(["--method", geo.batch_method(patterns, fixed=bool(args.jet_library))])

    offset = 0
    last = None
    log = active / "progress.jsonl"

    def observe():
        nonlocal offset, last
        if not log.exists():
            return
        regular(log)
        row = None
        with log.open("rb") as stream:
            stream.seek(offset)
            while line := stream.readline():
                if not line.endswith(b"\n"):
                    break
                offset = stream.tell()
                row = json.loads(line)
        if row is not None:
            rows = row["completed_jets"]
            require(row["planned_jets"] == geo.ROWS and type(rows) is int and 0 <= rows <= geo.ROWS,
                    "unexpected chart progress")
            completed = index * STEPS + rows
            if completed >= progress.completed and (completed, row["phase"]) != last:
                last = completed, row["phase"]
                progress.publish(completed, f'center-{index}.{row["phase"]}')

    try:
        with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as child:
            sent = False
            try:
                while True:
                    observe()
                    if stopping and not sent and log.exists():
                        child.terminate()
                        sent = True
                    try:
                        output, _ = child.communicate(timeout=0.05)
                        break
                    except subprocess.TimeoutExpired:
                        pass
                observe()
            except BaseException:
                if child.poll() is None:
                    child.terminate()
                raise
        if child.returncode == 75 or (stopping and child.returncode < 0):
            return None
        if child.returncode:
            raise RuntimeError(f"analytic center {index} failed with exit {child.returncode}")
        return json.loads(output)
    finally:
        require(regular(source) == key and q.file_sha(source) == digest, "active plan replaced")
        source.unlink()


def run(args):
    raw = args.batch.read_bytes()
    plans = parse_batch(raw, compact=bool(getattr(args, "jet_library", None) and not args.comparator))
    binding = identity(args, raw)
    del raw
    return run_validated(args, plans, binding)


def run_validated(args, plans, binding):
    """Run coordinator-validated plan tuples under the caller's directory lock."""
    jet = binding["jet"]
    run_id = q.sha(q.canonical(binding))
    out = args.out
    active = out / "active"
    parts = out / "partial"
    if not (out / "binding.json").exists():
        require(not any(out.iterdir()), "refusing to initialize an occupied directory")
        q.publish(out / "binding.json", q.canonical(binding))
    require(read(out / "binding.json") == binding, "source, runtime, binary or batch differs")
    for path in out.iterdir():
        if path.name in ("partial", "active"):
            directory(path)
        else:
            require(path.name in ("binding.json", "progress.json", "progress.jsonl", "current.plan",
                                  "report.json", "commit.json"), "unexpected batch member")
            regular(path)
    parts.mkdir(exist_ok=True)
    q.sync_directory(out)
    names = {p.name for p in parts.iterdir()}
    require(len(names) <= len(plans) and names == {f"center-{i}.json" for i in range(len(names))},
            "noncontiguous center receipts")
    entries = []
    for i in range(len(names)):
        entry = unpack(parts / f"center-{i}.json")
        validate(entry, run_id, i, plans[i])
        entries.append(entry)
    if (out / "commit.json").exists():
        retire(out, run_id, plans, entries)
    if len(entries) == len(plans):
        require(not active.exists() and not (out / "current.plan").exists(), "unexpected completed scratch")
        rows = 0
    else:
        rows, _ = active_state(active, plans[len(entries)][1], jet=jet)
        require(not (out / "report.json").exists(), "report precedes completed batch")
    progress = Progress(out, len(entries)*STEPS + rows, len(plans)*STEPS)
    try:
        while len(entries) < len(plans):
            i = len(entries)
            if stopping:
                progress.publish(progress.completed, "saved")
                return 75
            receipt = invoke(args, i, plans[i], progress)
            if receipt is None:
                rows, _ = active_state(active, plans[i][1], jet=jet)
                progress.publish(i*STEPS + rows, "saved")
                return 75
            intent = checked_result(active, run_id, i, plans[i], receipt, jet)
            q.publish(out / "commit.json", q.canonical(envelope(intent)))
            retire(out, run_id, plans, entries)
            progress.publish(len(entries)*STEPS, "committed")
        report = summarize(entries, binding["batch_sha256"], run_id)
        report.update(jet_method=jet["method"], model_error_per_jet=jet["model"])
        if "library_sha256" in jet:
            report["jet_library_sha256"] = jet["library_sha256"]
        encoded = q.canonical(report)
        path = out / "report.json"
        if path.exists():
            require(path.read_bytes() == encoded, "completed batch report changed")
        else:
            q.publish(path, encoded)
        progress.publish(progress.total, "completed")
        print(json.dumps({"status": "completed", "centers": len(entries),
                          "report": str(path), "sha256": q.sha(encoded)}))
        return 0
    except Exception as exc:
        progress.publish(progress.completed, "failed", type(exc).__name__)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True, help="staged contract executable")
    parser.add_argument("--batch", type=Path, required=True, help="private ordered level90-batch.v1 JSON file")
    parser.add_argument("--out", type=Path, required=True, help="dedicated run directory, repeat to resume")
    parser.add_argument("--jet-library", type=Path,
                        help="opt in to the staged fixed Cartesian library for every supplied plan")
    parser.add_argument("--comparator", type=Path, help="staged vm-performance, run paired checks per center")
    args = parser.parse_args()
    require(args.batch.is_file() and not args.batch.is_symlink(), "expected a regular batch file")
    args.binary = args.binary.resolve(strict=True)
    if args.comparator:
        args.comparator = args.comparator.resolve(strict=True)
    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    args.out.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(args.out, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return run(args)
    finally:
        os.close(fd)


if __name__ == "__main__":
    raise SystemExit(main())
