"""Private checkpoint-source acquisition/finalization; not a recovery authority.

The Store owns the source-operation lease and the committed cut. This
module owns one unpublished image and its temporary write witness.  A pending
intent is explicitly NOT a usable snapshot: its SQLite read transaction dies
with the owning process, and an abandoned image is discarded, never resumed
against a later live cut. An operational owner may separately retain the exact
protected image proof after complete byte readback, immediately before rename;
that proof can finish the same publication without reopening the dead snapshot.
"""

from __future__ import annotations

import errno
import hashlib
import os
import shutil
import sqlite3
import stat
import struct
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from time import monotonic
from typing import Any, Callable, Iterator, Mapping

from . import native_store
from .json_support import canonical_json_bytes, loads_strict_json_object
from .operation_timing import operation_timing_stage
from .workspace_schema import open_snapshot_connection, verify_schema_contract

BLOCK_BYTES = 4096
RECORD_BYTES = 40
COPY_STEP_BYTES = 4 * 1024 * 1024
READBACK_BYTES = 1024 * 1024
_INTENT_NAME = ".checkpoint-source-pending.json"
_INTENT_STAGE_NAME = ".checkpoint-source-pending.stage"
_WITNESS_NAME = ".checkpoint-source-digests.bin"
_INTENT_SCHEMA = "mathematical_research.checkpoint_source_pending.v1"
_RECOVERY_INTENT_SCHEMA = "mathematical_research.recovery_source_pending.v1"


def _store_module():
    # The Store imports this private implementation only for the opted-in Host
    # path; importing the module itself does not open a Store or native runtime.
    from . import workspace_store
    return workspace_store


def _identity(value: os.stat_result) -> tuple[int, int]:
    return value.st_dev, value.st_ino


def _pin(value: os.stat_result) -> tuple[int, ...]:
    return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns,
            value.st_ctime_ns, value.st_mode, value.st_nlink)


def _plain_fd(path: Path, fd: int, identity: tuple[int, int]) -> os.stat_result:
    ws = _store_module()
    entry = os.fstat(fd)
    named = os.lstat(path)
    if (not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1
            or _identity(entry) != identity or _pin(named) != _pin(entry)):
        raise ws.CheckpointSourceError("checkpoint_source_path_unsafe",
                                       "checkpoint source descriptor/name identity changed")
    return entry


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError(errno.EIO, "checkpoint source write made no progress")
        view = view[written:]


def _pread_exact(fd: int, length: int, offset: int) -> bytes:
    parts = []
    remaining = length
    while remaining:
        part = os.pread(fd, remaining, offset)
        if not part:
            raise OSError(errno.EIO, "checkpoint source read was shorter than its bound")
        parts.append(part)
        remaining -= len(part)
        offset += len(part)
    return b"".join(parts)


def witness_bytes(database_bytes: int) -> int:
    return ((database_bytes + BLOCK_BYTES - 1) // BLOCK_BYTES) * RECORD_BYTES


def require_copy_capacity(directory: Path, database_bytes: int,
                          stage_fd: int, witness_fd: int) -> None:
    """Reserve remaining physical allocation, not only completed SQLite pages.

    SQLite can hold copied dirty pages in its bounded destination cache.  A
    logical page-progress counter would therefore understate remaining disk
    demand.  st_blocks deliberately also treats holes as still-unallocated;
    it does not credit deletion of a retained source or unrelated files.
    """
    ws = _store_module()
    stage = os.fstat(stage_fd)
    witness = os.fstat(witness_fd)
    remaining = max(0, database_bytes - stage.st_blocks * 512)
    remaining += max(0, witness_bytes(database_bytes) - witness.st_blocks * 512)
    available = shutil.disk_usage(directory).free
    if available < remaining + ws._CHECKPOINT_SOURCE_CAPACITY_RESERVE_BYTES:
        raise OSError(errno.ENOSPC, "checkpoint source remaining allocation would consume its recovery reserve")


def verify_write_witness(stage_fd: int, witness_fd: int, *, database_bytes: int,
                         cancelled: Callable[[], bool],
                         progress: Callable[[str, int, int], None]) -> str:
    """One independent sequential read proves every actual VFS write block.

    Expected block hashes come from xWrite input (including authenticated
    partial rewrites), never from a first hash of this output file.  The whole
    SHA includes only logical bytes, not the zero padding of its last block.
    """
    ws = _store_module()
    if (os.fstat(stage_fd).st_size != database_bytes
            or os.fstat(witness_fd).st_size != witness_bytes(database_bytes)):
        raise ws.CheckpointSourceError("checkpoint_source_copy_mismatch",
                                       "checkpoint source or write witness length differs")
    digest = hashlib.sha256()
    offset = 0
    progress("readback", 0, database_bytes)
    reported = monotonic()
    while offset < database_bytes:
        if cancelled():
            raise CheckpointSourceCancelled()
        amount = min(READBACK_BYTES, database_bytes - offset)
        data = _pread_exact(stage_fd, amount, offset)
        first = offset // BLOCK_BYTES
        count = (amount + BLOCK_BYTES - 1) // BLOCK_BYTES
        witnesses = _pread_exact(witness_fd, count * RECORD_BYTES, first * RECORD_BYTES)
        for index in range(count):
            block = data[index * BLOCK_BYTES:(index + 1) * BLOCK_BYTES]
            record = witnesses[index * RECORD_BYTES:(index + 1) * RECORD_BYTES]
            expected_index = struct.unpack_from("<Q", record)[0]
            if (expected_index != first + index + 1
                    or hashlib.sha256(block.ljust(BLOCK_BYTES, b"\0")).digest() != record[8:]):
                raise ws.CheckpointSourceError("checkpoint_source_copy_mismatch",
                                               "checkpoint source differs from its native write witness")
        digest.update(data)
        offset += amount
        now = monotonic()
        if offset == database_bytes or now - reported >= 1:
            progress("readback", offset, database_bytes)
            reported = now
    return digest.hexdigest()


class CheckpointSourceCancelled(Exception):
    """Only the private Host-owned source job was cancelled; not its checkpoint."""


@contextmanager
def successor_writer_scope(store, *, lease, mission_id: str, checkpoint_id: str | None,
                           checkpoint_sha256: str | None, expected_project_commit: int,
                           expected_root_digest: str,
                           expected_canonical_authority_digest: str,
                           source_kind: str = "checkpoint") -> Iterator[Any]:
    """Authenticate current writer plus the original committed historical cut.

    This is intentionally distinct from the pre-response exact-current-cut
    proof. Ordinary successor commits are allowed; writer fencing, altered
    historical commit or current-root corruption are not. Operational recovery
    binds the historical authority at its exact cut, even if a later legitimate
    canonical transition occurred. Legacy checkpoint handoffs retain their
    original same-current-authority restriction.
    One genuine read transaction supplies a stable view, without competing for
    SQLite's writer admission or changing the zero-busy-timeout policy.
    """
    ws = _store_module()
    if source_kind not in {"checkpoint", "recovery"}:
        raise ValueError("unsupported source kind")
    store.paths.revalidate_physical(require_root=True, require_database=True)
    store._require_no_incomplete_takeover()
    with store._connection(read_only=True) as connection:
        connection.execute("BEGIN")
        try:
            store._assert_writer(connection, lease)
            metadata = store._metadata(connection)
            if (str(metadata["root_identity"]) != store.paths.root_identity
                    or (source_kind == "checkpoint"
                        and str(metadata["canonical_authority_digest"]) != expected_canonical_authority_digest)
                    or int(metadata["current_project_commit"]) < expected_project_commit):
                raise ws.CheckpointSourceError("checkpoint_source_handoff_incomplete",
                                               "checkpoint source current authority or cut regressed")
            ws._validated_commit_envelope(connection, project_id=store.project_id,
                                          commit_no=expected_project_commit)
            old = connection.execute("SELECT * FROM project_commit WHERE commit_no = ?",
                                     (expected_project_commit,)).fetchone()
            if (old is None or str(old["root_digest"]) != expected_root_digest
                    or str(old["canonical_authority_digest"]) != expected_canonical_authority_digest):
                raise ws.CheckpointSourceError("checkpoint_source_handoff_incomplete",
                                               "checkpoint source historical cut no longer authenticates")
            # The checkpoint identity/digest was authenticated by the pinned
            # acquisition view.  Its project commit envelope is immutable and
            # authenticated above; a later checkpoint may now be the latest.
            yield connection
            store.paths.revalidate_physical(require_root=True, require_database=True)
            store._require_no_incomplete_takeover()
        finally:
            if connection.in_transaction:
                connection.execute("ROLLBACK")


def _anchor_metadata(store, connection, *, mission_id: str, database_bytes: int,
                     source_kind: str = "checkpoint"):
    ws = _store_module()
    schema = verify_schema_contract(connection,
        schema_version=int(connection.execute("PRAGMA user_version").fetchone()[0]))
    metadata = store._metadata(connection)
    store._verify_current_generation_if_required(connection, metadata, schema=schema)
    tail = ws._validated_writer_epoch_tail(connection, project_id=store.project_id)
    checkpoint = ws._latest_mission_checkpoint_from_connection(
        connection, mission_id, _journal_origin_project_id=store.project_id)
    if (str(metadata["project_id"]) != store.project_id
            or str(metadata["root_identity"]) != store.paths.root_identity
            or not ws.is_direct_mission_generation(int(metadata["schema_version"]),
                int(metadata["root_digest_version"]), str(metadata["operating_mode"]))
            or str(metadata["lifecycle"]) != "quiesced"
            or metadata["current_writer_epoch"] is not None
            or tail is None or str(tail["lifecycle"]) != "quiesced"
            or (source_kind == "checkpoint" and checkpoint is None)
            or (source_kind == "recovery" and schema.schema_version != 13)
            or source_kind not in {"checkpoint", "recovery"}):
        raise ws.CheckpointSourceError("checkpoint_source_invalid",
                                       "snapshot anchor is not a quiesced direct-Mission checkpoint cut")
    return ws.WorkspaceCheckpointSourceMetadata(
        path=store.paths.database.absolute(), state="latest_unclaimed", claim_id=None,
        mission_id=mission_id,
        checkpoint_id=checkpoint["checkpoint_id"] if checkpoint is not None else None,
        checkpoint_sha256=checkpoint["payload_digest"] if checkpoint is not None else None,
        checkpoint_project_commit=checkpoint["project_commit_no"] if checkpoint is not None else None,
        project_id=store.project_id, source_kind=source_kind,
        source_root_identity=str(metadata["root_identity"]),
        canonical_authority_digest=str(metadata["canonical_authority_digest"]),
        prior_writer_epoch=int(tail["epoch"]), prior_writer_owner=str(tail["owner"]),
        project_commit=int(metadata["current_project_commit"]),
        root_digest=str(metadata["current_root_digest"]),
        transition_head_digest=(str(metadata["transition_head_digest"])
                                if metadata["transition_head_digest"] is not None else None),
        schema_version=schema.schema_version, operating_mode=str(metadata["operating_mode"]),
        root_digest_version=int(metadata["root_digest_version"]), migration_digest=schema.migration_digest,
        schema_object_digest=schema.schema_object_digest, byte_length=database_bytes)


class AnchoredSource:
    """One child-local pinned read and two exclusive, unpublished files."""

    def __init__(self, store, *, mission_id, checkpoint_id, checkpoint_sha256,
                 expected_project_commit, expected_root_digest,
                 expected_canonical_authority_digest, cancelled=None, progress=None,
                 fault_hook=None, source_kind="checkpoint", publication_ready=None):
        ws = _store_module()
        self.store = store
        self.request = dict(mission_id=mission_id, checkpoint_id=checkpoint_id,
            checkpoint_sha256=checkpoint_sha256, expected_project_commit=expected_project_commit,
            expected_root_digest=expected_root_digest,
            expected_canonical_authority_digest=expected_canonical_authority_digest,
            source_kind=source_kind)
        self.cancelled = cancelled or (lambda: False)
        self.progress = progress or (lambda _phase, _completed, _total: None)
        self.fault_hook = fault_hook
        self.publication_ready = publication_ready
        self.stage = store.paths.recovery / ws._CHECKPOINT_SOURCE_STAGE
        self.witness = store.paths.recovery / _WITNESS_NAME
        self.intent = store.paths.recovery / _INTENT_NAME
        self.intent_stage = store.paths.recovery / _INTENT_STAGE_NAME
        # Owner path validation can fail. It belongs in acquire(), whose caller
        # always restores writer custody, not before that protected boundary.
        self.latest = None
        self.fds: dict[Path, int] = {}
        self.identities: dict[Path, tuple[int, int]] = {}
        self.connection = None
        self.bridge = None
        self.native_started = False
        self.metadata = None
        self.database_bytes = 0
        self.published = False
        self.publication = None
        self.successor = None
        self.old_latest = None

    def _fault(self, phase, value=None):
        if self.fault_hook is not None:
            self.fault_hook(phase, self.stage, value)

    def _remove_owned(self, path: Path) -> None:
        identity = self.identities.get(path)
        if identity is None:
            return
        try:
            self.store._checkpoint_source_file_identity(path, expected=identity)
        except FileNotFoundError:
            return
        path.unlink()

    def _discard_abandoned(self) -> None:
        ws = _store_module()
        if self.intent.exists() or self.intent.is_symlink():
            fd = os.open(self.intent, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                identity = _identity(os.fstat(fd))
                before = _plain_fd(self.intent, fd, identity)
                if before.st_size > 16384:
                    raise ws.CheckpointSourceError("checkpoint_source_pending_invalid", "pending source intent is oversized")
                value = loads_strict_json_object(_pread_exact(fd, before.st_size, 0))
                if _pin(_plain_fd(self.intent, fd, identity)) != _pin(before):
                    raise ws.CheckpointSourceError("checkpoint_source_pending_invalid", "pending source intent changed")
                expected_keys = {"schema_version", "state", "project_id", "source_root_identity", "checkpoint_id",
                                 "checkpoint_sha256", "project_commit", "root_digest", "canonical_authority_digest",
                                 "prior_writer_epoch", "stage_identity", "witness_identity", "database_bytes"}
                recovery_intent = value.get("schema_version") == _RECOVERY_INTENT_SCHEMA
                if recovery_intent:
                    expected_keys = expected_keys - {"checkpoint_id", "checkpoint_sha256"} | {"historical_checkpoint"}
                if (set(value) != expected_keys
                        or value["schema_version"] not in {_INTENT_SCHEMA, _RECOVERY_INTENT_SCHEMA}
                        or value["state"] != "pending_unpublished"
                        or value["project_id"] != self.store.project_id
                        or value["source_root_identity"] != self.store.paths.root_identity):
                    raise ws.CheckpointSourceError("checkpoint_source_pending_invalid", "pending source intent belongs to a different owner")
                for path, field in ((self.stage, "stage_identity"), (self.witness, "witness_identity")):
                    recorded = value[field]
                    if (not isinstance(recorded, list) or len(recorded) != 2
                            or any(type(part) is not int or part < 0 for part in recorded)):
                        raise ws.CheckpointSourceError("checkpoint_source_pending_invalid", "pending source identity is invalid")
                    if path.exists() or path.is_symlink():
                        self.store._checkpoint_source_file_identity(path, expected=tuple(recorded))
                        path.unlink()
                self.store._checkpoint_source_file_identity(self.intent, expected=identity)
                self.intent.unlink()
            finally:
                os.close(fd)
        # Creation can stop before the intent is durable. These three fixed,
        # unpublished scratch names are never source/claim authority. Match the
        # existing stage cleanup policy; never remove latest or claimed here.
        for path in (self.stage, self.witness, self.intent_stage):
            if path.exists() or path.is_symlink():
                self.store._require_plain_checkpoint_source_file(path)
                path.unlink()
        self.store._fsync_checkpoint_source_directory(self.store.paths.recovery)

    def acquire(self) -> None:
        ws = _store_module()
        self.latest = self.store._checkpoint_source_path(claimed=False)
        self._discard_abandoned()
        self.old_latest = (self.store._checkpoint_source_pin(self.latest)
                           if self.latest.exists() or self.latest.is_symlink() else None)
        flags = os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC
        for path in (self.stage, self.witness):
            fd = os.open(path, flags, 0o600)
            self.fds[path] = fd
            self.identities[path] = _identity(os.fstat(fd))
            _plain_fd(path, fd, self.identities[path])
        self.connection = open_snapshot_connection(self.store.paths.database)
        self.bridge = native_store.bridge_for(self.connection)
        self.connection.execute("BEGIN")
        # This SELECT pins the old WAL snapshot before any successor write.
        metadata = self.store._metadata(self.connection)
        ws._expected_state(metadata,
            expected_project_commit=self.request["expected_project_commit"],
            expected_root_digest=self.request["expected_root_digest"],
            expected_canonical_authority_digest=self.request["expected_canonical_authority_digest"])
        self.page_size = int(self.connection.execute("PRAGMA page_size").fetchone()[0])
        self.database_bytes = self.page_size * int(self.connection.execute("PRAGMA page_count").fetchone()[0])
        self.metadata = _anchor_metadata(self.store, self.connection,
            mission_id=self.request["mission_id"], database_bytes=self.database_bytes,
            source_kind=self.request["source_kind"])
        if (self.request["source_kind"] == "checkpoint"
                and (self.metadata.checkpoint_id != self.request["checkpoint_id"]
                     or self.metadata.checkpoint_sha256 != self.request["checkpoint_sha256"])):
            raise ws.CheckpointSourceError("checkpoint_source_checkpoint_mismatch", "pinned source checkpoint differs")
        require_copy_capacity(self.store.paths.recovery, self.database_bytes,
                              self.fds[self.stage], self.fds[self.witness])
        intent = dict(schema_version=_INTENT_SCHEMA, state="pending_unpublished",
            project_id=self.store.project_id, source_root_identity=self.store.paths.root_identity,
            checkpoint_id=self.metadata.checkpoint_id, checkpoint_sha256=self.metadata.checkpoint_sha256,
            project_commit=self.metadata.project_commit, root_digest=self.metadata.root_digest,
            canonical_authority_digest=self.metadata.canonical_authority_digest,
            prior_writer_epoch=self.metadata.prior_writer_epoch,
            stage_identity=list(self.identities[self.stage]), witness_identity=list(self.identities[self.witness]),
            database_bytes=self.database_bytes)
        if self.request["source_kind"] == "recovery":
            intent["schema_version"] = _RECOVERY_INTENT_SCHEMA
            intent.pop("checkpoint_id")
            intent.pop("checkpoint_sha256")
            intent["historical_checkpoint"] = (
                {"checkpoint_id": self.metadata.checkpoint_id,
                 "checkpoint_sha256": self.metadata.checkpoint_sha256,
                 "checkpoint_project_commit": self.metadata.checkpoint_project_commit}
                if self.metadata.checkpoint_id is not None else None)
        # Publish only a complete durable intent. An interrupted JSON write
        # leaves this fixed non-authoritative scratch name, never a malformed
        # final intent that could block all later source acquisitions.
        fd = os.open(self.intent_stage, flags, 0o600)
        self.fds[self.intent_stage] = fd
        self.identities[self.intent_stage] = _identity(os.fstat(fd))
        _write_all(fd, canonical_json_bytes(intent))
        os.fsync(fd)
        _plain_fd(self.intent_stage, fd, self.identities[self.intent_stage])
        self._fault("before_checkpoint_source_intent_publication", self.metadata)
        _plain_fd(self.intent_stage, fd, self.identities[self.intent_stage])
        if self.intent.exists() or self.intent.is_symlink():
            raise ws.CheckpointSourceError("checkpoint_source_pending_invalid", "pending source intent appeared during acquisition")
        os.replace(self.intent_stage, self.intent)
        self.fds[self.intent] = self.fds.pop(self.intent_stage)
        self.identities[self.intent] = self.identities.pop(self.intent_stage)
        _plain_fd(self.intent, fd, self.identities[self.intent])
        self.store._fsync_checkpoint_source_directory(self.store.paths.recovery)
        self._fault("after_checkpoint_source_anchor", self.metadata)

    def close_anchor(self) -> None:
        if self.native_started:
            self.bridge.checkpoint_backup_abort()
            self.native_started = False
        if self.connection is not None:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            self.connection.close()
            self.connection = None
            self.bridge = None

    def copy_and_publish(self):
        ws = _store_module()
        assert self.connection is not None and self.metadata is not None
        fd, witness_fd = self.fds[self.stage], self.fds[self.witness]
        # Abort is idempotent and must cover partially constructed native
        # state if begin itself raises before acknowledging its setup.
        self.native_started = True
        self.bridge.checkpoint_backup_begin(fd, witness_fd,
            *self.identities[self.stage], *self.identities[self.witness])
        self.progress("copy", 0, self.database_bytes)
        reported = monotonic()
        with operation_timing_stage("checkpoint_source_copy"):
            while True:
                if self.cancelled():
                    raise CheckpointSourceCancelled()
                require_copy_capacity(self.store.paths.recovery, self.database_bytes, fd, witness_fd)
                state = self.bridge.checkpoint_backup_step(max(1, COPY_STEP_BYTES // self.page_size))
                if (state["pagecount"] * self.page_size != self.database_bytes
                        or not 0 <= state["remaining"] <= state["pagecount"]):
                    raise ws.CheckpointSourceError("checkpoint_source_snapshot_changed", "native snapshot extent changed")
                completed = (state["pagecount"] - state["remaining"]) * self.page_size
                now = monotonic()
                if state["done"] or now - reported >= 1:
                    self.progress("copy", completed, self.database_bytes)
                    reported = now
                if state["done"]:
                    break
            result = self.bridge.checkpoint_backup_finish()
            self.native_started = False
            if (result["completed"] is not True or result["bytes"] != self.database_bytes
                    or result["block_size"] != BLOCK_BYTES or result["witness_record_bytes"] != RECORD_BYTES
                    or result["witness_size"] != witness_bytes(self.database_bytes)):
                raise ws.CheckpointSourceError("checkpoint_source_copy_mismatch", "native completion witness differs")
        # Do not retain old WAL pages during the independent disk readback.
        self.close_anchor()
        self._fault("after_checkpoint_source_copy", result)
        os.fsync(fd)
        os.fsync(witness_fd)
        before = _pin(_plain_fd(self.stage, fd, self.identities[self.stage]))
        witness_before = _pin(_plain_fd(self.witness, witness_fd, self.identities[self.witness]))
        with operation_timing_stage("checkpoint_source_readback"):
            digest = verify_write_witness(fd, witness_fd, database_bytes=self.database_bytes,
                cancelled=self.cancelled, progress=self.progress)
        if (before != _pin(_plain_fd(self.stage, fd, self.identities[self.stage]))
                or witness_before != _pin(_plain_fd(self.witness, witness_fd, self.identities[self.witness]))):
            raise ws.CheckpointSourceError("checkpoint_source_changed", "verified source or witness changed")
        actual = self.store._checkpoint_source_metadata_from_file(self.stage,
            state="latest_unclaimed", mission_id=self.request["mission_id"], claim_id=None)
        expected = replace(self.metadata, path=self.stage.absolute())
        if actual != expected or before != self.store._checkpoint_source_pin(self.stage):
            raise ws.CheckpointSourceError("checkpoint_source_copy_mismatch", "copied snapshot metadata differs from its anchor")
        if self.cancelled():
            raise CheckpointSourceCancelled()
        self.store._require_checkpoint_source_safe_in_live_store(actual)
        self._fault("before_checkpoint_source_seal", actual)
        if before != _pin(_plain_fd(self.stage, fd, self.identities[self.stage])):
            raise ws.CheckpointSourceError("checkpoint_source_changed", "source changed before protection")
        os.fchmod(fd, 0o400)
        os.fsync(fd)
        sealed = _pin(_plain_fd(self.stage, fd, self.identities[self.stage]))
        read_fd = os.open(self.stage, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            if _pin(_plain_fd(self.stage, read_fd, self.identities[self.stage])) != sealed:
                raise ws.CheckpointSourceError("checkpoint_source_changed", "source changed while retaining read descriptor")
            # All native destination handles closed at finish; close our last
            # writable descriptor before rename. The source-operation lease,
            # private directory and read-only mode enforce the owner boundary.
            os.close(self.fds.pop(self.stage))
            self._fault("before_checkpoint_source_publication", actual)
            if _pin(_plain_fd(self.stage, read_fd, self.identities[self.stage])) != sealed:
                raise ws.CheckpointSourceError("checkpoint_source_changed", "protected source changed before publication")
            current_latest = (self.store._checkpoint_source_pin(self.latest)
                              if self.latest.exists() or self.latest.is_symlink() else None)
            if current_latest != self.old_latest:
                raise ws.CheckpointSourceError("checkpoint_source_changed", "retained source changed during acquisition")
            with successor_writer_scope(self.store, lease=self.successor, **self.request):
                if self.publication_ready is not None:
                    verified = replace(actual, path=self.latest.absolute()).bind_database_digest(digest)
                    self.publication_ready({
                        "source_binding": verified.source_binding_payload(),
                        "stage_identity": list(self.identities[self.stage]),
                        "stage_pin": list(sealed),
                        "old_latest_pin": list(self.old_latest) if self.old_latest is not None else None,
                    })
                    # Persisting the private publication proof may fail or
                    # invoke owner code. Reconfirm the same sealed file before
                    # the sole authoritative source replacement.
                    if _pin(_plain_fd(self.stage, read_fd, self.identities[self.stage])) != sealed:
                        raise ws.CheckpointSourceError("checkpoint_source_changed", "protected source changed while recording publication proof")
                os.replace(self.stage, self.latest)
                self.published = True
                self.publication = replace(actual, path=self.latest.absolute()).bind_database_digest(digest)
                self.store._fsync_checkpoint_source_directory(self.store.paths.recovery)
                after = _plain_fd(self.latest, read_fd, self.identities[self.stage])
                # Rename changes ctime. Every other field, including protected mode,
                # mtime, length and inode remains exact; no writable handle survives.
                if (_pin(after)[:4] + _pin(after)[5:] != sealed[:4] + sealed[5:]
                        or stat.S_IMODE(after.st_mode) != 0o400):
                    raise ws.CheckpointSourceError("checkpoint_source_changed", "published protected source identity changed")
                self._fault("after_checkpoint_source_publication", actual)
                if _pin(_plain_fd(self.latest, read_fd, self.identities[self.stage])) != _pin(after):
                    raise ws.CheckpointSourceError("checkpoint_source_changed", "published source changed after publication")
            return self.publication
        finally:
            os.close(read_fd)

    def close(self) -> None:
        # Failure to end the actual backup/snapshot remains visible. Never
        # erase its authority metadata while a live native handle is retained.
        self.close_anchor()
        for path, fd in tuple(self.fds.items()):
            os.close(fd)
            del self.fds[path]
        if not self.published:
            self._remove_owned(self.stage)
        self._remove_owned(self.witness)
        self._remove_owned(self.intent)
        self._remove_owned(self.intent_stage)
        self.store._fsync_checkpoint_source_directory(self.store.paths.recovery)


def publish_after_release(store, *, predecessor_lease, successor_owner,
                          successor_creation_basis, acquired: Callable[[], None],
                          cancelled=None, progress=None, fault_hook=None, publication_ready=None,
                          **request):
    """Called only inside Store's source lease after original writer release."""
    ws = _store_module()
    started = monotonic()
    image = AnchoredSource(store, **request, cancelled=cancelled,
                           progress=progress, fault_hook=fault_hook,
                           publication_ready=publication_ready)
    successor = None
    error = None
    source = None
    try:
        try:
            image.acquire()
        except BaseException as exc:
            error = exc
            try:
                image.close_anchor()
            except BaseException as anchor_close_error:
                anchor_close_error.add_note("source acquisition also failed: " + type(exc).__name__)
                error = anchor_close_error
        # Reclaim even if stage creation or pinning failed. There is no early
        # response until both the actual anchor and safe writer are proven.
        try:
            successor = store._claim_writer_without_checkpoint_source_lock(
                owner=successor_owner, creation_basis=successor_creation_basis,
                expected_project_commit=request["expected_project_commit"],
                expected_root_digest=request["expected_root_digest"],
                expected_canonical_authority_digest=request["expected_canonical_authority_digest"],
                expected_current_epoch=None)
        except BaseException as claim_error:
            try:
                successor = store._reissue_checkpoint_source_successor_after_ambiguous_claim(
                    predecessor_lease=predecessor_lease, successor_owner=successor_owner,
                    successor_creation_basis=successor_creation_basis, **request)
            except Exception as proof_error:
                raise ws.CheckpointSourceWriterStateUnverifiedError(
                    "anchored source acquisition could not prove successor writer custody",
                    published_source=None, capture_error=error) from proof_error
            if not isinstance(claim_error, Exception):
                raise
        image.successor = successor
        if error is None:
            with store._checkpoint_source_active_writer_scope(lease=successor, **request):
                pass
            try:
                acquired()
                source = image.copy_and_publish()
                store._require_checkpoint_source_safe_in_live_store(source)
            except BaseException as exc:
                error = exc
    except BaseException as primary_error:
        # Preserve acquisition/claim/proof failures through cleanup rather than
        # letting an active exception bypass the combined terminal handling.
        error = primary_error
    finally:
        try:
            image.close()
        except BaseException as cleanup_error:
            if error is not None:
                cleanup_error.add_note("checkpoint source finalization also failed: " + type(error).__name__)
                cleanup_error.__cause__ = error
            error = cleanup_error
    if successor is None:
        if error is not None:
            raise error
        raise ws.CheckpointSourceReacquisitionError("anchored source has no verified successor",
                                                   capture_failure_code=None, published_source=None)
    source = source or image.publication
    try:
        with successor_writer_scope(store, lease=successor, **request):
            pass
    except Exception as proof_error:
        raise ws.CheckpointSourceWriterStateUnverifiedError(
            "anchored source finalization could not prove current writer custody",
            published_source=source, capture_error=error) from proof_error
    if error is not None:
        if not isinstance(error, Exception):
            raise error
        if image.published:
            published_error = ws.CheckpointSourcePublishedValidationError(
                getattr(error, "code", "checkpoint_source_publication_failed"),
                "checkpoint source replacement occurred but finalization did not complete",
                published_source=source)
            raise ws.CheckpointSourceFailureWithSafeWriterError(
                published_error, successor_lease=successor) from error
        if not (isinstance(error, CheckpointSourceCancelled)
                or ws._checkpoint_source_failure_is_transient_unavailable(error)):
            raise ws.CheckpointSourceFailureWithSafeWriterError(error, successor_lease=successor) from error
        return ws.CheckpointSourceHandoffResult(status="capture_failed_writer_reacquired",
            checkpoint_completed=request.get("source_kind", "checkpoint") == "checkpoint",
            source_kind=request.get("source_kind", "checkpoint"), source=None, successor_lease=successor,
            database_bytes=image.database_bytes or store._checkpoint_source_database_bytes(),
            handoff_elapsed_ms=int((monotonic() - started) * 1000),
            capture_failure_code=("checkpoint_source_cancelled" if isinstance(error, CheckpointSourceCancelled)
                                  else "checkpoint_source_capture_failed"),
            capture_failure_message="unpublished recovery source was abandoned; committed work and current writer are preserved")
    assert source is not None
    return ws.CheckpointSourceHandoffResult(status="published",
        checkpoint_completed=request.get("source_kind", "checkpoint") == "checkpoint",
        source_kind=request.get("source_kind", "checkpoint"),
        source=source, successor_lease=successor, database_bytes=source.byte_length,
        handoff_elapsed_ms=int((monotonic() - started) * 1000))
