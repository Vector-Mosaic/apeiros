"""Run complete Cartesian plans concurrently, one ordinary checked stream per index."""

from __future__ import annotations

import argparse
from collections import deque
from contextlib import contextmanager, redirect_stdout
import errno
import fcntl
import hashlib
import io
import json
import multiprocessing
from multiprocessing.connection import wait
import os
from pathlib import Path
import re
import signal
import stat
import time
from types import SimpleNamespace

if __package__:
    from . import center_capacity, stream
else:
    import center_capacity
    import stream

q, require = stream.q, stream.require
ROOT_FILES = {"binding.json", "progress.json", "progress.jsonl", "report.json"}
PART_NAME = re.compile(r"part-(0|[1-9][0-9]*)")


@contextmanager
def locked(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def singleton_digest(plan):
    # Bind the exact canonical singleton without copying the potentially
    # large payload to wrap it in a temporary one-element batch.
    digest = hashlib.sha256(b'{"plans":[')
    digest.update(plan[0])
    digest.update(b'],"schema":"level90-batch.v1"}')
    return digest.hexdigest()


def child_binding(base, plan):
    return {**base, "batch_sha256": singleton_digest(plan)}


def identity(args, raw, plans):
    base = stream.identity(args, raw)
    require(base["jet"]["method"] == "chart-fixed" and not base["paired"],
            "parallel execution requires unpaired chart-fixed plans")
    # Preserve every occurrence, including repeated identical plans. The
    # singleton runner retains its own binding and uses index zero locally.
    slots = [[i, plan[1], q.sha(q.canonical(child_binding(base, plan)))] for i, plan in enumerate(plans)]
    sources = (__file__, center_capacity.__file__, center_capacity.guest_capacity.__file__)
    return {"schema": "level90-parallel.v1", "stream": base, "parts": slots,
            "sources": {Path(f).name: q.file_sha(Path(f)) for f in sources}}


def participant(args, i, plan, expected_run):
    # Linux fork inherits the outer directory lock, so the parent cannot be
    # replaced while a participant still owns its slot. Route group stops via
    # the coordinator and the stream's own orderly stop protocol.
    signal.signal(signal.SIGTERM, stream.request_stop)
    signal.signal(signal.SIGINT, stream.request_stop)
    os.setsid()
    path = args.out / f"part-{i}"
    child = SimpleNamespace(binary=args.binary, out=path, comparator=None, jet_library=args.jet_library)
    with locked(path), redirect_stdout(io.StringIO()):
        # The tuple inherited by fork contains only immutable values. Check
        # its exact singleton bytes and the current runtime independently
        # against the parent's slot. qualify.py still parses current.plan.
        binding = stream.identity_for_digest(child, singleton_digest(plan))
        require(q.sha(q.canonical(binding)) == expected_run, "singleton binding mismatch")
        code = stream.run_validated(child, [plan], binding)
    raise SystemExit(code)


def summary(entries, digest, run, jet):
    report = stream.summarize(entries, digest, run)
    report.update(jet_method=jet["method"], model_error_per_jet=jet["model"],
                  jet_library_sha256=jet["library_sha256"])
    return report


def recover(root, i, plan, binding, run, *, finished=False):
    """Verify a slot before counting rows or accepting its contribution."""
    path = root / f"part-{i}"
    if not path.exists() and not path.is_symlink():
        require(not finished, "missing finished part")
        return 0, None
    stream.directory(path)
    with locked(path):
        names = set()
        for member in path.iterdir():
            name = member.name
            if name in ("active", "partial"):
                stream.directory(member)
            else:
                require(name in ROOT_FILES | {"commit.json", "current.plan"}, "unknown singleton member")
                stream.regular(member)
            names.add(name)
        if not names and not finished:
            return 0, None
        base = binding["stream"]
        index, digest, child_run = binding["parts"][i]
        require(index == i and digest == plan[1] and "binding.json" in names
                and q.file_sha(path / "binding.json") == child_run, "singleton binding mismatch")
        entries = []
        if "partial" in names:
            partials = {p.name for p in (path / "partial").iterdir()}
            require(partials <= {"center-0.json"}, "unknown singleton contribution")
            if partials:
                entry = stream.unpack(path / "partial/center-0.json")
                require(type(entry["index"]) is int, "invalid singleton index")
                stream.validate(entry, child_run, 0, plan)
                entries.append(entry)
        if "commit.json" in names:
            stream.retire(path, child_run, [plan], entries)
        if not entries:
            require(not finished and "report.json" not in names, "missing singleton contribution")
            if "current.plan" in names:
                require(q.file_sha(path / "current.plan") == digest, "changed active plan")
            rows, _ = stream.active_state(path / "active", digest, jet=base["jet"])
            if "progress.json" in names:
                saved = stream.read(path / "progress.json")["completed"]
                require(type(saved) is int and 0 <= saved <= rows, "missing acknowledged singleton work")
            return rows, None
        require(not (path / "active").exists() and "current.plan" not in names, "unexpected finished scratch")
        if finished or "report.json" in names:
            report = summary(entries, singleton_digest(plan), child_run, base["jet"])
            require("report.json" in names and (path / "report.json").read_bytes() == q.canonical(report),
                    "singleton report differs from checked contribution")
        result = dict(entries[0], run=run, index=i, part_binding_sha256=child_run)
        stream.validate(result, run, i, plan)
        return stream.STEPS, result


class Progress:
    def __init__(self, out, rows):
        self.start = time.monotonic()
        self.out = out
        self.rows = rows
        self.initial = self.completed = sum(rows)
        self.total = len(rows) * stream.STEPS
        self.centers = rows.count(stream.STEPS)
        self.waiting = self.draining = False
        self.stats = dict(peak_active=0, launched=0, recovered_centers=self.centers, capacity_waits=0)
        self.publish("ready", 0)

    def update(self, i, value):
        require(type(value) is int and self.rows[i] <= value <= stream.STEPS, "inconsistent part progress")
        if value > self.rows[i]:
            self.completed += value - self.rows[i]
            self.centers += value == stream.STEPS
            self.rows[i] = value

    def publish(self, phase, active, failure=None):
        pending = len(self.rows) - self.stats["recovered_centers"] - self.stats["launched"]
        item = dict(unit="center_steps", completed=self.completed, initialCompleted=self.initial,
                    total=self.total, elapsedSeconds=time.monotonic()-self.start,
                    parallel=dict(self.stats, active=active, pending=pending, completed_centers=self.centers,
                                  waiting_for_capacity=self.waiting, draining=self.draining),
                    phase=phase)
        if failure:
            item["failureCode"] = failure
        q.publish(self.out / "progress.json", q.canonical(item))
        if phase != "progress":
            with (self.out / "progress.jsonl").open("ab") as log:
                log.write(q.canonical(dict(item, unixTime=time.time())) + b"\n")


def live_progress(path):
    """Observe only snapshots from the active stream's atomic publisher."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink <= 1, "unexpected live progress file")
        if not info.st_nlink:
            # Replaced after open. Skip this observation. Only recover()
            # accepts a durable contribution, with strict membership checks.
            return None
        return json.load(source)


def stop_children(active):
    for process in active.values():
        if process.is_alive():
            process.terminate()


def dispatch(args, plans, binding, run, results, progress):
    pending = deque(i for i, entry in enumerate(results) if entry is None)
    active = {}
    context = multiprocessing.get_context("fork")
    reconsider = True
    try:
        while active or pending:
            if stream.stopping:
                if not progress.draining:
                    stop_children(active)
                    progress.waiting = False
                    progress.draining = True
                    progress.publish("draining", len(active))
                if not active:
                    break
            elif pending and reconsider:
                try:
                    slots = center_capacity.capacity([plans[i] for i in pending],
                                                     {i: plans[i] for i in active}, args.out)
                except OSError as exc:
                    if exc.errno != errno.ENOSPC or active:
                        raise
                    if stream.stopping:
                        continue
                    progress.publish("blocked", 0, "disk_estimate_exceeds_available")
                    return 79
                if stream.stopping:
                    continue
                require(type(slots) is int and slots >= 0, "invalid parallel capacity")
                if slots:
                    progress.waiting = False
                    for _ in range(min(slots, len(pending))):
                        if stream.stopping:
                            break
                        i = pending.popleft()
                        process = context.Process(target=participant,
                                                  args=(args, i, plans[i], binding["parts"][i][2]))
                        process.start()
                        active[i] = process
                        progress.stats["launched"] += 1
                    progress.stats["peak_active"] = max(progress.stats["peak_active"], len(active))
                    progress.publish("launched", len(active))
                elif not active:
                    progress.waiting = False
                    progress.publish("blocked", 0, "memory_estimate_exceeds_available")
                    return 78
                else:
                    # Estimating headroom can visit hundreds of active
                    # processes. Reconsider after work advances or exits.
                    reconsider = False
                    if not progress.waiting:
                        progress.waiting = True
                        progress.stats["capacity_waits"] += 1
                        progress.publish("pressure", len(active))
            if not active:
                continue

            wait([p.sentinel for p in active.values()], timeout=0.05)
            before = progress.completed
            settled = False
            for i, process in list(active.items()):
                code = process.exitcode
                if code is None:
                    path = args.out / f"part-{i}" / "progress.json"
                    value = live_progress(path)
                    if value is not None:
                        require(value["unit"] == "center_steps" and value["total"] == stream.STEPS
                                and type(value["completed"]) is int and 0 <= value["completed"] <= stream.STEPS,
                                "unexpected singleton progress")
                        # Credit the last step only after checking the durable receipt.
                        progress.update(i, max(progress.rows[i], min(value["completed"], stream.STEPS-1)))
                    continue
                process.join()
                process.close()
                del active[i]
                if code == 75:
                    stream.request_stop()
                elif code:
                    raise RuntimeError(f"parallel center {i} failed with exit {code}")
                count, results[i] = recover(args.out, i, plans[i], binding, run, finished=code == 0)
                progress.update(i, count)
                settled = True
            if settled or before != progress.completed:
                reconsider = True
                progress.publish("settled" if settled else "progress", len(active))
    finally:
        if active:
            stop_children(active)
            for process in active.values():
                process.join()
                process.close()
    if stream.stopping:
        progress.draining = progress.waiting = False
        progress.publish("saved", 0)
        return 75
    require(progress.completed == progress.total and all(results), "incomplete parallel batch")
    return 0


def run(args):
    raw = args.batch.read_bytes()
    plans = stream.parse_batch(raw, compact=True)
    binding = identity(args, raw, plans)
    del raw
    root = args.out
    encoded = q.canonical(binding)
    run_id = q.sha(encoded)
    bound = root / "binding.json"
    if not bound.exists():
        require(not any(root.iterdir()), "refusing to initialize an occupied directory")
        q.publish(bound, encoded)
    for path in root.iterdir():
        if path.name in ROOT_FILES:
            stream.regular(path)
        else:
            match = PART_NAME.fullmatch(path.name)
            require(match and int(match[1]) < len(plans), "unexpected parallel part")
            stream.directory(path)
    require(q.file_sha(bound) == run_id, "parallel source, runtime or batch differs")
    rows, results = [], []
    for i, plan in enumerate(plans):
        count, entry = recover(root, i, plan, binding, run_id)
        rows.append(count)
        results.append(entry)
    progress = Progress(root, rows)
    try:
        target = root / "report.json"
        require(not target.exists() or all(results), "parallel report precedes verified contributions")
        code = dispatch(args, plans, binding, run_id, results, progress)
        if code:
            return code
        base = binding["stream"]
        report = summary(results, base["batch_sha256"], run_id, base["jet"])
        if target.exists():
            saved = stream.read(target)
            stats = saved.pop("parallel")
            require(saved == report and set(stats) == set(progress.stats)
                    and all(type(n) is int and n >= 0 for n in stats.values())
                    and stats["launched"] + stats["recovered_centers"] == len(plans)
                    and stats["peak_active"] <= stats["launched"]
                    and bool(stats["peak_active"]) == bool(stats["launched"]), "parallel report changed")
        else:
            q.publish(target, q.canonical(dict(report, parallel=progress.stats)))
        progress.publish("completed", 0)
        print(json.dumps(dict(status="completed", centers=len(plans), report=str(target),
                              sha256=q.file_sha(target))))
        return 0
    except Exception as exc:
        progress.publish("failed", 0, type(exc).__name__)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True, help="staged contract executable")
    parser.add_argument("--batch", type=Path, required=True, help="private ordered level90-batch.v1 JSON")
    parser.add_argument("--out", type=Path, required=True, help="dedicated run directory, repeat to resume")
    parser.add_argument("--jet-library", type=Path, required=True, help="staged fixed Cartesian library")
    parser.set_defaults(comparator=None)
    args = parser.parse_args()
    require(args.batch.is_file() and not args.batch.is_symlink(), "expected a regular batch file")
    args.binary = args.binary.resolve(strict=True)
    signal.signal(signal.SIGTERM, stream.request_stop)
    signal.signal(signal.SIGINT, stream.request_stop)
    with locked(args.out):
        return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
