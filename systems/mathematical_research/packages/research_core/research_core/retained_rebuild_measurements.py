"""Best-effort, bounded measurements of one retained rebuild attempt.

This is diagnostic state, never a recovery cursor. Transaction clocks include
BEGIN through COMMIT/rollback; COMMIT time is an inclusive subset. Stage clocks
attribute that whole call to the stage reported at entry, not isolated native
work. Work snapshots are endpoints, never differences/sums across reset scopes.
"""
from __future__ import annotations

import copy
from pathlib import Path
import shutil
import stat
import sys
import time
from typing import Any, Callable, Mapping

from .retained_rebuild_contract import (
    MEASUREMENT_SCHEMA, MEASUREMENT_OWNERS, STAGES, unavailable_measurements, validate_measurements, validate_bulk_measurements,
)


def _clock() -> int:
    return time.perf_counter_ns()


def _process() -> tuple[int, int | None]:
    # CPU includes this process's native threads, not other cgroup processes.
    # Linux ru_maxrss is process-lifetime high water, not an attempt delta.
    rss = None
    if sys.platform == "linux":
        import resource
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
    return time.process_time_ns(), rss


def _owner() -> dict[str, Any]:
    return {"calls": 0, "committed": 0, "rolled_back": 0, "unknown": 0,
        "timed_calls": 0, "elapsed_ns": 0, "max_ns": 0,
        "commit_calls": 0, "commit_timed_calls": 0, "commit_elapsed_ns": 0, "commit_max_ns": 0,
        "first_observed_checkpoint": None, "last_observed_checkpoint": None}


def _stage() -> dict[str, Any]:
    return {"calls": 0, "timed_calls": 0, "elapsed_ns": 0, "max_ns": 0,
        "wall_ns": 0, "entries": 0, "first_work": None, "last_work": None}


class AttemptMeasurements:
    def __init__(self, root: Path):
        self.root = root
        self.complete = True
        self.started: int | None = None
        self.cpu_started: int | None = None
        self.active: dict[str, dict[str, Any]] = {}
        self.current_stage: str | None = None
        self.stage_started: int | None = None
        self.bulk_reader: Callable[[], Mapping[str, Any]] | None = None
        self.value: dict[str, Any] = {"schema": MEASUREMENT_SCHEMA, "complete": True,
            "elapsed_ns": None, "process_cpu_ns": None, "process_peak_rss_bytes": None,
            "transactions": {name: _owner() for name in MEASUREMENT_OWNERS}, "stages": {}, "bulk": None,
            "storage": {"samples": 0, "known_files_bytes": None, "known_files_peak_bytes": None,
                "filesystem_free_bytes": None, "filesystem_min_free_bytes": None}}
        try:
            self.started = _clock()
            self.cpu_started, _ = _process()
        except Exception:
            self.complete = False

    def sample_bulk(self) -> None:
        """Fixed attempt costs, outside native callbacks, at existing cadence."""
        if self.bulk_reader is not None:
            try:
                value = validate_bulk_measurements(self.bulk_reader())
                self.value["bulk"] = copy.deepcopy(value)
            except Exception:
                self.complete = False

    def freeze_bulk(self) -> None:
        self.sample_bulk()
        self.bulk_reader = None

    def stage(self, name: str) -> None:
        """Wall attribution to the reported stage, including non-unit work."""
        try:
            if name not in STAGES:
                raise ValueError("unknown reported stage")
            now = _clock()
            if self.current_stage is not None and self.stage_started is not None:
                self.value["stages"][self.current_stage]["wall_ns"] += max(0, now - self.stage_started)
            row = self.value["stages"].setdefault(name, _stage())
            if self.current_stage != name:
                row["entries"] += 1
            self.current_stage, self.stage_started = name, now
        except Exception:
            self.current_stage, self.stage_started = None, None
            self.complete = False

    def event(self, owner: str, event: str, stage: str) -> None:
        """Never query SQLite or let instrumentation change its outcome."""
        try:
            if owner not in MEASUREMENT_OWNERS or stage not in STAGES:
                raise ValueError("unknown measurement owner/stage")
            row = self.value["transactions"][owner]
            if event == "begin":
                if owner in self.active:
                    raise ValueError("nested measured transaction")
                row["calls"] += 1
                self.active[owner] = {"stage": stage, "start": None, "commit_start": None,
                    "commit_attempted": False, "outcome": "unknown", "commit_ns": None}
                self.active[owner]["start"] = _clock()
                return
            active = self.active[owner]
            if event == "commit_start":
                active["commit_attempted"] = True
                row["commit_calls"] += 1
                active["commit_start"] = _clock()
            elif event == "committed":
                active["outcome"] = "committed"
                if active["commit_start"] is not None:
                    active["commit_ns"] = max(0, _clock() - active["commit_start"])
            elif event == "rolled_back":
                # A failed COMMIT is not proven uncommitted merely because a
                # later rollback/no-active-transaction observation succeeded.
                if not active["commit_attempted"]:
                    active["outcome"] = "rolled_back"
            elif event == "end":
                active = self.active.pop(owner)
                row[active["outcome"]] += 1
                if active["outcome"] == "unknown":
                    self.complete = False
                phase = self.value["stages"].setdefault(active["stage"], _stage())
                phase["calls"] += 1
                if active["commit_ns"] is not None:
                    duration = active["commit_ns"]
                    row["commit_timed_calls"] += 1
                    row["commit_elapsed_ns"] += duration
                    row["commit_max_ns"] = max(row["commit_max_ns"], duration)
                if active["start"] is not None:
                    duration = max(0, _clock() - active["start"])
                    for target in (row, phase):
                        target["timed_calls"] += 1
                        target["elapsed_ns"] += duration
                        target["max_ns"] = max(target["max_ns"], duration)
            else:
                raise ValueError("unknown measurement event")
        except Exception:
            self.complete = False

    def checkpoint(self, owner: str, value: Mapping[str, Any], unit: str) -> None:
        try:
            endpoint = {"checkpoint": dict(value), "unit": unit}
            row = self.value["transactions"][owner]
            # These are actual observations, not promised pre-work baselines:
            # extraction/verification can first be observed after a commit.
            if row["first_observed_checkpoint"] is None:
                row["first_observed_checkpoint"] = endpoint
            row["last_observed_checkpoint"] = endpoint
        except Exception:
            self.complete = False

    def work(self, stage: str, value: Mapping[str, Any]) -> None:
        try:
            if stage not in STAGES:
                raise ValueError("unknown measured work stage")
            row = self.value["stages"].setdefault(stage, _stage())
            endpoint = {name: value[name] for name in ("unit", "completed_units", "total_units")}
            if row["first_work"] is None:
                row["first_work"] = endpoint
            row["last_work"] = endpoint
        except Exception:
            self.complete = False

    def snapshot(self) -> dict[str, Any]:
        """Called only at existing emission cadence/terminal, no corpus scans."""
        self.sample_bulk()
        if self.current_stage is not None:
            self.stage(self.current_stage)
        try:
            if self.started is not None:
                self.value["elapsed_ns"] = max(0, _clock() - self.started)
            cpu, rss = _process()
            if self.cpu_started is not None:
                self.value["process_cpu_ns"] = max(0, cpu - self.cpu_started)
            self.value["process_peak_rss_bytes"] = rss
        except Exception:
            self.complete = False
        try:
            total = 0
            # Fixed known owners only; excludes CAS, immutable runs, TEMP
            # spills and files created/deleted between these sampled instants.
            for relative in ("workspace/workspace.sqlite3", "work/sources.sqlite3", "work/verification.sqlite3"):
                for suffix in ("", "-wal", "-shm", "-journal"):
                    path = self.root / (relative + suffix)
                    try:
                        item = path.lstat()
                    except FileNotFoundError:
                        continue
                    if not stat.S_ISREG(item.st_mode) or path.is_symlink():
                        raise ValueError("measurement path is not an ordinary file")
                    total += item.st_size
            free = shutil.disk_usage(self.root).free
            storage = self.value["storage"]
            storage.update(samples=storage["samples"] + 1, known_files_bytes=total,
                known_files_peak_bytes=max(storage["known_files_peak_bytes"] or 0, total),
                filesystem_free_bytes=free,
                filesystem_min_free_bytes=min(storage["filesystem_min_free_bytes"]
                    if storage["filesystem_min_free_bytes"] is not None else free, free))
        except Exception:
            self.complete = False
        self.value["complete"] = self.complete
        try:
            return validate_measurements(copy.deepcopy(self.value))
        except Exception:
            self.complete = False
            # A missing measurement is explicit; scientific receipt survives.
            return unavailable_measurements()
