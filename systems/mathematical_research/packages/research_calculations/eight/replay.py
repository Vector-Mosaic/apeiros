"""Regenerate checked signed derivative blocks for a finite batch of twists."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, replace
from decimal import Decimal, localcontext
from fractions import Fraction
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

from block_groups import BlockGroups
from controls import verify_prefix
from footprint import check_memory, forecast
from tail import wheel_bound
from twists import family_key, prepare, resident_sources
from native import (Curve, GPInterrupted, LIMIT, SCALE, STRIDE, TRACE_ENCODING, Table, Native,
                    block_bins, curves_from, hash_bytes, hash_file, read_rows, require)


PROGRAM = ("native.py", "controls.py", "replay.py", "tail.py", "footprint.py",
           "twists.py", "block_groups.py")


def program_digests():
    files = [Path(__file__).with_name(name) for name in PROGRAM]
    files.append(Path(__file__).resolve().parents[1] / "guest_capacity.py")
    return {path.name: hash_file(path) for path in files}


class Stopping(Exception):
    pass


def canonical(data) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def publish(path: Path, data: bytes, durable=True, *, payload=b""):
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as w:
            w.write(data)
            if payload:
                w.write(payload)
            if durable:
                w.flush()
                os.fsync(w.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    if durable:
        fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def private_read(path: Path, max_size=128 << 20) -> bytes:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        import stat
        info = os.fstat(f.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= max_size,
                "invalid state member")
        out = f.read(info.st_size+1)
        require(len(out) == info.st_size, "state member changed during collection")
        return out


@contextmanager
def locked(path: Path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not path.is_symlink(), "expected private state directory")
    fd = os.open(path / ".lock", os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


@dataclass(frozen=True)
class Job:
    curve: int
    degree: int
    phase: str
    lo: int
    end: int
    bins: int = 0

    @property
    def name(self):
        return f"{self.curve}.{self.degree}.{self.phase}.{self.lo}.{self.end}.block"


def cut(lo, end, span):
    while lo < end:
        bound = min(lo + span, end)
        yield lo, bound
        lo = bound


def plan(c: Curve, degree: int, trace_span: int, term_span: int) -> list[Job]:
    c.validate()
    jobs = [Job(c.d, degree, "primes", a, b) for a, b in cut(2, c.P+1, trace_span)]
    # Do not split a bin, so different block sizes do not change any
    # signed integer moment or its intended polynomial center.
    jobs.extend(Job(c.d, degree, "coefficients", a, b, count)
                for a, b, count in block_bins(1, c.T+1, term_span))
    jobs.extend(Job(c.d, degree, "omitted", a, b) for a, b in cut(c.P+1, c.T+1, 4 << 20))
    return jobs


def info(c: Curve):
    return {"label": c.d, "P": c.P, "T": c.T}


def stream_hash(data):
    return hash_bytes(canonical(data))


def teams(curves, schedule, workers, lanes):
    if schedule != "groups":
        return [curves]
    limit = min(lanes, workers)
    queues = [[] for _ in range(min(len(curves), workers // limit))]
    for c in sorted(curves, key=lambda c: c.P, reverse=True):
        min(queues, key=lambda q: sum(x.P for x in q)).append(c)
    return queues


def trace_links(queues, degree, history, native, schedule, reuse):
    """Use completed earlier batches or a deterministic leader in this team.

    Concurrent teams never depend on one another. Dynamic batches consider
    the largest P first, hence current leaders can only read older batches.
    Serial teams retain their declared order. No dependency depends on the
    timing of a worker or the order in which saved blocks are discovered.
    """
    require(reuse in ("auto", "direct"), "invalid trace reuse policy")
    links = {}
    if reuse == "direct" or not hasattr(native.lib, "eight_twist"):
        return links
    for queue in queues:
        families = {}
        for src, level in history:
            families.setdefault(family_key(src), []).append((src, level))
        order = sorted(queue, key=lambda c: c.P, reverse=True) if schedule in ("auto", "dynamic") else queue
        for c in order:
            options = families.setdefault(family_key(c), [])
            for src, level in sorted(options, key=lambda item: item[0].P, reverse=True):
                transform = prepare(src, c, native)
                if transform is not None:
                    links[c.d, degree] = (level, transform)
                    if src.P < c.P:
                        options.append((c, degree))
                    break
            else:
                options.append((c, degree))
    return links


def trace_origin(job, link, span):
    if not link or job.phase != "primes":
        return None
    level, transform = link
    src = transform.source
    if job.lo > src.P:
        return None
    return Job(src.d, level, "primes", job.lo, min(job.lo+span, src.P+1))


def trace_summary(link, native):
    if not link:
        return {}
    level, transform = link
    p = min(transform.source.P, transform.target.P)
    return dict(traceSource=dict(label=transform.source.d, degree=level, through=p),
                sharedPrimes=native.pi(p))


def source_pin(job, item):
    return stream_hash([job.name, item["payload"]])


def covered(link):
    """A completely derivable row needs no second copy of its prime stream."""
    return bool(link) and link[1].source.P >= link[1].target.P


def read_block(directory, identity, job, *, native, compact=False):
    raw = (directory.read(job.name) if isinstance(directory, BlockGroups)
           else private_read(directory / job.name))
    require(hashlib.sha256(memoryview(raw)[32:]).digest() == raw[:32], "corrupt checkpoint")
    split = raw.index(b"\n", 32)
    values = json.loads(raw[32:split])
    data = raw[split+1:]
    require(values["run"] == identity and values["job"] == asdict(job), "misplaced checkpoint")
    out = values["result"]
    if compact:
        require(not data, "unexpected copy of covered trace data")
    else:
        if job.phase == "primes":
            data = native.decode_traces(job.lo, job.end, out["count"], data)
        require(hash_bytes(data) == out["payload"], "damaged checkpoint data")
    return out, data


class Run:
    def __init__(self, args, native, curves, fallback, start):
        require(hasattr(native, "pack_traces"), "numerical library lacks trace checkpoint support")
        self.args = args
        self.native = native
        self.fallback = fallback
        self.started = start
        self.dir = args.state
        self.committed = self.dir / "blocks"
        self.mutex = threading.Lock()
        self.stop = threading.Event()
        self.counts = Counter()
        self.durations = Counter()
        self.covered = Counter()
        self.totals = Counter()
        self.completed = self.reused = self.total = self.last_report = 0
        self.coverage = {}
        self.views = {}
        self.executed = []
        self.parts = {}
        self.links = {}
        self.history = []
        self.wheel = {}
        self.status_file = self.dir / "progress.json"

        from flint import __version__ as flint_version
        provenance = {
            "schema": "rh.eight.v1",
            "program": program_digests(),
            "checkpoints": args.checkpoints,
            "native": hash_file(args.lib),
            "gp": hash_file(Path(shutil.which("gp"))),
            "pythonFlint": flint_version, "python": sys.version,
            "models": hash_file(args.curves), "localFactors": hash_file(args.bad),
            "fallback": hash_file(args.fallback) if args.fallback else None,
            "curves": [info(c) for c in curves],
            "degree": args.degree, "backend": native.mode, "tailPolicy": args.tail,
            "layout": args.layout, "traceReuse": args.trace_reuse, "traceStorage": "one-hop-v1",
            "traceEncoding": TRACE_ENCODING,
            "schedule": args.schedule, "workers": args.workers, "lanes": args.lanes,
            "priority": args.priority, "traceSpan": args.trace_span, "termSpan": args.term_span,
        }
        self.identity = stream_hash(provenance)
        mirror = args.progress_file
        if mirror and mirror.resolve() != self.status_file.resolve():
            require(mirror.parent.is_dir() and not mirror.is_symlink(), "invalid progress mirror")
            if mirror.exists():
                previous = json.loads(private_read(mirror, 65536))
                require(previous.get("run") == self.identity and previous.get("unit") == "checked_blocks",
                        "progress mirror belongs to a different run")
        manifest = self.dir / "run.json"
        if manifest.exists():
            require(private_read(manifest) == canonical(provenance), "state belongs to a different run")
            require(self.committed.is_dir() and not self.committed.is_symlink(), "missing block directory")
        else:
            require(set(self.dir.iterdir()) == {self.dir / ".lock"}, "state directory is not empty")
            self.committed.mkdir(mode=0o700)
            publish(manifest, canonical(provenance))
        if args.checkpoints == "grouped":
            self.committed = BlockGroups(self.committed, max_blocks=args.max_blocks, writable=True)
        self.register(curves, args.degree)

    def register(self, curves, degree):
        for c in curves:
            jobs = plan(c, degree, self.args.trace_span, self.args.term_span)
            if self.args.tail == "wheel30":
                self.wheel[c.d, degree] = wheel_bound(c)
            self.coverage[c.d, degree] = jobs
            self.total += len(jobs)
            for j in jobs:
                self.totals[j.phase] += j.end-j.lo

    def record(self, job, item, timings, reused):
        with self.mutex:
            require(job not in self.parts, "duplicate result")
            self.completed += 1
            self.reused += int(reused)
            self.covered[job.phase] += job.end - job.lo
            self.counts[job.phase] += 1
            self.durations.update(timings)
            self.parts[job] = item
            self.report("running", job.phase)

    def report(self, state, phase, *, force=False, failure=None):
        now = time.monotonic()
        if not force and now - self.last_report < 0.2:
            return
        self.last_report = now
        evt = dict(run=self.identity, status=state, phase=phase,
                   timestampUnix=time.time(), elapsedSeconds=round(now-self.started, 6),
                   unit="checked_blocks", completed=self.completed, total=self.total,
                   recoveredBlocks=self.reused, withinPhase={
                       k: {"done": self.covered[k], "total": v, "unit": "integer_positions"}
                       for k, v in self.totals.items()
                   })
        if failure:
            evt["failureCode"] = failure
        data = canonical(evt) + b"\n"
        publish(self.status_file, data, durable=state != "running")
        if self.args.progress_file and self.args.progress_file.resolve() != self.status_file.resolve():
            publish(self.args.progress_file, data, durable=state != "running")
        fd = os.open(self.dir / "events.jsonl", os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        try:
            require(os.write(fd, data) == len(data), "short progress write")
        finally:
            os.close(fd)

    def transition(self, phase):
        with self.mutex:
            self.report("running", phase, force=True)

    def check_stop(self):
        if self.stop.is_set():
            raise Stopping

    def recover_prefix(self, job, origin, link):
        previous, src = read_block(self.committed, self.identity, origin, native=self.native)
        require(previous == self.parts[origin], "source checkpoint changed")
        return link[1].apply(job.lo, min(job.end, origin.end), src, source_end=origin.end)

    def submit(self, tables, prefix, job):
        self.check_stop()
        start = time.perf_counter()
        table = tables[job.curve]
        c, lo, end = table.curve, job.lo, job.end
        groups = self.committed if isinstance(self.committed, BlockGroups) else None
        timings = {}
        reused = groups.contains(job.name) if groups is not None else (self.committed / job.name).exists()
        link = self.links.get((c.d, job.degree))
        origin = trace_origin(job, link, self.args.trace_span)
        pin = source_pin(origin, self.parts[origin]) if origin else None
        compact = origin is not None and covered(link)
        if reused:
            out, data = read_block(self.committed, self.identity, job, native=self.native, compact=compact)
            require(out.get("derivedFrom") == pin, "wrong source checkpoint")
            if compact:
                data = self.recover_prefix(job, origin, link)
                require(hash_bytes(data) == out["payload"], "reconstructed trace digest differs")
            timings["recovery"] = time.perf_counter() - start
        else:
            if job.phase == "primes":
                data, additional, vectorized = b"", 0, 0
                first = lo
                if origin:
                    first = min(end, origin.end)
                    data = self.recover_prefix(job, origin, link)
                    timings["transform"] = time.perf_counter() - start
                if first < end:
                    mark = time.perf_counter()
                    direct, additional, vectorized = table.traces(first, end)
                    data += direct
                    timings["traces"] = time.perf_counter() - mark
                out = dict(count=len(data)//4, vectorized=vectorized, additionalProbes=additional)
                if origin:
                    out["derivedFrom"] = pin
            elif job.phase == "coefficients":
                data = table.fused(lo, end, job.degree)
                combined = time.perf_counter()
                left, right = self.native.weighted(c, lo, end, job.degree, data)
                out = dict(left=left, right=right)
                timings.update(coefficientMoments=combined-start,
                               enclosure=time.perf_counter()-combined)
            elif job.phase == "omitted":
                count, error = self.native.omitted_block(c, lo, end, prefix[c.d])
                data = b""
                out = dict(count=count, error=error)
                timings["omitted"] = time.perf_counter() - start
            else:
                raise RuntimeError("unexpected phase")
            out["payload"] = hash_bytes(data)

        if job.phase == "primes":
            mark = time.perf_counter()
            n = table.insert(lo, end, data)
            require(n == out["count"], "wrong trace count")
            timings["index"] = time.perf_counter() - mark
        if job.phase == "coefficients":
            require(len(data) == job.bins * STRIDE[job.degree] and out["left"] <= out["right"],
                    "incomplete coefficient checkpoint")
        if not reused:
            mark = time.perf_counter()
            header = canonical({"run": self.identity, "job": asdict(job), "result": out}) + b"\n"
            # The outer checksum detects damage to the stored bytes.
            # The logical digest above always covers the full stream.
            if compact:
                stored = b""
            elif job.phase == "primes":
                stored = self.native.encode_traces(lo, end, data)
            else:
                stored = data
            digest = hashlib.sha256(header)
            digest.update(stored)
            if groups is not None:
                groups.publish(job.name, digest.digest()+header, stored)
            else:
                publish(self.committed / job.name, digest.digest()+header, payload=stored)
            timings["commit"] = time.perf_counter() - mark
        self.record(job, out, timings, reused)

    def process(self, executor, workers, queues, tables, prefix):
        # Only one job per active lane can be in flight at interruption.
        # Ready curves take turns offering blocks to the same queue.
        def fair():
            rows = list(map(iter, queues))
            while rows:
                keep = []
                for row in rows:
                    job = next(row, None)
                    if job is not None:
                        yield job
                        keep.append(row)
                rows = keep
        # One persistent consumer per lane avoids rebuilding a wait set
        # of all futures on every checkpoint. Admission remains one job
        # at a time. A failed consumer stops the others at the same boundary.
        it, lock = fair(), threading.Lock()
        def consume():
            try:
                while True:
                    with lock:
                        if self.stop.is_set():
                            return
                        job = next(it, None)
                    if job is None:
                        return
                    self.submit(tables, prefix, job)
            except BaseException:
                self.stop.set()
                raise
        futures = [executor.submit(consume) for _ in range(min(workers, sum(map(len, queues))))]
        wait(futures)
        for f in futures:
            if f.exception() and not isinstance(f.exception(), Stopping):
                f.result()
        self.check_stop()

    def segment(self, curves, degree, workers):
        self.check_stop()
        with ExitStack() as resources:
            tables = {}
            sources = (resident_sources(curves) if self.args.layout == "packed"
                       and self.args.trace_reuse == "auto" and len(curves) > 1 else {})
            for c in sorted(curves, key=lambda row: row.d in sources):
                donor = tables[sources[c.d].d] if c.d in sources else None
                table = Table(self.native, c, self.args.layout, self.args.trace_span, source=donor)
                if donor is not None:
                    self.views[c.d, degree] = donor.curve.d
                resources.callback(table.close)
                tables[c.d] = table
            executor = resources.enter_context(ThreadPoolExecutor(max_workers=workers))
            tasks = [self.coverage[c.d, degree] for c in curves]
            self.transition("primes")
            ready, followers = [], []
            for c, jobs in zip(curves, tasks, strict=True):
                link = self.links.get((c.d, degree))
                depends = link and link[0] == degree and link[1].source.d in tables
                (followers if depends or c.d in sources else ready).append(
                    [j for j in jobs if j.phase == "primes"])
            self.process(executor, workers, ready, tables, {})
            if followers:
                self.process(executor, workers, followers, tables, {})
            self.transition("verify")
            prefix = {}
            references = {}
            def verify(c, jobs):
                self.check_stop()
                prime_count = sum(self.parts[j]["count"] for j in jobs if j.phase == "primes")
                require(prime_count == self.native.pi(c.P), "prime frontier incomplete")
                ref = verify_prefix(tables[c.d], min(98304, c.P))
                data = tables[c.d].coefficients(1, 1 + c.T//(c.P+1)) if c.P < c.T else b""
                return ref, data
            checked = executor.map(verify, curves, tasks)
            for c, (ref, data) in zip(curves, checked, strict=True):
                references[c.d], prefix[c.d] = ref, data
            self.transition("coefficients")
            self.process(executor, workers, [[j for j in jobs if j.phase != "primes"] for jobs in tasks],
                         tables, prefix)
            self.transition("finalize")
            return [self.combine(c, degree, refs, references[c.d])
                    for c, refs in zip(curves, tasks, strict=True)]

    def combine(self, c, degree, jobs, reference):
        left = right = count = missing_count = error = vectorized = retries = 0
        digests = hashlib.sha256()
        bins_count = 0
        for job in jobs:
            item = self.parts[job]
            digests.update(canonical([job.phase, job.lo, job.end, item["payload"]]))
            if job.phase == "coefficients":
                left += item["left"]
                right += item["right"]
                bins_count += job.bins
            elif job.phase == "primes":
                count += item["count"]
                vectorized += item["vectorized"]
                retries += item["additionalProbes"]
            else:
                missing_count += item["count"]
                error += item["error"]
        require(count + missing_count == self.native.pi(c.T), "omitted prime coverage mismatch")
        unrestricted = self.native.remainder(c)
        wheel = self.wheel.get((c.d, degree))
        tail = unrestricted if wheel is None else min(unrestricted, wheel)
        require(tail >= 0, "negative tail estimate")
        low = left - error - tail
        high = right + error + tail
        sign = "positive" if low > 0 else "negative" if high < 0 else "inconclusive"
        def approx(n):
            with localcontext() as context:
                context.prec = 12
                return str(Decimal(n) / SCALE)
        return {
            **info(c), "degree": degree, "includedPrimes": count, "omittedPrimes": missing_count,
            **trace_summary(self.links.get((c.d, degree)), self.native),
            "vectorizedPrimes": vectorized, "additionalProbes": retries, "binCount": bins_count,
            "signedNumerators": [str(left), str(right)], "omissionNumerator": str(error),
            "tailNumerator": str(tail), "enclosureNumerators": [str(low), str(high)],
            "divisorNumerator": str(unrestricted), "wheelNumerator": None if wheel is None else str(wheel),
            "denominator": str(SCALE), "approximate": [approx(low), approx(high)],
            "decision": sign, "verifiedPrefix": min(98304, c.P),
            "referenceSha256": reference, "blocksSha256": digests.hexdigest(),
        }

    def batch(self, curves, degree):
        limit = min(self.args.lanes, self.args.workers)
        queues = teams(curves, self.args.schedule, self.args.workers, self.args.lanes)
        self.links.update(trace_links(queues, degree, self.history, self.native,
                                      self.args.schedule, self.args.trace_reuse))
        # A later batch is entered only if this batch completed successfully.
        # Keep all sources materialized. No reconstruction depends on a
        # second reconstruction, even across fallback and priority groups.
        self.history.extend((c, degree) for c in curves if not covered(self.links.get((c.d, degree))))
        if self.args.schedule == "auto":
            # The donor plan covers the entire priority group before
            # partitioning. A resume may have different space and divide
            # it differently. The mathematical blocks stay identical.
            by_label = {c.d: c for c in curves}
            output = {}
            for step in self.args.batches:
                if step["degree"] != degree:
                    continue
                active = [by_label[d] for d in step["labels"] if d in by_label]
                if active:
                    self.executed.append(dict(degree=degree, labels=[c.d for c in active]))
                    rows = self.segment(active, degree, self.args.workers)
                    output.update((r["label"], r) for r in rows)
            require(len(output) == len(curves), "missing scheduled curve")
            return [output[c.d] for c in curves]
        if self.args.schedule == "dynamic":
            return self.segment(curves, degree, self.args.workers)
        if self.args.schedule == "serial":
            return [self.segment([c], degree, limit)[0] for c in curves]
        def launch(group):
            try:
                return [self.segment([c], degree, limit)[0] for c in group]
            except BaseException:
                self.stop.set()
                raise
        with ThreadPoolExecutor(max_workers=len(queues)) as pool:
            futures = [pool.submit(launch, group) for group in queues]
            wait(futures)
            # A peer observing the stop request must not mask the actual
            # arithmetic or custody failure as a clean operator stop.
            for future in futures:
                error = future.exception()
                if error is not None and not isinstance(error, Stopping):
                    raise error
            results = {r["label"]: r for f in futures for r in f.result()}
        return [results[c.d] for c in curves]

    def run(self, curves):
        self.transition("setup")
        results = []
        for group in [curves[:self.args.priority], curves[self.args.priority:]]:
            if not group:
                continue
            early = self.batch(group, self.args.degree)
            results.extend(early)
            later = []
            for c, row in zip(group, early, strict=True):
                if row["decision"] == "inconclusive" and c.d in self.fallback:
                    m = self.fallback[c.d]
                    later.append(replace(c, P=m, T=m))
            if later:
                self.register(later, 8)
                results.extend(self.batch(later, 8))
        require(self.completed == self.total, "incomplete batch")
        if isinstance(self.committed, BlockGroups):
            require(len(self.committed) == self.completed, "unexpected grouped checkpoint count")
        self.check_stop()
        output = {
            "run": self.identity, "status": "completed", "backend": self.native.mode,
            "checkpoints": self.args.checkpoints,
            "checkpointFiles": self.committed.packs if isinstance(self.committed, BlockGroups) else self.total,
            "layout": self.args.layout, "estimatedPeakBytes": self.args.estimated_peak,
            "packedViews": [{"label": d, "degree": degree, "source": src}
                            for (d, degree), src in self.views.items()],
            "automaticBatches": self.executed,
            "completed": self.completed, "total": self.total, "recoveredBlocks": self.reused,
            "seconds": time.monotonic()-self.started, "aggregateLaneSeconds": dict(self.durations),
            "blocksByPhase": dict(self.counts), "results": results,
        }
        destination = self.dir / "result.json"
        if destination.exists():
            original = json.loads(private_read(destination))
            require(original["run"] == self.identity and original["results"] == results,
                    "a prior result conflicts with recovered computation")
        else:
            publish(destination, canonical(output))
        self.report("completed", "finalize", force=True)
        return output


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    sub = root.add_subparsers(dest="action", required=True)
    status = sub.add_parser("status", help="Read the latest logged progress without taking the writer lock")
    status.add_argument("--state", type=Path, required=True)
    run = argparse.ArgumentParser(add_help=False)
    run.add_argument("--curves", type=Path, required=True, help="Rows d a1 a2 a3 a4 a6 N P T of minimal physical models")
    run.add_argument("--bad", type=Path, required=True, help="Rows d p a_p covering every bad prime")
    run.add_argument("--backend", choices=["auto", "scalar", "ifma"], default="auto")
    run.add_argument("--trace-reuse", choices=["auto", "direct"], default="auto",
                     help="Derive common prime prefixes of proven quadratic twists, or compute each directly")
    run.add_argument("--layout", choices=["auto", "dense", "sparse", "packed"], default="auto",
                     help="Choose a fitting trace index from dense, sparse or wheel-packed blocks")
    run.add_argument("--checkpoints", choices=["files", "grouped"], default="files",
                     help="Persist blocks individually or group concurrent writes before returning workers")
    run.add_argument("--schedule", choices=["auto", "serial", "groups", "dynamic"], default="auto",
                     help="Auto keeps the dynamic worker pool and splits batches only to fit available RAM")
    run.add_argument("--workers", type=int, default=len(os.sched_getaffinity(0)), help="Available numerical lanes")
    run.add_argument("--lanes", type=int, default=16, help="Lanes per curve in serial and groups comparisons")
    run.add_argument("--priority", type=int, default=2, help="Run this many rows before opening the rest")
    run.add_argument("--degree", type=int, choices=[3, 8], default=3, help="8 forces the all-prime P=T fallback")
    run.add_argument("--tail", choices=["divisor", "wheel30"], default="divisor",
                     help="Use the unrestricted tail alone, or also use 2, 3 and 5 Euler factors and take the tighter bound")
    run.add_argument("--fallback", type=Path, help="Optional d M rows for inconclusive results only; P=T=M, degree 8")
    samples = run.add_mutually_exclusive_group()
    samples.add_argument("--prefix", type=int, help="Override the prime and term bounds together for a control")
    samples.add_argument("--pilot-divisor", type=int, help="Reduce both cutoffs by this factor for a scale pilot")
    samples.add_argument("--fraction", type=Fraction, help="Earlier stopping experiment, scale both cutoffs by a fraction such as 7/8")
    run.add_argument("--trace-span", type=int,
                     help="Prime positions per checkpoint. Default scales with cutoff and workers")
    run.add_argument("--term-span", type=int, default=1 << 23,
                     help="Coefficient positions per checkpoint before bin alignment")
    sub.add_parser("estimate", parents=[run], help="Read-only memory estimate for run selectors")
    execute = sub.add_parser("run", parents=[run], help="Compute or resume on the same immutable inputs")
    execute.add_argument("--state", type=Path, required=True, help="Private durable directory, empty for a new run")
    execute.add_argument("--lib", type=Path, required=True, help="Staging-built libeight.so")
    execute.add_argument("--progress-file", type=Path, help="Optional additional path for atomic progress readback")
    return root


def selected_inputs(args):
    require(0 < args.workers <= len(os.sched_getaffinity(0)) and args.lanes > 0 and args.priority >= 0,
            "invalid numerical lane or batch selection")
    require((args.trace_span is None or 0 < args.trace_span <= 1 << 24)
            and 0 < args.term_span <= (1 << 24) - 32768,
            "invalid block size")
    if args.action == "run" and args.progress_file:
        progress = args.progress_file.resolve()
        require(progress == (args.state / "progress.json").resolve() or
                (not progress.is_relative_to(args.state.resolve()) and
                 progress not in [p.resolve() for p in [args.lib, args.curves, args.bad, args.fallback] if p]),
                "progress path aliases a protected member")
    curves = curves_from(args.curves, args.bad)
    if args.prefix is not None:
        curves = [replace(c, P=args.prefix, T=args.prefix) for c in curves]
    elif args.pilot_divisor is not None:
        require(args.pilot_divisor > 1, "a pilot must reduce the original scale")
        curves = [replace(c, P=c.P//args.pilot_divisor, T=c.T//args.pilot_divisor) for c in curves]
    elif args.fraction is not None:
        require(0 < args.fraction < 1, "earlier stopping requires a fraction between zero and one")
        curves = [replace(c, P=int(c.P*args.fraction), T=int(c.T*args.fraction)) for c in curves]
    if args.degree == 8:
        require(args.fallback is None, "the forced fallback cannot request a further fallback")
        curves = [replace(c, P=c.T) for c in curves]
    for curve in curves:
        curve.validate()
    fallback = {}
    if args.fallback:
        selected = {c.d: c.T for c in curves}
        for d, m in read_rows(args.fallback, 2):
            require(d in selected and d not in fallback and selected[d] <= m < LIMIT,
                    "invalid fallback selection")
            fallback[d] = m
    if args.trace_span is None:
        # Coarsen durable blocks as P grows while keeping multiple jobs
        # per worker on the longest row. A large fallback also needs this
        # bound on the number of small files and retained job descriptors.
        frontier = max(max(c.P for c in curves), max(fallback.values(), default=0))
        lanes = args.workers if args.schedule in ("dynamic", "auto") else min(args.workers, args.lanes)
        args.trace_span = 1 << max(14, min(22, (frontier//(2*lanes)).bit_length()-1))
    return curves, fallback


def preview(argv):
    """Read-only estimate for callers supplying the numerical run flags."""
    args = parser().parse_args(["estimate", *argv])
    curves, fallback = selected_inputs(args)
    return forecast(curves, fallback, args, Job)


def main():
    start = time.monotonic()
    args = parser().parse_args()
    if args.action == "status":
        data = json.loads(private_read(args.state / "progress.json"))
        data["ageSeconds"] = round(time.time() - data["timestampUnix"], 3)
        print(json.dumps(data))
        return 0
    curves, fallback = selected_inputs(args)
    if args.action == "estimate":
        print(json.dumps(forecast(curves, fallback, args, Job)))
        return 0
    signal_pending = threading.Event()
    operator_stop = False
    def save(*_):
        nonlocal operator_stop
        operator_stop = True
        signal_pending.set()
    signal.signal(signal.SIGINT, save)
    signal.signal(signal.SIGTERM, save)
    os.umask(0o077)
    with locked(args.state):
        manifest = args.state / "run.json"
        if args.layout == "auto" and manifest.exists():
            args.layout = json.loads(private_read(manifest)).get("layout", "dense")
            require(args.layout in ("dense", "sparse", "packed"), "unknown recorded layout")
        expected = forecast(curves, fallback, args, Job)
        try:
            check_memory(expected)
        except ValueError as error:
            print(f"eight: {error}", file=sys.stderr)
            return 78
        args.layout, args.estimated_peak = expected["layout"], expected["estimatedPeakBytes"]
        args.batches = expected["batches"]
        args.max_blocks = sum(r["checkpointRecordsUpper"] for r in expected["rows"])
        active = Run(args, Native(args.lib, args.backend), curves, fallback, start)
        active.stop = signal_pending
        try:
            result = active.run(curves)
        except (Stopping, GPInterrupted, subprocess.CalledProcessError) as error:
            signalled = isinstance(error, GPInterrupted) or (
                isinstance(error, subprocess.CalledProcessError)
                and error.returncode in (-signal.SIGINT, -signal.SIGTERM))
            if not isinstance(error, Stopping) and not (operator_stop and signalled):
                active.report("failed", "stopped", force=True, failure=type(error).__name__)
                raise
            active.report("saved", "stopped", force=True)
            print(json.dumps({"run": active.identity, "status": "saved", "completed": active.completed,
                              "total": active.total, "state": str(args.state)}))
            return 75
        except BaseException as e:
            active.report("failed", "stopped", force=True, failure=type(e).__name__)
            raise
        print(json.dumps(result))
        return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except MemoryError:
        print("eight: memory allocation failed", file=sys.stderr)
        sys.exit(71)
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as e:
        print(f"eight: {e}", file=sys.stderr)
        sys.exit(1)
