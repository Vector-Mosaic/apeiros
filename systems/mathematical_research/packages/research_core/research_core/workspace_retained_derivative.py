"""Bounded, resumable staging derivatives of an actual retained construction.

Recovery owns source admission and the closed writer-history custody change.
This subordinate owns independent byte copies, their private durable cursors,
and operator readback. It never constructs/converts an index, captures a live
Store, changes an original, launches research, or removes partial/complete work.

SIGTERM/SIGINT stop between fsynced byte units. A crash repeats at most the one
unacknowledged unit (at most 64 MiB); rebind is one small SQLite transaction.
Admission is metadata-sized, not a whole-corpus integrity audit. Copy validates
every declared byte through source SHA and immediate destination readback;
subsequent semantic qualification remains a separate operation.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import time
from typing import Any, Mapping

from . import workspace_recovery as recovery
from .json_support import canonical_json_bytes, loads_strict_json_bytes
from .native_store import attach
from .retained_rebuild_contract import validate_id
from .retained_rebuild_input import (
    ResumableFileTarget, _child, _flush_file, _identity, _mkdirs, _plain, _read_chunk,
)
from .retained_rebuild_job import StopControl, StopRequested, atomic_snapshot
from .retained_rebuild_native import sha256_step
from .retained_rebuild_runtime import read_request
from .workspace_operation_lease import acquire_kernel_lease
from .workspace_paths import WorkspacePaths
from .workspace_schema import _WorkspaceConnection
from .workspace_store import WorkspaceStore

SCHEMA = "rhx.retained_staging_derivative.v1"
MAX_CHUNK_BYTES = 64 * 1024 * 1024


def _fail(message: str) -> None:
    raise recovery.RecoveryError("retained_staging_derivative_invalid", message)


def _sha(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _directory(path: Path) -> list[int]:
    entry = _plain(path, directory=True)
    return [entry.st_dev, entry.st_ino]


def _disjoint(*paths: Path) -> None:
    for index, left in enumerate(paths):
        for right in paths[index + 1:]:
            if left == right or left in right.parents or right in left.parents:
                _fail("original, derivative and private state roots must be disjoint")


def _new_directory(path: Path) -> None:
    if not path.is_absolute() or path != path.resolve(strict=False):
        _fail("derivative path must be absolute and physically canonical")
    _plain(path.parent, directory=True)
    if not path.exists():
        path.mkdir(mode=0o700)
        recovery._fsync_directory(path.parent)
    entry = _plain(path, directory=True)
    if os.name == "posix" and (entry.st_uid != os.geteuid() or entry.st_mode & 0o077):
        _fail("derivative work directories must be private to their executor")


def _empty(path: Path) -> bool:
    return next(path.iterdir(), None) is None


class DerivativeJob:
    def __init__(self, *, request_path: Path, job_root: Path, target_root: Path,
                 state_root: Path, completion_sha256: str, mission_id: str,
                 writer_owner: str, arm: str, attempt_id: str, byte_budget: int,
                 stop: StopControl) -> None:
        validate_id(attempt_id, "derivative attempt")
        if (type(byte_budget) is not int or not 0 < byte_budget <= MAX_CHUNK_BYTES
                or not isinstance(writer_owner, str) or not writer_owner.strip()
                or len(writer_owner) > 512):
            _fail("invalid derivative owner or bounded byte unit")
        self.attempt_id, self.byte_budget, self.stop = attempt_id, byte_budget, stop
        self.request_path, self.job_root, self.state_root = request_path, job_root, state_root
        target, _, _ = recovery._validated_staging_target_path(target_root, mission_id=mission_id)
        recovery._require_provider_free_staging_environment(target_root=target, mission_id=mission_id)
        recovery._reject_production_path(state_root, label="derivative private state")
        self.request, self.layout, self.manifest, self.source_root, source = recovery._admit_retained_staging_source(
            request_path=request_path, job_root=job_root, completion_sha256=completion_sha256,
            mission_id=mission_id, arm=arm)
        self.frozen_root = Path(self.request["source"]["backup_root"])
        # Frozen source is already separate from the retained job. For the
        # serial arm source_root equals frozen_root and is deliberately not
        # supplied twice to the pairwise test.
        _disjoint(self.layout.root, self.frozen_root, target, state_root)
        _new_directory(target)
        _new_directory(state_root)
        self.paths = WorkspacePaths.from_root(target)
        self.files = ResumableFileTarget(target)
        self.source = source
        self.binding = {
            "schema": SCHEMA, "source": source, "request_path": str(request_path),
            "request_identity": source["request_identity"],
            "frozen_root": str(self.frozen_root), "frozen_root_identity": _directory(self.frozen_root),
            "frozen_manifest_identity": source["manifest_identity"],
            "source_root_identity": _directory(self.source_root),
            "retained_root_identity": _directory(self.layout.workspace.root),
            "target_root": str(target), "target_root_identity": self.paths.root_identity,
            "target_directory_identity": _directory(target),
            "state_root": str(state_root), "state_directory_identity": _directory(state_root),
            "writer_owner": writer_owner, "copy_byte_budget": byte_budget,
        }
        self.binding_sha256 = _sha(self.binding)
        restorable = recovery._restorable_inventory(self.manifest.evidence_inventory, self.manifest.deletion_directives)
        self.records = tuple(restorable)
        self.fence = canonical_json_bytes(recovery._deletion_fence_payload(
            self.manifest.deletion_directives, self.manifest.tombstones))
        self.total_files = len(self.records) + 2
        self.total_bytes = source["database_identity"][2] + sum(item.length for item in self.records) + len(self.fence)
        self.connection: sqlite3.Connection | None = None
        self.cursor: dict[str, Any] = {}

    def _check_binding(self) -> None:
        for path, key in ((self.paths.root, "target_directory_identity"),
                          (self.state_root, "state_directory_identity"),
                          (self.source_root, "source_root_identity"),
                          (self.frozen_root, "frozen_root_identity"),
                          (self.layout.workspace.root, "retained_root_identity")):
            if _directory(path) != self.binding[key]:
                _fail("source or derivative directory incarnation changed")
        for path, expected in ((self.request_path, self.binding["request_identity"]),
                (self.frozen_root / "manifest.json", self.binding["frozen_manifest_identity"]),
                (self.layout.workspace.database, self.source["retained_database_identity"]),
                (self.source_root / "workspace.sqlite3", self.source["database_identity"])):
            if _identity(_plain(path, protected=True)) != expected:
                _fail("protected source file changed")
        self.paths.revalidate_physical(require_root=True)
        if self.connection is not None and self.cursor.get("phase") in {"rebind", "open", "complete"}:
            row = self.connection.execute("SELECT target_identity_json FROM copied_file WHERE ordinal=0").fetchone()
            expected = None if row is None else loads_strict_json_bytes(row[0].encode())[:2]
            if _identity(_plain(self.paths.database))[:2] != expected:
                _fail("completed derivative database incarnation changed")

    def open(self) -> None:
        database = self.state_root / "copy.sqlite3"
        existed = database.exists()
        if existed:
            _plain(database)
        elif not _empty(self.paths.root):
            _fail("unbound nonempty derivative target is not reusable")
        self.connection = sqlite3.connect(database.as_uri() + ("?mode=rw" if existed else "?mode=rwc"),
                                         uri=True, timeout=0, isolation_level=None, factory=_WorkspaceConnection)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA trusted_schema=OFF")
        self.connection.execute("PRAGMA synchronous=FULL")
        if str(self.connection.execute("PRAGMA journal_mode=WAL").fetchone()[0]).lower() != "wal":
            _fail("private copy ledger requires WAL")
        attach(self.connection)
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self.connection.execute("CREATE TABLE IF NOT EXISTS derivative_job(singleton INTEGER PRIMARY KEY CHECK(singleton=1),binding_json TEXT NOT NULL,cursor_json TEXT NOT NULL)")
            self.connection.execute("CREATE TABLE IF NOT EXISTS copied_file(ordinal INTEGER PRIMARY KEY,path TEXT NOT NULL UNIQUE,source_identity_json TEXT,target_identity_json TEXT NOT NULL,sha256 TEXT NOT NULL)")
            row = self.connection.execute("SELECT binding_json,cursor_json FROM derivative_job WHERE singleton=1").fetchone()
            if row is None:
                if not _empty(self.paths.root):
                    _fail("copy ledger has no binding for existing payload")
                self.cursor = {"phase": "copy", "file": 0, "offset": 0, "hash": None,
                    "file_identity": None, "target_identity": None, "copied_bytes": 0,
                    "verify_file": 0, "database_sha256": None, "writer_epoch": None,
                    "created_at": recovery._now(), "units": 0}
                self.connection.execute("INSERT INTO derivative_job VALUES(1,?,?)",
                    (canonical_json_bytes(self.binding).decode(), canonical_json_bytes(self.cursor).decode()))
            else:
                if loads_strict_json_bytes(row["binding_json"].encode()) != self.binding:
                    _fail("copy resume belongs to another source, target or owner")
                self.cursor = loads_strict_json_bytes(row["cursor_json"].encode())
                self._validate_cursor()
            self.connection.execute("COMMIT")
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise
        recovery._fsync_directory(self.state_root)
        self._check_binding()

    def _validate_cursor(self) -> None:
        state = self.cursor
        if (not isinstance(state, dict) or set(state) != {"phase", "file", "offset", "hash", "file_identity",
                "target_identity", "copied_bytes", "verify_file", "database_sha256", "writer_epoch", "created_at", "units"}
                or state["phase"] not in {"copy", "verify", "rebind", "open", "complete"}
                or any(type(state[key]) is not int or state[key] < 0 for key in ("file", "offset", "copied_bytes", "verify_file", "units"))
                or state["file"] > self.total_files or state["verify_file"] > self.total_files
                or state["copied_bytes"] > self.total_bytes):
            _fail("private derivative cursor is invalid")
        if state["hash"] is not None:
            try:
                hashed = bytes.fromhex(state["hash"])
                if len(hashed) != 192 or int.from_bytes(hashed[16:24], "big") != state["offset"]:
                    _fail("private hash and byte cursor differ")
            except (ValueError, TypeError):
                _fail("private hash checkpoint is invalid")
        elif state["offset"]:
            _fail("byte cursor has no resumable hash")

    def _entry(self, index: int) -> tuple[str, Path | None, int, str | None]:
        if index == 0:
            return "workspace.sqlite3", self.source_root / "workspace.sqlite3", self.source["database_identity"][2], self.source["database_sha256"]
        if index == self.total_files - 1:
            return "deletion_fence.json", None, len(self.fence), hashlib.sha256(self.fence).hexdigest()
        record = self.records[index - 1]
        return record.logical_path, _child(self.frozen_root, record.logical_path, protected=True), record.length, record.sha256

    def _save(self, completed_file: tuple[Any, ...] | None = None) -> None:
        assert self.connection is not None
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if completed_file is not None:
                self.connection.execute("INSERT INTO copied_file VALUES(?,?,?,?,?)", completed_file)
            self.connection.execute("UPDATE derivative_job SET cursor_json=? WHERE singleton=1",
                                    (canonical_json_bytes(self.cursor).decode(),))
            self.connection.execute("COMMIT")
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise

    def _copy_step(self) -> tuple[Any, ...] | None:
        state = self.cursor
        if state["file"] == self.total_files:
            state["phase"] = "verify"
            return None
        relative, source, length, expected = self._entry(state["file"])
        if state["target_identity"] is None:
            physical = None if source is None else _identity(_plain(source, protected=True))
            if physical is not None and physical[2] != length:
                _fail("source length differs from declared inventory")
            state["file_identity"] = physical
            self.files._open_part(relative, state)
            # No payload is written until this exact partial inode is durable.
            return None
        physical = state["file_identity"]
        offset = state["offset"]
        if offset > length:
            _fail("copy cursor exceeds its exact file")
        amount = min(self.byte_budget, length - offset)
        chunk = self.fence[offset:offset + amount] if source is None else _read_chunk(source, offset, amount, physical, protected=True)
        final = offset + amount == length
        assert self.connection is not None
        raw, digest = sha256_step(self.connection,
            None if state["hash"] is None else bytes.fromhex(state["hash"]), chunk, final)
        if final and (digest is None or expected is not None and digest.hex() != expected):
            _fail("source bytes differ from the admitted SHA256")
        self.files._write_chunk(relative, state, chunk, offset, final=final)
        written = self.paths.root / relative if final else self.files._part(relative)
        entry = _plain(written)
        if ([entry.st_dev, entry.st_ino] != state["target_identity"]
                or source is not None and [entry.st_dev, entry.st_ino] == physical[:2]
                or _read_chunk(written, offset, amount, _identity(entry), protected=final) != chunk):
            _fail("independent copied bytes failed immediate readback")
        state["offset"], state["hash"] = offset + amount, raw.hex()
        state["copied_bytes"] += amount
        if not final:
            return None
        digest_hex = digest.hex()
        record = (state["file"], relative, None if physical is None else canonical_json_bytes(physical).decode(),
                  canonical_json_bytes(_identity(entry)).decode(), digest_hex)
        if state["file"] == 0:
            state["database_sha256"] = digest_hex
        state.update(file=state["file"] + 1, offset=0, hash=None, file_identity=None, target_identity=None)
        return record

    def _verify_step(self) -> None:
        state = self.cursor
        if state["verify_file"] == self.total_files:
            if state["copied_bytes"] != self.total_bytes or state["file"] != self.total_files:
                _fail("copy accounting is incomplete")
            state["phase"] = "rebind"
            return
        index = state["verify_file"]
        relative, source, _, _ = self._entry(index)
        assert self.connection is not None
        record = self.connection.execute("SELECT * FROM copied_file WHERE ordinal=?", (index,)).fetchone()
        if (record is None or record["path"] != relative
                or _identity(_plain(self.paths.root / relative, protected=True)) != loads_strict_json_bytes(record["target_identity_json"].encode())
                or source is not None and _identity(_plain(source, protected=True)) != loads_strict_json_bytes(record["source_identity_json"].encode())):
            _fail("completed file identity or protection changed before readiness")
        state["verify_file"] += 1

    def _rebind(self) -> None:
        assert self.connection is not None
        original = self.connection.execute("SELECT target_identity_json FROM copied_file WHERE ordinal=0").fetchone()
        identity = loads_strict_json_bytes(original[0].encode())
        entry = _plain(self.paths.database)
        if [entry.st_dev, entry.st_ino] != identity[:2]:
            _fail("copied database incarnation changed before rebind")
        # This chmod applies exclusively to the independently copied database.
        # The source remains sealed; a crash here resumes the same rebind phase.
        os.chmod(self.paths.database, stat.S_IMODE(entry.st_mode) | stat.S_IWUSR)
        _flush_file(self.paths.database)
        self.cursor["writer_epoch"] = recovery._commit_retained_staging_root_rebind(
            paths=self.paths, source=self.source, binding_sha256=self.binding_sha256,
            database_sha256=self.cursor["database_sha256"], writer_owner=self.binding["writer_owner"],
            created_at=self.cursor["created_at"])
        self.cursor["phase"] = "open"

    def _open_derivative(self) -> None:
        for directory in (self.paths.cas_sha256, self.paths.staging, self.paths.backups, self.paths.recovery):
            _mkdirs(self.paths.root, directory)
        recovery._normalize_staging_database_profile(self.paths)
        store = WorkspaceStore.open(self.paths, expected_project_id=self.source["metadata"]["project_id"])
        metadata = store.read_metadata()
        if (metadata["root_identity"] != self.paths.root_identity
                or metadata["current_project_commit"] != self.source["metadata"]["current_project_commit"]
                or metadata["current_root_digest"] != self.source["metadata"]["current_root_digest"]
                or metadata["transition_head_digest"] != self.source["metadata"]["transition_head_digest"]
                or metadata["canonical_authority_digest"] != self.source["metadata"]["canonical_authority_digest"]
                or metadata["current_writer_epoch"] is not None
                or metadata["lifecycle"] != recovery.RecoveryLifecycle.QUIESCED.value):
            _fail("ordinary derivative open differs from its inactive original scientific boundary")
        self.cursor["phase"] = "complete"

    def _verify_ready(self) -> None:
        """An old copy receipt must not re-admit a consumed/changed derivative."""
        self._check_binding()
        store = WorkspaceStore.open(self.paths, expected_project_id=self.source["metadata"]["project_id"])
        expected = dict(self.source["metadata"], root_identity=self.paths.root_identity,
                        current_writer_epoch=None, lifecycle=recovery.RecoveryLifecycle.QUIESCED.value,
                        updated_at=self.cursor["created_at"])
        if dict(store.read_metadata()) != expected:
            _fail("prepared derivative has changed or been consumed by a later operation")
        with store.snapshot_connection() as connection:
            tail = recovery._validated_writer_epoch_tail(connection, project_id=expected["project_id"])
            if (tail is None or tail["epoch"] != self.cursor["writer_epoch"]
                    or tail["creation_basis"] != f"staging-retained-derivative:{self.binding_sha256}"):
                _fail("prepared derivative writer boundary changed")

    def report(self, status: str, *, failure: str | None = None) -> dict[str, Any]:
        state, source = self.cursor, self.source
        database = self.paths.database
        identity = None if not database.exists() else _identity(_plain(database))[:2]
        return {"schema": SCHEMA, "status": status, "prepared": status == "complete" and state.get("phase") == "complete",
            "observed_at": recovery._now(),
            "attempt_id": self.attempt_id, "binding_sha256": self.binding_sha256,
            "arm": source["arm"], "project_id": source["metadata"]["project_id"], "mission_id": source["mission_id"],
            "source": {"request_sha256": source["request_sha256"], "completion_sha256": source["completion_sha256"],
                       "database_sha256": state.get("database_sha256"), "manifest_sha256": source["manifest_sha256"]},
            "target": {"workspace_root": str(self.paths.root), "root_identity": self.paths.root_identity,
                       "database_identity": identity, "starting_commit_seq": source["metadata"]["current_project_commit"],
                       "root_sha256": source["metadata"]["current_root_digest"],
                       "journal_sha256": source["metadata"]["transition_head_digest"]},
            "rebind_writer_epoch": state.get("writer_epoch"), "phase": state.get("phase", "admission"),
            "copied_bytes": state.get("copied_bytes", 0), "total_bytes": self.total_bytes,
            "files_completed": state.get("file", 0), "total_files": self.total_files,
            "files_identity_verified": state.get("verify_file", 0), "units": state.get("units", 0),
            "maximum_repeated_bytes": self.byte_budget, "failure": failure,
            "scientific_qualification": False, "mission_started": False, "canonical_effect": "none"}

    def readback(self, status: str, *, terminal: bool = False, failure: str | None = None) -> dict[str, Any]:
        value = self.report(status, failure=failure)
        atomic_snapshot(self.state_root / "progress.json", value)
        atomic_snapshot(self.state_root / f"{self.attempt_id}.progress.json", value)
        if terminal:
            atomic_snapshot(self.state_root / "result.json", value)
            atomic_snapshot(self.state_root / f"{self.attempt_id}.result.json", value)
        return value

    def run(self, *, max_units: int | None) -> dict[str, Any]:
        if max_units is not None and (type(max_units) is not int or max_units < 0):
            _fail("invalid bounded invocation unit count")
        self.open()
        self.readback("active")
        last_readback = time.monotonic()
        units = 0
        try:
            while self.cursor["phase"] != "complete":
                self.stop.check()
                if max_units is not None and units >= max_units:
                    return self.readback("stopped", terminal=True)
                self._check_binding()
                phase = self.cursor["phase"]
                if phase == "copy":
                    remaining = self.total_bytes - self.cursor["copied_bytes"]
                    if shutil.disk_usage(self.paths.root).free <= remaining + self.request["resources"]["disk_reserve_bytes"]:
                        _fail("insufficient space for remaining independent copy and selected reserve")
                    record = self._copy_step()
                else:
                    record = None
                    if phase == "verify":
                        self._verify_step()
                    elif phase == "rebind":
                        self._rebind()
                    elif phase == "open":
                        self._open_derivative()
                self.cursor["units"] += 1
                self._check_binding()
                self._save(record)
                units += 1
                if time.monotonic() - last_readback >= 1 or self.cursor["phase"] != phase:
                    self.readback("active")
                    last_readback = time.monotonic()
            self._verify_ready()
            return self.readback("complete", terminal=True)
        except StopRequested:
            return self.readback("stopped", terminal=True)
        except BaseException as error:
            # No scientific content, private hash state or exception payload in
            # public output. Exact traceback belongs in the protected job log.
            # Report durable accounting, not an unacknowledged in-memory step.
            if self.connection is not None and not self.connection.in_transaction:
                row = self.connection.execute("SELECT cursor_json FROM derivative_job WHERE singleton=1").fetchone()
                if row is not None:
                    self.cursor = loads_strict_json_bytes(row[0].encode())
            self.readback("failed", terminal=True, failure=type(error).__name__)
            raise


def prepare(*, request_path: Path | str, job_root: Path | str, target_root: Path | str,
            state_root: Path | str, completion_sha256: str, mission_id: str,
            writer_owner: str, attempt_id: str, arm: str = "native_store",
            stop: StopControl | None = None, byte_budget: int = 8 * 1024 * 1024,
            max_units: int | None = None) -> dict[str, Any]:
    """Prepare/resume one exact derivative; never start an Executive Epoch.

    Callers must supply an immutable original and a staging-isolated principal;
    the production runbook mounts original custody read-only as well. Existing
    nonempty output without this operation's durable binding is never adopted.
    ``max_units`` is a bounded API/rehearsal yield, not an alternative receipt.
    """
    request_path, job_root, target_root, state_root = map(Path, (request_path, job_root, target_root, state_root))
    target, _, _ = recovery._validated_staging_target_path(target_root, mission_id=mission_id)
    # Reject unsafe paths before even creating a private state directory or a
    # lease file. In particular a caller cannot put that state inside either
    # protected original and rely on later source admission to reject it.
    recovery._reject_production_path(state_root, label="derivative private state")
    recovery._require_provider_free_staging_environment(target_root=target, mission_id=mission_id)
    _plain(request_path, protected=True)
    request = read_request(request_path)
    _disjoint(job_root.resolve(strict=True), Path(request["source"]["backup_root"]).resolve(strict=True),
              target, state_root.resolve(strict=False))
    _new_directory(state_root)
    stop = stop or StopControl()
    scope = {"target_root": str(target), "state_root": str(state_root)}
    with ExitStack() as stack:
        stack.enter_context(acquire_kernel_lease(recovery._staging_import_lock_path(target),
            format_name="rh-retained-staging-derivative-v1", scope=scope))
        stack.enter_context(acquire_kernel_lease(state_root / "attempt.lock",
            format_name="rh-retained-staging-derivative-v1", scope=scope))
        stack.enter_context(stop.installed())
        job = DerivativeJob(request_path=request_path, job_root=job_root, target_root=target,
            state_root=state_root, completion_sha256=completion_sha256, mission_id=mission_id,
            writer_owner=writer_owner, arm=arm, attempt_id=attempt_id, byte_budget=byte_budget, stop=stop)
        try:
            return job.run(max_units=max_units)
        finally:
            if job.connection is not None:
                job.connection.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("request-path", "job-root", "target-root", "state-root", "completion-sha256", "mission-id", "writer-owner", "attempt-id"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--arm", choices=("serial", "native_store"), default="native_store")
    parser.add_argument("--byte-budget", type=int, default=8 * 1024 * 1024)
    value = prepare(**vars(parser.parse_args(argv)))
    print(canonical_json_bytes(value).decode())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
