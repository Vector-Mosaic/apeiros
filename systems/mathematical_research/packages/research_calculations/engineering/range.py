"""Partition a researcher's finite calculation in a local workspace.

Run the callback in persistent forked processes. Only the coordinator writes
the stream and receipt. Check the actual intervals independently of
dispatch order before crediting a checkpoint or completed calculation.
"""
from __future__ import annotations

from contextlib import closing
import errno
import hashlib
import json
import multiprocessing
from multiprocessing.connection import wait
import os
from pathlib import Path
import re
import sys
import tempfile
import time

if __package__ == "engineering":
    import calculate
    import managed
    from assess import require
    from choice import encode
else:
    from .. import calculate, managed
    from ..assess import require
    from ..choice import encode


SCHEMA = "mathematical_research.range.v1"
SCOPE = ("Checked interval records and content identities. Check the shard arithmetic, "
         "interpretation and reduction separately.")


def _integer(value):
    if type(value) is str and re.fullmatch(r"0|-?[1-9][0-9]*", value):
        return int(value)
    require(type(value) is int and abs(value) < 2**53,
            "use safe integers or canonical decimal strings for range bounds and span")
    return value


def _layout(spec):
    params = spec["parameters"]
    region = params["range"]
    require(params["operation"] == "range" and type(region) is dict and set(region) == {"start", "stop", "span"}
            and set(params) <= {"operation", "range", "calculationPackage", "options", "inputPaths", "workers"}
            and isinstance(params["calculationPackage"], dict) and isinstance(params.get("options", {}), dict)
            and isinstance(params.get("inputPaths", []), list)
            and len(params.get("inputPaths", [])) == len(spec["inputs"])
            and type(params.get("workers", 1)) is int and params.get("workers", 1) > 0,
            "invalid range parameters or input count")
    start, stop, span = (_integer(region[key]) for key in ("start", "stop", "span"))
    require(stop > start and span > 0, "expected a nonempty increasing range with positive span")
    total = (stop - start + span - 1) // span
    require(total < 2**53, "too many shards for exact Host progress")
    return start, stop, span, total


def _header(spec):
    return encode(dict(schema=SCHEMA, calculationBinding=managed.binding(spec))) + b"\n"


def _credit(progress, total):
    count = progress["completed"]
    require(progress["unit"] == "range_shards" and type(progress["total"]) is int
            and progress["total"] == total and type(count) is int and 0 <= count <= total,
            "inconsistent saved shard count")
    return count


def _scan(path, spec, expected, count, *, copy=None, collect=None, observe=None):
    """Read exactly the stream being copied or inspected. Never deserialize code."""
    start, stop, span, total = _layout(spec)
    managed.private(path, leaf=True)
    require(type(expected["size"]) is int and path.stat().st_size == expected["size"],
            "range file size differs")
    seen = set()
    covered = 0
    with path.open("rb") as source:
        header = source.readline()
        require(header == _header(spec), "range binding differs")
        digest = hashlib.sha256(header)
        if copy is not None:
            copy.write(header)
        for line in source:
            require(len(seen) < count, "extra range record")
            record = json.loads(line)
            require(type(record) is list and len(record) == 3 and encode(record) + b"\n" == line,
                    "invalid range record")
            left, right, value = record
            lo, hi = _integer(left), _integer(right)
            index, offset = divmod(lo - start, span)
            require(left == str(lo) and right == str(hi) and offset == 0 and start <= lo < hi <= stop
                    and (hi - lo == span or (hi == stop and hi - lo < span)) and index not in seen,
                    "overlapping, misaligned or out-of-bounds shard")
            seen.add(index)
            covered += hi - lo
            digest.update(line)
            if copy is not None:
                copy.write(line)
            if collect is not None:
                collect.append((lo, hi, value))
            if observe is not None:
                observe(len(seen))
    require(len(seen) == count and (count < total or covered == stop - start),
            "gap or inconsistent range coverage")
    require("sha256:" + digest.hexdigest() == expected["identity"], "range file identity differs")
    return seen, digest


def verify(path, receipt):
    """Check a local or shared completed stream against its original local receipt.

    Return ordered (lo, hi, value) triples. The caller obtains the trustworthy
    receipt and independently checks that its program and inputs are intended.
    """
    total = _layout(receipt)[-1]
    require(receipt["schemaVersion"] == managed.STATE and receipt["disposition"] == "completed"
            and receipt["exitCode"] == 0 and receipt["progress"]["calculationBinding"] == managed.binding(receipt)
            and _credit(receipt["progress"], total) == total, "expected a complete range receipt")
    original, = receipt["files"]
    rows = []
    _scan(Path.cwd() / path, receipt, original, total, collect=rows)
    rows.sort(key=lambda row: row[0])
    return rows


def _worker(channel, inherited, compute, layout, options, inputs):
    # No worker should keep the coordinator's end of any pipe alive. If
    # the coordinator disappears, idle workers must observe the disconnect.
    for parent in inherited:
        parent.close()
    # Fork inherits the coordinator's catchable stop handlers. A group
    # interrupt lets this one bounded callback finish before the stop message.
    start, stop, span, _ = layout
    with channel:
        while request := channel.recv_bytes():
            lo = start + int(request) * span
            hi = min(stop, lo + span)
            value = compute(lo, hi, options, inputs)
            channel.send_bytes(encode([str(lo), str(hi), value]) + b"\n")


def _dispatch(compute, layout, options, inputs, workers, recovered, monitor):
    """Keep one shard in flight per process, without preallocating the domain."""
    ctx = multiprocessing.get_context("fork")
    pending = (i for i in range(layout[-1]) if i not in recovered)
    children, active = [], {}

    def assign(pipe):
        i = None if monitor.stopping else next(pending, None)
        if i is None:
            pipe.send_bytes(b"")
        else:
            pipe.send_bytes(str(i).encode())
            active[pipe] = i

    try:
        for _ in range(workers):
            if monitor.stopping:
                break
            pipe, child = ctx.Pipe()
            inherited = [pipe] + [p for p, _ in children]
            process = ctx.Process(target=_worker, args=(child, inherited, compute, layout, options, inputs))
            process.start()
            child.close()
            children.append((pipe, process))
            assign(pipe)
        while active:
            for pipe in wait(active):
                index = active.pop(pipe)
                try:
                    line = pipe.recv_bytes()
                except EOFError as exc:
                    raise ValueError(f"range shard {index} exited without a result") from exc
                assign(pipe)
                yield line
        for _, process in children:
            process.join()
            require(process.exitcode == 0, "range worker failed")
    finally:
        # On a failed callback or output write an active child may be
        # blocked sending its result. Only this invocation's children exist here.
        for pipe, process in children:
            pipe.close()
            if process.is_alive():
                process.kill()
            process.join()
            process.close()


class _Progress:
    def __init__(self, monitor, history):
        self.monitor = monitor
        self.history = history
        self.last = 0
        self.started = monitor.started

    def emit(self, unit, done, total, initial=0, *, force=False, failure=None, stream=None):
        now = time.monotonic()
        if not force and done not in (initial + 1, total) and now - self.last < 0.5:
            return
        self.last = now
        if stream is not None:
            stream.flush()
            os.fsync(stream.fileno())
        if self.monitor.latest["unit"] != unit:
            self.monitor.started = self.started if unit == "range_shards" else now
        self.monitor.initial = initial
        self.monitor.latest = dict(unit=unit, completed=done, total=total)
        row = self.monitor.sample(failure=failure)
        self.history.write(encode(dict(row, unixTime=time.time())) + b"\n")
        self.history.flush()
        return row


def _compute(spec, monitor, progress, output, compute, inputs):
    params = spec["parameters"]
    layout = _layout(spec)
    total = layout[-1]
    available = len(os.sched_getaffinity(0))
    predecessor = managed.checkpoint_source(spec)
    with output.open("xb") as stream:
        if predecessor is None:
            header = _header(spec)
            stream.write(header)
            recovered, digest = set(), hashlib.sha256(header)
        else:
            source, original, previous = predecessor
            count = _credit(previous, total)
            if count:
                progress.emit("range_restore", 0, count, force=True)
            recovered, digest = _scan(source, spec, original, count, copy=stream,
                                      observe=lambda n: progress.emit("range_restore", n, count))
        initial = done = len(recovered)
        workers = min(available, params.get("workers", available), total - initial)
        progress.emit("range_shards", done, total, initial, force=True, stream=stream)
        jobs = _dispatch(compute, layout, params.get("options", {}), inputs, workers, recovered, monitor)
        with closing(jobs):
            for line in jobs:
                stream.write(line)
                digest.update(line)
                done += 1
                progress.emit("range_shards", done, total, initial, stream=stream)
        stream.flush()
        os.fsync(stream.fileno())
        expected = dict(identity="sha256:" + digest.hexdigest(), size=stream.tell())
    managed.sync(output.parent)
    require(done == total or monitor.stopping, "range execution stopped before the end")
    del recovered
    if done:
        progress.emit("range_check", 0, done, force=True)
    _scan(output, spec, expected, done, observe=lambda n: progress.emit("range_check", n, done))
    return initial, done, total, expected["identity"]


def run(compute, request):
    """Run compute(lo, hi, options, inputs) under a local execution request."""
    spec, destination, monitor = managed.begin(request)
    issue = "dependency_mismatch"
    work = None
    try:
        monitor.sample()
        require(calculate.source_pin() == spec["parameters"]["calculationPackage"],
                "calculation package changed")
        issue = "input_invalid"
        _layout(spec)
        work = Path(tempfile.mkdtemp(dir=destination.parent, prefix="rh-range-"))
        output = work / "ranges.jsonl"
        with (work / "progress.jsonl").open("xb") as history:
            progress = _Progress(monitor, history)
            with tempfile.TemporaryDirectory(dir=work) as snapshot:
                inputs = tuple(Path(managed.declared_file(Path(snapshot), str(i), name, spec["inputs"][i]))
                               for i, name in enumerate(spec["parameters"].get("inputPaths", [])))
                issue = "check_failed"
                initial, done, total, identity = _compute(spec, monitor, progress, output, compute, inputs)
            code = 75 if monitor.stopping else 0
            row = progress.emit("range_shards", done, total, initial, force=True,
                                failure="interrupted" if code else None)
            return managed.receipt(spec, destination, row, [output], code, expected={output: identity}, scope=SCOPE)
    except (OSError, ValueError, TypeError, KeyError, OverflowError, MemoryError) as exc:
        if isinstance(exc, MemoryError) or getattr(exc, "errno", None) == errno.ENOMEM:
            issue = "out_of_memory"
        elif getattr(exc, "errno", None) == errno.ENOSPC:
            issue = "storage_full"
        try:
            monitor.sample(failure=issue)
        except OSError:
            pass
        print(json.dumps(dict(failureCode=issue, detail=str(exc), work=str(work) if work else None)),
              file=sys.stderr)
        return 1
