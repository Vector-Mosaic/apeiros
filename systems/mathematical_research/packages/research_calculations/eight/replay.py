"""Regenerate checked signed derivative blocks for a finite batch of twists."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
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

from controls import verify_prefix
from footprint import check_memory, forecast
from tail import wheel_bound
from native import (Curve, LIMIT, SCALE, STRIDE, Table, Native, bins, curves_from,
                    hash_bytes, hash_file, read_rows, require)


class Stopping(Exception):
    pass


def canonical(data) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def publish(path: Path, data: bytes, durable=True):
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp as w:
            w.write(data)
            if durable:
                w.flush()
                os.fsync(w.fileno())
        os.replace(tmp.name, path)
        if durable:
            fd = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def private_read(path: Path, max_size=128 << 20) -> bytes:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        import stat
        info = os.fstat(f.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= max_size,
                "invalid state member")
        out = f.read(max_size+1)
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
    start, count = 1, 0
    for lo, end in bins(1, c.T+1):
        count += 1
        if end-start >= term_span or count >= 2048 or end == c.T+1:
            jobs.append(Job(c.d, degree, "coefficients", start, end, count))
            start, count = end, 0
    jobs.extend(Job(c.d, degree, "omitted", a, b) for a, b in cut(c.P+1, c.T+1, 4 << 20))
    return jobs


def info(c: Curve):
    return {"label": c.d, "P": c.P, "T": c.T}


def stream_hash(data):
    return hash_bytes(canonical(data))


class Run:
    def __init__(self, args, native, curves, fallback, start):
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
        self.parts = {}
        self.wheel = {}
        self.status_file = self.dir / "progress.json"

        from flint import __version__ as flint_version
        provenance = {
            "schema": "rh.eight.v1",
            "program": {k: hash_file(Path(__file__).with_name(k)) for k in
                        ("native.py", "controls.py", "replay.py", "tail.py", "footprint.py")},
            "native": hash_file(args.lib),
            "gp": hash_file(Path(shutil.which("gp"))),
            "pythonFlint": flint_version, "python": sys.version,
            "models": hash_file(args.curves), "localFactors": hash_file(args.bad),
            "fallback": hash_file(args.fallback) if args.fallback else None,
            "curves": [info(c) for c in curves],
            "degree": args.degree, "backend": native.mode, "tailPolicy": args.tail,
            "layout": args.layout,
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

    def submit(self, tables, prefix, job):
        self.check_stop()
        start = time.perf_counter()
        table = tables[job.curve]
        c, lo, end = table.curve, job.lo, job.end
        path = self.committed / job.name
        timings = {}
        reused = path.exists()
        if reused:
            raw = private_read(path)
            footer, body = raw[:32], raw[32:]
            require(hashlib.sha256(body).digest() == footer, "corrupt checkpoint")
            header, data = body.split(b"\n", 1)
            values = json.loads(header)
            require(values["run"] == self.identity and values["job"] == asdict(job), "misplaced checkpoint")
            out = values["result"]
            require(hash_bytes(data) == out["payload"], "damaged checkpoint data")
            timings["recovery"] = time.perf_counter() - start
        else:
            if job.phase == "primes":
                data, additional, vectorized = table.traces(lo, end)
                out = dict(count=len(data)//4, vectorized=vectorized, additionalProbes=additional)
                timings["traces"] = time.perf_counter() - start
            elif job.phase == "coefficients":
                terms = table.coefficients(lo, end)
                mark = time.perf_counter()
                data = self.native.moment_bytes(terms, lo, end, job.degree)
                combined = time.perf_counter()
                left, right = self.native.weighted(c, lo, end, job.degree, data)
                out = dict(left=left, right=right)
                timings.update(coefficients=mark-start, moments=combined-mark,
                               enclosure=time.perf_counter()-combined)
            elif job.phase == "omitted":
                count, error, at = 0, 0, lo
                while at < end:
                    # Constant cofactor set and a short relative span on every
                    # subinterval retain cancellation in the signed sum.
                    stop = min(end, c.T//(c.T//at)+1, at+max(1, min(at//512, 1 << 18)))
                    n, bound = self.native.omitted(c, at, stop, prefix[c.d])
                    count += n
                    error += bound
                    at = stop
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
            header = canonical({"run": self.identity, "job": asdict(job), "result": out})
            body = header + b"\n" + data
            publish(path, hashlib.sha256(body).digest() + body)
            timings["commit"] = time.perf_counter() - mark
        self.record(job, out, timings, reused)

    def process(self, executor, workers, queues, tables, prefix):
        # Only one job per active lane can be in flight at interruption.
        # Ready curves take turns offering blocks to the same queue.
        active = set()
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
        it = fair()
        try:
            while True:
                while len(active) < workers and not self.stop.is_set():
                    job = next(it, None)
                    if job is None:
                        break
                    active.add(executor.submit(self.submit, tables, prefix, job))
                if not active:
                    break
                ready, active = wait(active, return_when=FIRST_COMPLETED)
                for f in ready:
                    f.result()
        except BaseException:
            self.stop.set()
            raise
        self.check_stop()

    def segment(self, curves, degree, workers):
        self.check_stop()
        with ExitStack() as resources:
            tables = {}
            for c in curves:
                table = Table(self.native, c, self.args.layout, self.args.trace_span)
                resources.callback(table.close)
                tables[c.d] = table
            executor = resources.enter_context(ThreadPoolExecutor(max_workers=workers))
            tasks = [self.coverage[c.d, degree] for c in curves]
            self.transition("primes")
            self.process(executor, workers, [[j for j in jobs if j.phase == "primes"] for jobs in tasks],
                         tables, {})
            self.transition("verify")
            prefix = {}
            references = {}
            for c, jobs in zip(curves, tasks, strict=True):
                self.check_stop()
                prime_count = sum(self.parts[j]["count"] for j in jobs if j.phase == "primes")
                require(prime_count == self.native.pi(c.P), "prime frontier incomplete")
                n = min(98304, c.P)
                references[c.d] = verify_prefix(tables[c.d], n)
                prefix[c.d] = tables[c.d].coefficients(1, 1 + c.T//(c.P+1)) if c.P < c.T else b""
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
        if self.args.schedule == "dynamic":
            return self.segment(curves, degree, self.args.workers)
        if self.args.schedule == "serial":
            return [self.segment([c], degree, limit)[0] for c in curves]
        queues = [[] for _ in range(min(len(curves), max(1, self.args.workers // limit)))]
        for curve in sorted(curves, key=lambda c: c.P, reverse=True):
            min(queues, key=lambda q: sum(c.P for c in q)).append(curve)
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
        self.check_stop()
        output = {
            "run": self.identity, "status": "completed", "backend": self.native.mode,
            "layout": self.args.layout, "estimatedPeakBytes": self.args.estimated_peak,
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
    run.add_argument("--layout", choices=["auto", "dense", "sparse"], default="auto",
                     help="Use the dense index where it fits or compact rank/select blocks if needed")
    run.add_argument("--schedule", choices=["serial", "groups", "dynamic"], default="dynamic")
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
    run.add_argument("--trace-span", type=int, default=1 << 18, help="Prime positions per checkpoint")
    run.add_argument("--term-span", type=int, default=1 << 20, help="Coefficient positions per checkpoint before bin alignment")
    sub.add_parser("estimate", parents=[run], help="Read-only memory estimate for run selectors")
    execute = sub.add_parser("run", parents=[run], help="Compute or resume on the same immutable inputs")
    execute.add_argument("--state", type=Path, required=True, help="Private durable directory, empty for a new run")
    execute.add_argument("--lib", type=Path, required=True, help="Staging-built libeight.so")
    execute.add_argument("--progress-file", type=Path, help="Optional additional path for atomic progress readback")
    return root


def selected_inputs(args):
    require(0 < args.workers <= len(os.sched_getaffinity(0)) and args.lanes > 0 and args.priority >= 0,
            "invalid numerical lane or batch selection")
    require(0 < args.trace_span <= 1 << 24 and 0 < args.term_span <= (1 << 24) - 32768,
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
            require(args.layout in ("dense", "sparse"), "unknown recorded layout")
        expected = forecast(curves, fallback, args, Job)
        try:
            check_memory(expected)
        except ValueError as error:
            print(f"eight: {error}", file=sys.stderr)
            return 78
        args.layout, args.estimated_peak = expected["layout"], expected["estimatedPeakBytes"]
        active = Run(args, Native(args.lib, args.backend), curves, fallback, start)
        active.stop = signal_pending
        try:
            result = active.run(curves)
        except (Stopping, subprocess.CalledProcessError) as error:
            if isinstance(error, subprocess.CalledProcessError) and not (
                operator_stop and error.returncode in (-signal.SIGINT, -signal.SIGTERM)
            ):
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
