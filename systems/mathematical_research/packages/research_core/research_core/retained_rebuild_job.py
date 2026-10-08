"""The retained rebuild's single durable unit/stop/readback owner.

Each component's output and authoritative cursor share its owning SQLite
transaction. This catalog owns target construction; summaries of the separate
extraction and verification databases are downstream observations, not a claim
of cross-database atomicity. File snapshots are readback, not checkpoint inputs.
A failed or stopped job is retained, never cleaned up.
"""

from __future__ import annotations

import hashlib
import os
import signal
import sqlite3
import stat
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

from .json_support import canonical_json_bytes, loads_strict_json_object
from .retained_rebuild_contract import (
    ACTIONS, PHASES, STAGES, WORK_UNITS, PROGRESS_SCHEMA, RESULT_SCHEMA, RebuildContractError,
    request_digest, safe_failure, validate_completion, validate_id, validate_progress, validate_request,
    unavailable_measurements, validate_result, validate_construction, construction_checkpoint_phase, validate_cleanup,
    validate_qualification, qualification_advanced,
)
from .retained_rebuild_measurements import AttemptMeasurements
from .workspace_paths import _assert_no_reparse_chain


JOB_DDL = (
    "CREATE TABLE rhx_rebuild_job (singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
    "request_sha256 TEXT NOT NULL, request_json TEXT NOT NULL, state_json TEXT NOT NULL)"
)


class RebuildUnitExceeded(RuntimeError):
    """A unit failed its execution budget; prior durable work remains reusable."""


class StopRequested(BaseException):
    """Private cooperative stop, never scientific failure or a completed build."""


class StopControl:
    def __init__(self) -> None:
        self.requested = False
        self.signal_number: int | None = None

    def request(self, number: int | None = None) -> None:
        self.requested = True
        self.signal_number = number

    def check(self) -> None:
        if self.requested:
            raise StopRequested()

    @contextmanager
    def installed(self) -> Iterator[None]:
        previous: dict[int, Any] = {}
        try:
            for number in (signal.SIGTERM, signal.SIGINT):
                previous[number] = signal.getsignal(number)
                signal.signal(number, lambda received, _frame: self.request(received))
            yield
        finally:
            for number, handler in previous.items():
                signal.signal(number, handler)


def _plain_path(path: Path, *, exists: bool) -> Path:
    if not path.is_absolute():
        raise RebuildContractError("retained job path must be absolute")
    _assert_no_reparse_chain(path)
    if exists and not stat.S_ISREG(path.lstat().st_mode):
        raise RebuildContractError("retained job file is not ordinary")
    if path.exists() and not stat.S_ISREG(path.lstat().st_mode):
        raise RebuildContractError("retained job file is not ordinary")
    return path


def atomic_snapshot(path: Path, value: Mapping[str, Any]) -> None:
    """Publish already bounded public facts with fsync before and after rename."""
    _plain_path(path, exists=False)
    data = canonical_json_bytes(value)
    descriptor, temporary_name = tempfile.mkstemp(prefix=".readback-", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        if os.name == "posix":
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        # This exact task-created temporary contains only a readback snapshot.
        # Durable database/output and published evidence are never removed here.
        if temporary.exists():
            temporary.unlink()


def initial_state() -> dict[str, Any]:
    return {
        "phase": "input_verification", "sequence": 0, "completed_units": 0,
        "completed_bytes": 0, "built": False, "sealed": False, "qualified": False,
        "completion": None, "unit": "bytes", "components": {},
    }


def _state(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != set(initial_state()):
        raise RebuildContractError("invalid durable rebuild state")
    if value["phase"] not in PHASES:
        raise RebuildContractError("invalid durable rebuild phase")
    if value["unit"] not in WORK_UNITS:
        raise RebuildContractError("invalid durable rebuild unit")
    if (not isinstance(value["components"], dict)
            or not set(value["components"]).issubset({"input", "source", "preparation", "assembly", "closure", "verification"})
            or any(not isinstance(item, dict) for item in value["components"].values())):
        raise RebuildContractError("invalid private component checkpoint")
    for name in ("sequence", "completed_units", "completed_bytes"):
        if type(value[name]) is not int or not 0 <= value[name] <= (1 << 63) - 1:
            raise RebuildContractError("invalid durable rebuild count")
    for name in ("built", "sealed", "qualified"):
        if type(value[name]) is not bool:
            raise RebuildContractError("invalid durable rebuild closure")
    if value["sealed"] and not value["built"] or value["qualified"] and not value["sealed"]:
        raise RebuildContractError("invalid durable rebuild closure")
    if value["built"] != isinstance(value["completion"], dict):
        raise RebuildContractError("durable build completion is not bound")
    if value["completion"] is not None:
        validate_completion(value["completion"])
    return value


class RetainedJob:
    """One attempt over a retained output database, with no cleanup lifecycle."""

    def __init__(
        self, connection: sqlite3.Connection, request: Mapping[str, Any], *,
        job_root: Path, attempt_id: str, action: str, stop: StopControl,
    ) -> None:
        if action not in ACTIONS:
            raise RebuildContractError("unsupported retained rebuild action")
        self.connection = connection
        self.request = validate_request(request)
        self.request_sha256 = request_digest(self.request)
        self.job_root = job_root
        self.attempt_id = validate_id(attempt_id, "attempt identity")
        self.action = action
        self.stop = stop
        self.diagnostics_complete = True
        self.checkpoint_verified = True
        self.observation_sequence = 0
        self._component_checkpoint: dict[str, Any] | None = None
        self.qualification_sha256: str | None = None
        self.meaningful_unix_ns = 0
        self._last_emitted = float("-inf")
        self._work = {"unit": "bytes", "completed_units": 0, "total_units": None, "pending_units": None,
                      "read_bytes": 0, "written_bytes": 0}
        self._construction: dict[str, Any] | None = None
        self._construction_checkpoint: dict[str, Any] | None = None
        self._cleanup: dict[str, Any] | None = None
        self._cleanup_checkpoint: dict[str, Any] | None = None
        self._qualification: dict[str, Any] | None = None
        self._qualification_checkpoint: dict[str, Any] | None = None
        self.state = self._load()
        self.stage = self.state["phase"]
        self._work["unit"] = self.state["unit"]
        self._work["completed_units"] = self.state["completed_units"]
        self._attempt_paths: dict[str, Path] | None = None
        self.measurements = None
        try:
            self.measurements = AttemptMeasurements(job_root)
            self.measurements.stage(self.stage)
            self.measure_checkpoint("target", self.checkpoint(), self.state["unit"])
        except Exception:
            self.diagnostics_complete = False

    def measure_transaction(self, owner: str, event: str) -> None:
        if owner in {"extraction", "verification"} and event == "commit_start":
            # Only the next actual owner read can verify its checkpoint. A
            # COMMIT may take effect and then raise; diagnostic failure below
            # must not leave the previous component observation authoritative.
            self.checkpoint_verified = False
        try:
            if self.measurements is not None:
                self.measurements.event(owner, event, self.stage)
                if not self.measurements.complete:
                    self.diagnostics_complete = False
        except Exception:
            self.diagnostics_complete = False
            if self.measurements is not None:
                self.measurements.complete = False

    def measure_checkpoint(self, owner: str, checkpoint: Mapping[str, Any], unit: str) -> None:
        try:
            if self.measurements is not None:
                self.measurements.checkpoint(owner, checkpoint, unit)
        except Exception:
            self.diagnostics_complete = False
            if self.measurements is not None:
                self.measurements.complete = False

    def measure_stage(self) -> None:
        try:
            if self.measurements is not None:
                self.measurements.stage(self.stage)
        except Exception:
            self.diagnostics_complete = False
            if self.measurements is not None:
                self.measurements.complete = False

    def measurement_snapshot(self) -> dict[str, Any]:
        try:
            if self.measurements is not None:
                value = self.measurements.snapshot()
                if not value["complete"]:
                    self.diagnostics_complete = False
                return value
        except Exception:
            pass
        self.diagnostics_complete = False
        return unavailable_measurements()

    def _readback(self, kind: str, value: dict[str, Any]) -> None:
        """Retain each attempt; publication is diagnostic, never a checkpoint."""
        try:
            if self._attempt_paths is None:
                paths = {}
                for name in ("progress", "result"):
                    directory = self.job_root / ("attempt-progress" if name == "progress" else "attempt-results")
                    _assert_no_reparse_chain(directory)
                    directory.mkdir(mode=0o700, exist_ok=True)
                    if not stat.S_ISDIR(directory.lstat().st_mode):
                        raise RebuildContractError("attempt readback directory is not ordinary")
                    path = directory / (self.attempt_id + ".json")
                    if path.exists() or path.is_symlink():
                        raise RebuildContractError("attempt readback identity is already retained")
                    paths[name] = path
                self._attempt_paths = paths
            atomic_snapshot(self._attempt_paths[kind], value)
        except Exception:
            self.diagnostics_complete = False
            value["diagnostics_complete"] = False
        try:
            atomic_snapshot(self.job_root / (kind + ".json"), value)
        except Exception:
            self.diagnostics_complete = False
            value["diagnostics_complete"] = False

    @classmethod
    def initialize(cls, connection: sqlite3.Connection, request: Mapping[str, Any]) -> None:
        """Create once inside the output's initial transaction, never reset."""
        if not connection.in_transaction:
            raise RebuildContractError("catalog creation requires output transaction")
        request = validate_request(request)
        connection.execute(JOB_DDL)
        connection.execute(
            "INSERT INTO rhx_rebuild_job VALUES (1,?,?,?)",
            (request_digest(request), canonical_json_bytes(request).decode(),
             canonical_json_bytes(initial_state()).decode()),
        )

    def _load(self) -> dict[str, Any]:
        rows = self.connection.execute(
            "SELECT request_sha256,request_json,state_json FROM rhx_rebuild_job WHERE singleton=1"
        ).fetchall()
        if len(rows) != 1:
            raise RebuildContractError("retained job catalog is missing")
        digest, raw_request, raw_state = rows[0]
        if digest != self.request_sha256 or request_digest(loads_strict_json_object(raw_request)) != digest:
            raise RebuildContractError("retained rebuild request does not match checkpoint", reason="binding_mismatch", operation="retained_checkpoint")
        return _state(dict(loads_strict_json_object(raw_state)))

    def checkpoint(self) -> dict[str, Any]:
        if self._component_checkpoint is not None:
            return {**self._component_checkpoint, "verified": self.checkpoint_verified}
        return {
            "owner": "target", "sequence": self.state["sequence"], "phase": self.state["phase"],
            "completed_units": self.state["completed_units"],
            "completed_bytes": self.state["completed_bytes"],
            "verified": self.checkpoint_verified,
        }

    def component_checkpoint(self, *, owner: str, sequence: int, phase: str,
                             completed_units: int, completed_bytes: int | None, unit: str) -> None:
        """Observe a freshly read actual component checkpoint, never persist it.

        The driver calls this only after committing/reopening that component DB.
        It does not turn the target catalog into a cross-database authority.
        """
        from .retained_rebuild_contract import _checkpoint
        if owner == "target":
            raise RebuildContractError("target cannot be an external checkpoint owner",
                                       reason="invalid_cursor", operation="retained_checkpoint")
        if unit not in WORK_UNITS:
            raise RebuildContractError("external checkpoint work unit is outside the closed vocabulary",
                                       reason="invalid_format", operation="retained_checkpoint")
        candidate = {"owner": owner, "sequence": sequence, "phase": phase,
                     "completed_units": completed_units, "completed_bytes": completed_bytes, "verified": True}
        _checkpoint(candidate)
        prior = self._component_checkpoint
        self._component_checkpoint = candidate
        self.checkpoint_verified = True
        self.state = {**self.state, "phase": phase, "unit": unit}
        if prior is None or any(candidate[key] != prior[key] for key in (
                "owner", "phase", "completed_units", "completed_bytes")):
            try:
                self.meaningful_unix_ns = time.time_ns()
            except Exception:
                self.diagnostics_complete = False
        self._work = {"unit": unit, "completed_units": completed_units, "total_units": None,
                      "pending_units": None, "read_bytes": None, "written_bytes": completed_bytes}
        self.measure_checkpoint(owner, candidate, unit)

    def _identity(self) -> dict[str, str]:
        return {
            "job_id": self.request["job_id"], "attempt_id": self.attempt_id,
            "request_sha256": self.request_sha256, "action": self.action,
        }

    def set_stage(self, stage: str) -> None:
        """Closed actual operation boundary, not an invented overall percent."""
        if stage not in STAGES:
            raise RebuildContractError("invalid retained operation stage")
        if stage != self.stage:
            self.stage = stage
            self.measure_stage()
            self.emit("stopping" if self.stop.requested else "active", force=True)

    def observe(self, work: Mapping[str, Any], *, stage: str | None = None,
                construction: Mapping[str, Any] | None = None,
                cleanup: Mapping[str, Any] | None = None,
                qualification: Mapping[str, Any] | None = None) -> None:
        """Best effort active-unit facts; never mutate checkpoint or query native."""
        try:
            if stage is not None and stage not in STAGES:
                raise RebuildContractError("invalid retained operation stage")
            if set(work) != set(self._work):
                raise RebuildContractError("invalid active work fields")
            # Validate a complete private snapshot before any visible mutation.
            candidate = dict(work)
            for name, value in candidate.items():
                if name == "unit":
                    if value not in WORK_UNITS:
                        raise RebuildContractError("invalid active work unit")
                    continue
                if value is None and name in ("total_units", "pending_units", "read_bytes", "written_bytes"):
                    continue
                if type(value) is not int or not 0 <= value <= (1 << 63) - 1:
                    raise RebuildContractError("invalid active work count")
            if candidate["total_units"] is not None and candidate["completed_units"] > candidate["total_units"]:
                raise RebuildContractError("active work exceeds known total")
            context = validate_construction(construction)
            cleanup_context = validate_cleanup(cleanup)
            qualification_context = validate_qualification(qualification)
            checkpoint = self.checkpoint()
            if context is not None:
                phase = construction_checkpoint_phase(context["phase"])
                # Before the first construction commit, the last observed
                # checkpoint can still belong to extraction. Do not borrow it.
                if (checkpoint["owner"] != "target" or not checkpoint["verified"]
                        or checkpoint["phase"] != phase or self.state["phase"] != phase):
                    context = None
            if cleanup_context is not None and (checkpoint["owner"] != "target" or not checkpoint["verified"]
                    or checkpoint["phase"] != "closure" or self.state["phase"] != "closure"):
                cleanup_context = None
            if qualification_context is not None and (checkpoint["owner"] != "verification" or not checkpoint["verified"]
                    or checkpoint["phase"] != "qualification" or self.state["phase"] != "qualification"):
                qualification_context = None
            now = time.time_ns()
            if (candidate["completed_units"] > self._work["completed_units"]
                    or qualification_advanced(self._qualification, qualification_context)):
                self.meaningful_unix_ns = now
            stage_changed = stage is not None and stage != self.stage
            if stage is not None:
                self.stage = stage
            if stage_changed:
                self.measure_stage()
            self._work = candidate
            self._construction = context
            self._construction_checkpoint = checkpoint if context is not None else None
            self._cleanup = cleanup_context
            self._cleanup_checkpoint = checkpoint if cleanup_context is not None else None
            self._qualification = qualification_context
            self._qualification_checkpoint = checkpoint if qualification_context is not None else None
            if self.measurements is not None:
                self.measurements.work(self.stage, candidate)
            self.emit("stopping" if self.stop.requested else "active", force=stage_changed)
        except Exception:
            self.diagnostics_complete = False

    def emit(self, status: str, *, failure: BaseException | None = None, force: bool = False) -> None:
        """A diagnostic error cannot replace scientific error or committed work."""
        try:
            now = time.monotonic()
            if not force and now - self._last_emitted < 1.0:
                return
            sequence = self.observation_sequence + 1
            resources = self.request["resources"]
            measurements = self.measurement_snapshot()
            checkpoint = self.checkpoint()
            # Failed/unknown COMMIT or a later checkpoint without its observer
            # cannot publish prior context as the new durable work snapshot.
            context = self._construction if (checkpoint["verified"]
                and checkpoint == self._construction_checkpoint
                and self.state["phase"] in ("ordinary_build", "temporal_build")) else None
            cleanup = self._cleanup if (checkpoint["verified"] and checkpoint == self._cleanup_checkpoint
                and self.state["phase"] == "closure") else None
            qualification = self._qualification if (checkpoint["verified"] and checkpoint == self._qualification_checkpoint
                and self.state["phase"] == "qualification") else None
            value = validate_progress({
                "schema": PROGRESS_SCHEMA, **self._identity(), "status": status,
                "phase": self.state["phase"], "stage": self.stage, "observation_sequence": sequence,
                "observed_unix_ns": time.time_ns(), "meaningful_unix_ns": self.meaningful_unix_ns,
                "checkpoint": checkpoint, "work": self._work, "construction": context, "cleanup": cleanup,
                "qualification": qualification,
                # This connection does not own extraction/verification units.
                # Its held read transaction is not replayable builder work.
                "recovery": {"replay_units": int(self.connection.in_transaction)
                             if self.checkpoint_verified and self._component_checkpoint is None else None,
                             "unit_target_ms": resources["unit_target_ms"],
                             "stop_timeout_seconds": resources["stop_timeout_seconds"]},
                "diagnostics_complete": self.diagnostics_complete,
                "failure": safe_failure(failure) if failure is not None else None,
                "measurements": measurements,
            })
            self._readback("progress", value)
            self.observation_sequence = sequence
            self._last_emitted = now
        except Exception:
            self.diagnostics_complete = False

    def run_unit(self, operation: Callable[[sqlite3.Connection, Mapping[str, int | float]], Mapping[str, Any]], *,
                 observation: Callable[[], None] | None = None) -> None:
        """Commit a bounded operation and successor catalog in the same transaction.

        `operation` uses only this connection for durable output/cursors, does not
        commit, and returns exact successor phase/counts.  SQLite's handler is on
        this newly owned connection only; it is not a native stats callback.
        """
        self.stop.check()
        if self.connection.in_transaction:
            raise RebuildContractError("nested rebuild transaction")
        previous = dict(self.state)
        resources = self.request["resources"]
        deadline = time.monotonic() + resources["unit_target_ms"] / 1000
        expired = False

        def interrupt_sql() -> int:
            nonlocal expired
            expired = time.monotonic() >= deadline
            return int(self.stop.requested or expired)

        self.measure_transaction("target", "begin")
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            self.connection.set_progress_handler(interrupt_sql, 10_000)
            byte_budget = min(resources["memory_bytes"] // 8, 64 * 1024 * 1024)
            # Construction owns deadline/byte admission and a separate cap on
            # zero-work transitions. This high safety count is not its ordinary
            # transaction quantum; other independent component owners retain
            # their existing selected row target.
            rows = min(1_000_000, max(256, byte_budget // 16)) if previous["phase"] in {"ordinary_build", "temporal_build"} else 256
            successor = dict(operation(self.connection, {
                "max_units": rows, "max_bytes": byte_budget,
                "unit_target_ms": resources["unit_target_ms"],
                "deadline_monotonic": deadline,
            }))
            if not self.connection.in_transaction:
                raise RebuildContractError("component committed outside checkpoint owner")
            # The deadline stops admission/active SQL work, not a successful
            # bounded operation that has already returned its valid successor.
            # Finish the scalar checkpoint even if scheduling time elapsed.
            self.connection.set_progress_handler(None, 0)
            successor["sequence"] = previous["sequence"] + 1
            successor = _state(successor)
            # Counts may reset only on a declared phase transition.
            if successor["phase"] == previous["phase"] and successor["unit"] == previous["unit"] and (
                successor["completed_units"] < previous["completed_units"]
                or successor["completed_bytes"] < previous["completed_bytes"]
            ):
                raise RebuildContractError("checkpoint work went backwards")
            self.connection.execute(
                "UPDATE rhx_rebuild_job SET state_json=? WHERE singleton=1",
                (canonical_json_bytes(successor).decode(),),
            )
            # Finish the tiny transaction boundary; interruption cannot produce
            # a half-output/half-cursor checkpoint.  The commit cost is measured
            # by route qualification, not concealed behind an async cancel.
            self.connection.set_progress_handler(None, 0)
            self.measure_transaction("target", "commit_start")
            self.connection.execute("COMMIT")
            self.measure_transaction("target", "committed")
            self.state = successor
            self._component_checkpoint = None
            self.checkpoint_verified = True
            self.measure_checkpoint("target", self.checkpoint(), successor["unit"])
        except BaseException as error:
            try:
                self.connection.set_progress_handler(None, 0)
                if self.connection.in_transaction:
                    self.connection.execute("ROLLBACK")
                    self.measure_transaction("target", "rolled_back")
                self.state = self._load()
                self.checkpoint_verified = True
            except Exception:
                # The original scientific/native/commit failure stays primary.
                # A fresh reopen must establish the outcome before a retry.
                self.diagnostics_complete = False
                self.checkpoint_verified = False
            if isinstance(error, sqlite3.OperationalError) and getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
                if self.stop.requested:
                    raise StopRequested() from error
                if expired:
                    raise RebuildUnitExceeded("SQLite unit exceeded selected execution target") from error
            raise
        finally:
            try:
                self.connection.set_progress_handler(None, 0)
            except Exception:
                self.diagnostics_complete = False
            self.measure_transaction("target", "end")
        try:
            if {key: value for key, value in successor.items() if key != "sequence"} != {
                key: value for key, value in previous.items() if key != "sequence"
            }:
                self.meaningful_unix_ns = time.time_ns()
            self._work = {"unit": successor["unit"], "completed_units": successor["completed_units"], "total_units": None,
                          "pending_units": None, "read_bytes": 0,
                          "written_bytes": successor["completed_bytes"]}
        except Exception:
            self.diagnostics_complete = False
        if observation is not None:
            try:
                observation()
            except Exception:
                self.diagnostics_complete = False
        self.emit("stopping" if self.stop.requested else "active",
                  force=successor["phase"] != previous["phase"])

    def result(self, status: str, failure: BaseException | None = None) -> dict[str, Any]:
        completion = self.state["completion"]
        measurements = self.measurement_snapshot()
        value = validate_result({
            "schema": RESULT_SCHEMA, **self._identity(), "status": status,
            "checkpoint": self.checkpoint(), "built": self.state["built"],
            "sealed": self.state["sealed"], "qualified": self.state["qualified"],
            "completion_sha256": hashlib.sha256(canonical_json_bytes(completion)).hexdigest()
                if completion is not None else None,
            "qualification_sha256": self.qualification_sha256,
            "diagnostics_complete": self.diagnostics_complete,
            "failure": safe_failure(failure) if failure is not None else None,
            "measurements": measurements,
        })
        self.emit(status, failure=failure, force=True)
        value["measurements"] = self.measurement_snapshot()
        value["diagnostics_complete"] = self.diagnostics_complete
        self._readback("result", value)
        return value
