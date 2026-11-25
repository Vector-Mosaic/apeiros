"""Borrow a protected Store/checkpoint and materialize its backup off-host.

No SSH, daemon, source clone, writer claim, or production selection lives here.
The operator first excludes every source reader/writer, checkpoints/closes it,
protects its directory/database, and issues a root-owned admission. This owner
rechecks the real quiesced Store and file incarnations. Source bytes are borrowed
until the receiver publishes its completed BackupSet; they are never changed.

Hashing and both independent copies have durable, private SHA256 cursors. A
caller transports only the exact requested chunk. Stop between steps; a killed
copy repeats at most one chunk. Final existing recovery verification is a known
whole-payload read, separately exposed and included in the repeat-work bound.
The actual intended restore target supplies the restore test, not a third copy.
Copy verification does not claim a SQLite or scientific integrity audit.
The separate claimed-checkpoint branch borrows the actual pending artifact,
without excluding the live Store. Its portable receiver uses stdlib SHA256;
restart rehashes the copied current-file prefix without recopying its bytes.
"""
from __future__ import annotations

from collections import ChainMap

from contextlib import closing, contextmanager
import hashlib
import os
from pathlib import Path
import re
import shutil
import sqlite3
from typing import Any, Callable, Mapping

from . import workspace_recovery as recovery
from .evidence_store import EvidenceCAS
from .json_support import canonical_json_bytes, loads_strict_json_bytes
from .retained_rebuild_contract import validate_id
from .retained_rebuild_input import ResumableFileTarget, _identity, _plain, _read_chunk
from .retained_rebuild_job import atomic_snapshot
from .retained_rebuild_native import sha256_step
from .workspace_operation_lease import acquire_kernel_lease
from .workspace_paths import WorkspacePaths, normalize_logical_path
from .workspace_schema import open_immutable_snapshot_connection
from .workspace_store import WorkspaceCheckpointSource, WorkspaceCheckpointSourceAdmission, WorkspaceStore

EXPORT_SCHEMA = "research_core.workspace_backup_export.v1"
STOPPED_EXPORT_SCHEMA = "research_core.workspace_backup_export.v2"
RECEIPT_SCHEMA = "research_core.workspace_backup_transfer.v1"
ADMISSION_SCHEMA = "research_core.workspace_backup_export_admission.v1"
STOPPED_ADMISSION_SCHEMA = "research_core.workspace_backup_export_admission.v2"
CHECKPOINT_EXPORT_SCHEMA = "research_core.workspace_checkpoint_export.v1"
PORTABLE_RECEIPT_SCHEMA = "research_core.workspace_backup_portable_receive.v1"
CHECKPOINT_PREPARE_SCHEMA = "research_core.workspace_checkpoint_prepare.v1"
MAX_CHUNK = 64 * 1024 * 1024
MAX_METADATA = 32 * 1024 * 1024
RESERVE = 2 * 1024 ** 3


class TransferStopped(RuntimeError):
    """Cooperative stop; resume the retained cursor without copying again.

    Stopping a final verification repeats that saved verification phase, not
    the completed transfer. Its exposed bound may be two full payload reads.
    """


def _fail(message: str) -> None:
    raise recovery.RecoveryError("workspace_backup_transfer_invalid", message)


def _progress(progress, cancel_requested, phase: str, completed: int, total: int) -> None:
    if cancel_requested is not None and cancel_requested():
        raise TransferStopped("stopped backup paused at a recoverable owner boundary")
    if progress is not None:
        progress(phase, completed, total)


def _engine_release(value: Any) -> dict[str, str]:
    if (not isinstance(value, Mapping) or set(value) != {"source_sha", "manifest_sha256"}
            or not isinstance(value["source_sha"], str) or re.fullmatch(r"[0-9a-f]{40}", value["source_sha"]) is None
            or not isinstance(value["manifest_sha256"], str) or re.fullmatch(r"[0-9a-f]{64}", value["manifest_sha256"]) is None):
        _fail("stopped backup engine requires its exact source and installed closure manifest")
    return dict(value)


def _recovery_cut(value: Any) -> dict[str, Any]:
    from .operational_recovery_source import validate_recovery_cut
    return validate_recovery_cut(value)


def _require_idle_stopped_source(store: WorkspaceStore) -> None:
    from . import checkpoint_source_snapshot as capture
    from .operational_recovery_source import _read_state
    from .workspace_store import _CHECKPOINT_SOURCE_STAGE

    # Use the existing source owner's fixed slots and pending codec. Never
    # reinterpret or clean another source attempt while borrowing this Store.
    paths = (store._checkpoint_source_path(claimed=False), store._checkpoint_source_path(claimed=True),
             *(store.paths.recovery / name for name in (_CHECKPOINT_SOURCE_STAGE,
                 capture._INTENT_NAME, capture._INTENT_STAGE_NAME, capture._WITNESS_NAME)))
    if any(os.path.lexists(path) for path in paths):
        _fail("another checkpoint/recovery source dependency must be settled by its original owner")
    state = _read_state(store)
    if state is not None and (state["phase"] != "terminal"
            or state["result"]["status"] == "unsafe_failure" and "reconciliation_result" not in state):
        _fail("an unresolved recovery source operation excludes stopped backup")


def inspect_stopped_backup_source(*, store: WorkspaceStore, mission_id: str) -> dict[str, Any]:
    """Read the exact source before/after the caller's stopped-runtime exclusion.

    This does not establish that exclusion, claim a writer, close a source or
    change permissions. The root backup owner retains its durable intent and
    actual runtime/start fence across every dependent effect.
    """
    from .workspace_store import _validated_writer_epoch_tail

    if not isinstance(store, WorkspaceStore):
        _fail("stopped backup inspection requires the actual Store")
    store.paths.revalidate_physical(require_root=True, require_database=True)
    _require_idle_stopped_source(store)
    before = store.read_metadata()
    if (int(before["schema_version"]) != 13 or int(before["root_digest_version"]) != 6
            or before["lifecycle"] not in {"active", "quiesced"}):
        _fail("stopped operational backup requires the current schema13/root6 Store")
    metadata, checkpoint = recovery._installed_current_snapshot_facts(store.paths.database,
        mission_id=mission_id, project_id=store.project_id,
        require_quiesced_source=before["lifecycle"] == "quiesced")
    with store.snapshot_connection() as connection:
        tail = _validated_writer_epoch_tail(connection, project_id=store.project_id)
        active = connection.execute("SELECT epoch FROM writer_epoch WHERE lifecycle='active'").fetchall()
        if (tail is None or metadata != dict(store._metadata(connection)) or metadata != dict(before)
                or [row["epoch"] for row in active] != ([] if metadata["current_writer_epoch"] is None
                                                       else [metadata["current_writer_epoch"]])
                or tail["lifecycle"] != metadata["lifecycle"]
                or (metadata["current_writer_epoch"] is not None and tail["epoch"] != metadata["current_writer_epoch"])):
            _fail("stopped backup source cut or actual writer history changed")
    return {"recovery_cut": _recovery_cut({"project_commit": int(metadata["current_project_commit"]),
                "root_digest": str(metadata["current_root_digest"]),
                "canonical_authority_digest": str(metadata["canonical_authority_digest"]),
                "source_root_identity": str(metadata["root_identity"])}),
        "source": {"root": str(store.paths.root), "root_identity": store.paths.root_identity,
            "directory_identity": _pair(store.paths.root, directory=True),
            "database_identity": _pair(store.paths.database),
            "prior_writer_epoch": tail["epoch"], "prior_writer_owner": tail["owner"]},
        "writer_lifecycle": metadata["lifecycle"], "current_writer_epoch": metadata["current_writer_epoch"],
        "historical_checkpoint": (None if checkpoint is None else {
            "checkpoint_id": str(checkpoint["checkpoint_id"]), "checkpoint_sha256": str(checkpoint["payload_digest"]),
            "checkpoint_project_commit": int(checkpoint["project_commit_no"])})}


def quiesce_stopped_backup_source(*, store: WorkspaceStore, mission_id: str,
        expected_recovery_cut: Mapping[str, Any], prior_writer_epoch: int, prior_writer_owner: str,
        cancel_requested: Callable[[], bool] | None = None,
        progress: Callable[[str, int, int], None] | None = None) -> dict[str, Any]:
    """Release only the exact same-principal writer and close its WAL.

    The caller must hold the actual runtime exclusion and durable root intent.
    An interrupted call rechecks the same released tail; it never manufactures a
    successor, restores an old active row or writes scientific records. Root
    protection/restoration and its permission journal remain caller-owned.
    """
    from .workspace_paths import attest_current_principal

    if (type(prior_writer_epoch) is not int or prior_writer_epoch < 1
            or not isinstance(prior_writer_owner, str) or not prior_writer_owner):
        _fail("stopped backup requires an exact prior writer epoch and owner")
    with store._checkpoint_source_operation():
        cut = _recovery_cut(expected_recovery_cut)
        _progress(progress, cancel_requested, "source_metadata_records", 0, 3)
        before = inspect_stopped_backup_source(store=store, mission_id=mission_id)
        if (before["recovery_cut"] != cut or before["source"]["prior_writer_epoch"] != prior_writer_epoch
                or before["source"]["prior_writer_owner"] != prior_writer_owner):
            _fail("stopped source differs from the durable original cut/writer admission")
        expected = {"expected_project_commit": cut["project_commit"], "expected_root_digest": cut["root_digest"],
                    "expected_canonical_authority_digest": cut["canonical_authority_digest"]}
        _progress(progress, cancel_requested, "source_metadata_records", 1, 3)
        disposition = "quiesced_replay"
        if before["current_writer_epoch"] is not None:
            lease = store.reissue_writer_lease(attest_current_principal())
            if lease.epoch != prior_writer_epoch or lease.owner != prior_writer_owner:
                _fail("stopped backup cannot release another writer principal or epoch")
            store.release_writer(lease, **expected)
            disposition = "released"
        after = inspect_stopped_backup_source(store=store, mission_id=mission_id)
        if (after["recovery_cut"] != cut or after["source"] != before["source"]
                or after["writer_lifecycle"] != "quiesced" or after["current_writer_epoch"] is not None):
            _fail("stopped source did not retain its exact released writer and scientific cut")
        _progress(progress, cancel_requested, "source_metadata_records", 2, 3)
        checkpoint = store.checkpoint_wal(mode="TRUNCATE", **expected)
        if checkpoint[0] != 0 or checkpoint[2] < checkpoint[1]:
            _fail("stopped source checkpoint did not finish; retain the same operation")
        # The Store owner has closed its final connection. Never remove sidecars
        # manually or reopen a normal read connection after this physical proof.
        _sidecar_free(store.paths.database)
        if (_pair(store.paths.root, directory=True) != after["source"]["directory_identity"]
                or _pair(store.paths.database) != after["source"]["database_identity"]):
            _fail("stopped source incarnation changed at last close")
        _progress(progress, cancel_requested, "source_metadata_records", 3, 3)
        return {**after, "writer_disposition": disposition, "wal_checkpoint": list(checkpoint), "sidecars_absent": True}


def _sha(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _path(value: str | Path) -> Path:
    path = Path(value)
    if not path.is_absolute() or path != path.resolve(strict=False):
        _fail("transfer paths must be canonical absolute local paths")
    return path


def _pair(path: Path, *, directory: bool = False) -> list[int]:
    entry = _plain(path, directory=directory)
    return [entry.st_dev, entry.st_ino]


def _small(path: Path, *, limit: int = MAX_METADATA) -> dict[str, Any]:
    pin = _identity(_plain(path))
    if not 0 < pin[2] <= limit:
        _fail("metadata extent exceeds its bound")
    raw = _read_chunk(path, 0, pin[2], pin, protected=False)
    value = loads_strict_json_bytes(raw)
    if not isinstance(value, dict) or canonical_json_bytes(value) != raw:
        _fail("metadata is not a canonical object")
    return value


def _save(path: Path, value: Mapping[str, Any]) -> None:
    if len(canonical_json_bytes(value)) > MAX_METADATA:
        _fail("private transfer state exceeds its bound")
    atomic_snapshot(path, value)


def _write_once(path: Path, raw: bytes) -> None:
    if path.exists():
        pin = _identity(_plain(path))
        if pin[2] != len(raw) or _read_chunk(path, 0, len(raw), pin, protected=False) != raw:
            _fail("publication path already contains another result")
        return
    recovery._write_exclusive(path, raw, read_only=True)
    recovery._fsync_directory(path.parent)


def _private_root(path: Path) -> list[int]:
    entry = _plain(path, directory=True)
    if os.name == "posix" and entry.st_mode & 0o077:
        _fail("hash cursors require a private operation directory")
    return [entry.st_dev, entry.st_ino]


def _disjoint(*paths: Path) -> None:
    for index, left in enumerate(paths):
        for right in paths[index + 1:]:
            if left == right or left in right.parents or right in left.parents:
                _fail("source, state, backup and restore roots must be disjoint")


def _sidecar_free(database: Path) -> None:
    for suffix in ("-wal", "-shm", "-journal"):
        path = Path(str(database) + suffix)
        if path.exists() or path.is_symlink():
            _fail("source retains a SQLite sidecar; owner checkpoint/close is required")


def _require_root_custody(path: Path) -> None:
    _plain(path, protected=True)
    parent = _plain(path.parent, directory=True)
    if os.name != "posix" or path.stat().st_uid != 0 or parent.st_uid != 0 or parent.st_mode & 0o022:
        _fail("stopped export requires independently root-owned admission custody")


def _root_admission(path: Path, expected_sha256: str) -> dict[str, Any]:
    pin = _identity(_plain(path, protected=True))
    _require_root_custody(path)
    value = _small(path, limit=1024 * 1024)
    if _sha(value) != expected_sha256 or _identity(_plain(path, protected=True)) != pin:
        _fail("root admission differs from its independent pin")
    fields = {"schema", "operation_id", "backup_id", "mission_id", "project_id", "source",
              "source_exclusion_verified", "source_wal_clean_verified", "canonical_effect"}
    operational = value.get("schema") == STOPPED_ADMISSION_SCHEMA
    if operational:
        fields |= {"expected_recovery_cut", "selected_release_sha", "backup_engine_release"}
    if set(value) != fields:
        _fail("invalid closed export admission")
    if (value["schema"] not in {ADMISSION_SCHEMA, STOPPED_ADMISSION_SCHEMA} or value["source_exclusion_verified"] is not True
            or value["source_wal_clean_verified"] is not True or value["canonical_effect"] != "none"):
        _fail("source exclusion and clean stopped boundary are required")
    validate_id(value["operation_id"])
    if not recovery.BACKUP_ID_RE.fullmatch(value["backup_id"]):
        _fail("invalid backup identity")
    source = value["source"]
    if not isinstance(source, dict) or set(source) != {"root", "root_identity", "directory_identity",
            "database_identity", "prior_writer_epoch", "prior_writer_owner"}:
        _fail("invalid stopped source binding")
    if operational:
        cut = _recovery_cut(value["expected_recovery_cut"])
        if (cut["source_root_identity"] != source["root_identity"]
                or not isinstance(value["selected_release_sha"], str)
                or re.fullmatch(r"[0-9a-f]{40}", value["selected_release_sha"]) is None):
            _fail("stopped operational admission has another source or selected release")
        _engine_release(value["backup_engine_release"])
    return value


def _source_custody(source: Mapping[str, Any], files: list[dict[str, Any]] | None = None,
                    *, cancel_requested: Callable[[], bool] | None = None) -> None:
    root = _path(source["root"])
    database = root / "workspace.sqlite3"
    _plain(root, directory=True, protected=True)
    _plain(database, protected=True)
    if (_pair(root, directory=True) != source["directory_identity"]
            or _pair(database) != source["database_identity"]
            or WorkspacePaths.from_root(root).root_identity != source["root_identity"]):
        _fail("stopped source incarnation changed")
    _sidecar_free(database)
    if files is not None:
        for item in files:
            if cancel_requested is not None and cancel_requested():
                raise TransferStopped("stopped during source custody verification")
            if _identity(_plain(_path(item["source_path"]), protected=True)) != item["identity"]:
                _fail("borrowed source file changed")


def prepare_stopped_export(*, store: WorkspaceStore, cas: EvidenceCAS,
                           operation_root: Path | str, admission_path: Path | str,
                           admission_sha256: str,
                           selected_release_root: Path | str | None = None,
                           selected_release_sha: str | None = None,
                           backup_engine_release: Mapping[str, str] | None = None,
                           cancel_requested: Callable[[], bool] | None = None,
                           progress: Callable[[str, int, int], None] | None = None) -> dict[str, Any]:
    """Persist metadata-sized source preparation; never copy the database.

    The returned preparation is NOT a completed BackupSet. Hash it with
    ``StoppedExport.step``; only its finished export document may be transferred.
    Preparation's bounded metadata/CAS work is measured separately by operators.
    """
    root = _path(operation_root)
    _private_root(root)
    admission = _root_admission(_path(admission_path), admission_sha256)
    source = admission["source"]
    operational = admission["schema"] == STOPPED_ADMISSION_SCHEMA
    if operational:
        if (selected_release_root is None or selected_release_sha != admission["selected_release_sha"]
                or _engine_release(backup_engine_release) != admission["backup_engine_release"]):
            _fail("stopped preparation differs from the admitted selected release or backup engine")
        from .mission_attempt_runtime import installed_release_source_digest
        release_root = _path(selected_release_root)
        release_record = release_root / ".vector-mosaic-rh-mission-release.json"

        def release_facts():
            record_before = recovery._sha256_file(release_record)
            bundle = installed_release_source_digest(release_root, selected_release_sha)
            if recovery._sha256_file(release_record) != record_before:
                _fail("selected Host provenance changed during stopped preparation")
            return {"sha": selected_release_sha, "bundle_sha256": bundle, "record_sha256": record_before[0]}

        selected_release = release_facts()
    elif any(value is not None for value in (selected_release_root, selected_release_sha, backup_engine_release)):
        _fail("legacy stopped admission cannot be promoted into an operational export")
    if (not isinstance(store, WorkspaceStore) or cas.root != store.paths.root
            or store.project_id != admission["project_id"] or str(store.paths.root) != source["root"]):
        _fail("export requires the exact owning Store and CAS")
    _disjoint(root, store.paths.root)
    with acquire_kernel_lease(root / "operation.lock", format_name=EXPORT_SCHEMA,
                              scope={"operation_id": admission["operation_id"]}):
        existing = root / "prepared.json"
        if existing.exists():
            prepared = _small(existing)
            if (prepared["admission_sha256"] != admission_sha256
                    or prepared["schema"] != (STOPPED_EXPORT_SCHEMA if operational else EXPORT_SCHEMA)
                    or operational and (prepared["release"] != selected_release
                        or prepared["backup_engine_release"] != backup_engine_release
                        or prepared["recovery_cut"] != admission["expected_recovery_cut"])):
                _fail("existing preparation belongs to another admission")
            _source_custody(source, prepared["files"], cancel_requested=cancel_requested)
            return prepared
        _progress(progress, cancel_requested, "source_metadata_records", 0, 1)
        _source_custody(source)
        if operational:
            _require_idle_stopped_source(store)
        database = store.paths.database
        database_pin = _identity(_plain(database, protected=True))
        metadata, checkpoint = recovery._installed_current_snapshot_facts(database,
            mission_id=admission["mission_id"], project_id=store.project_id,
            require_quiesced_source=True, immutable=True)
        with closing(open_immutable_snapshot_connection(database)) as connection:
            if operational:
                from .workspace_store import _validated_writer_epoch_tail
                prior = _validated_writer_epoch_tail(connection, project_id=store.project_id)
            else:
                prior = connection.execute("SELECT epoch, owner, lifecycle FROM writer_epoch ORDER BY epoch DESC LIMIT 1").fetchone()
            if (prior is None or prior["lifecycle"] == "active"
                    or prior["epoch"] != source["prior_writer_epoch"]
                    or prior["owner"] != source["prior_writer_owner"]
                    or connection.execute("SELECT 1 FROM writer_epoch WHERE lifecycle='active' LIMIT 1").fetchone()):
                _fail("stopped source's last writer differs or remains active")
        if metadata["root_identity"] != source["root_identity"]:
            _fail("source metadata has another physical root identity")
        if operational:
            cut = _recovery_cut({"project_commit": int(metadata["current_project_commit"]),
                "root_digest": str(metadata["current_root_digest"]),
                "canonical_authority_digest": str(metadata["canonical_authority_digest"]),
                "source_root_identity": str(metadata["root_identity"])})
            if (cut != admission["expected_recovery_cut"] or int(metadata["schema_version"]) != 13
                    or int(metadata["root_digest_version"]) != 6):
                _fail("stopped operational source differs from its admitted current native cut")
        selected = recovery._newest_journaled_closure_from_snapshot(database, immutable=True)
        canonical = recovery._canonical_binding_from_installed_snapshot(database, immutable=True)
        if operational:
            recovery._verify_installed_release_canonical_binding(canonical, release_root,
                exact_source_commit=canonical.source_commit)
        persisted = recovery._load_persisted_backup_evidence(database, closure_id=selected.closure.closure_id,
            cas=cas, cas_inventory_contract=recovery._COMMITTED_BLOB_CAS_INVENTORY, immutable=True,
            **({"on_verification_bytes": lambda completed, total: _progress(
                progress, cancel_requested, "source_cas_verify_bytes", completed, total)}
               if progress is not None or cancel_requested is not None else {}))
        if persisted.closure != selected.closure:
            _fail("selected persisted closure changed")
        binding = recovery._store_binding_from_retained_snapshot(store, database, immutable=True)
        header = _read_chunk(database, 0, 100, database_pin, protected=True)
        if header[:16] != b"SQLite format 3\x00" or header[18:20] not in (b"\x01\x01", b"\x02\x02"):
            _fail("source SQLite header is unsupported")
        files = [{"path": "workspace.sqlite3", "source_path": str(database), "identity": database_pin,
                  "length": database_pin[2], "sha256": None, "normalize_sqlite_header": header[18:20] == b"\x02\x02"}]
        for record in persisted.inventory:
            if cancel_requested is not None and cancel_requested():
                raise TransferStopped("stopped during source file declaration")
            path = cas.path_for_digest(record.sha256)
            pin = _identity(_plain(path, protected=True))
            if pin[2] != record.length:
                _fail("committed CAS extent differs")
            files.append({"path": record.logical_path, "source_path": str(path), "identity": pin,
                "length": record.length, "sha256": record.sha256, "normalize_sqlite_header": False})
        recovery._validate_backup_relative_paths(["manifest.json", *(item["path"] for item in files)])
        backup = {"backup_id": admission["backup_id"], "created_at": recovery._now(),
            "store": binding.to_payload(), "canonical": canonical.to_payload(),
            "closure": persisted.closure.to_payload(), "cas_inventory_contract": persisted.cas_inventory_contract,
            "sqlite_relative_path": "workspace.sqlite3", "sqlite_sha256": None, "sqlite_length": database_pin[2],
            "evidence_inventory": [record.to_payload() for record in persisted.inventory],
            "evidence_root_sha256": _sha([record.to_payload() for record in persisted.inventory]),
            "evidence_metadata_sha256": persisted.metadata_sha256,
            "deletion_directives": [item.to_payload() for item in persisted.deletion_directives],
            "tombstones": [item.to_payload() for item in persisted.tombstones],
            "integrity_result": "stopped_copy_verified", "canonical_effect": "none"}
        prepared = {"schema": STOPPED_EXPORT_SCHEMA if operational else EXPORT_SCHEMA,
            "operation_id": admission["operation_id"],
            "admission_sha256": admission_sha256, "source": source, "backup": backup, "files": files,
            "source_exclusion_verified": True, "status": "prepared", "maximum_repeated_bytes": MAX_CHUNK,
            "canonical_effect": "none"}
        if operational:
            prepared.update(release=selected_release, backup_engine_release=dict(backup_engine_release),
                recovery_cut=cut, historical_checkpoint=(None if checkpoint is None else {
                    "checkpoint_id": str(checkpoint["checkpoint_id"]), "checkpoint_sha256": str(checkpoint["payload_digest"]),
                    "checkpoint_project_commit": int(checkpoint["project_commit_no"])}))
            if release_facts() != selected_release:
                _fail("selected Host provenance changed before stopped export preparation was sealed")
        _source_custody(source, files, cancel_requested=cancel_requested)
        _progress(progress, cancel_requested, "source_metadata_records", 1, 1)
        _write_once(existing, canonical_json_bytes(prepared))
        return prepared


def _export_chunk(item: Mapping[str, Any], offset: int, length: int) -> bytes:
    if type(offset) is not int or type(length) is not int or offset < 0 or not 0 <= length <= MAX_CHUNK or offset + length > item["length"]:
        _fail("chunk range is outside its exact file")
    raw = _read_chunk(_path(item["source_path"]), offset, length, item["identity"], protected=True)
    if item["normalize_sqlite_header"]:
        raw = bytearray(raw)
        for position in (18, 19):
            if offset <= position < offset + length:
                raw[position - offset] = 1
        return bytes(raw)
    return raw


class StoppedExport:
    """One source hash step per call; scientific bytes never appear in readback."""
    def __init__(self, *, operation_root: Path | str, admission_path: Path | str,
                 admission_sha256: str, hash_connection: sqlite3.Connection,
                 cancel_requested: Callable[[], bool] | None = None,
                 progress: Callable[[str, int, int], None] | None = None):
        self.root = _path(operation_root)
        self.root_identity = _private_root(self.root)
        self.admission_path = _path(admission_path)
        self.admission_sha256 = admission_sha256
        self.connection = hash_connection
        self.cancel_requested, self.progress = cancel_requested, progress
        self.prepared = prepare = _small(self.root / "prepared.json")
        admission = _root_admission(self.admission_path, admission_sha256)
        if prepare["admission_sha256"] != admission_sha256 or prepare["operation_id"] != admission["operation_id"] or prepare["source"] != admission["source"]:
            _fail("prepared export differs from admission")
        self.binding = _sha(prepare)
        self._export_cache: dict[str, Any] | None = None
        self._export_pin: list[int] | None = None
        self._file_index: dict[str, dict[str, Any]] = {}
        _source_custody(prepare["source"], prepare["files"], cancel_requested=cancel_requested)

    def step(self, *, byte_budget: int = MAX_CHUNK) -> dict[str, Any]:
        if type(byte_budget) is not int or not 1 <= byte_budget <= MAX_CHUNK:
            _fail("invalid byte budget")
        with acquire_kernel_lease(self.root / "operation.lock", format_name=EXPORT_SCHEMA,
                                  scope={"operation_id": self.prepared["operation_id"]}):
            _root_admission(self.admission_path, self.admission_sha256)
            _source_custody(self.prepared["source"])
            if _private_root(self.root) != self.root_identity:
                _fail("source operation directory changed")
            state_path = self.root / "hash-cursor.json"
            state = _small(state_path) if state_path.exists() else {"binding_sha256": self.binding, "offset": 0, "hash_state": None, "digest": None}
            if state["binding_sha256"] != self.binding:
                _fail("source cursor binding differs")
            item = self.prepared["files"][0]
            offset = state["offset"]
            _progress(self.progress, self.cancel_requested, "source_hash_bytes", offset, item["length"])
            if state["digest"] is None:
                length = min(byte_budget, item["length"] - offset)
                raw = _export_chunk(item, offset, length)
                new_state, digest = sha256_step(self.connection,
                    None if state["hash_state"] is None else bytes.fromhex(state["hash_state"]), raw,
                    final=offset + length == item["length"])
                state.update(offset=offset + length, hash_state=new_state.hex(), digest=None if digest is None else digest.hex())
                _save(state_path, state)
            done = state["digest"] is not None
            if done:
                export = loads_strict_json_bytes(canonical_json_bytes(self.prepared))
                export["status"] = "complete"
                export["files"][0]["sha256"] = state["digest"]
                export["backup"]["sqlite_sha256"] = state["digest"]
                _source_custody(export["source"], export["files"], cancel_requested=self.cancel_requested)
                if export["schema"] == STOPPED_EXPORT_SCHEMA:
                    _portable_offer_manifest(export, expected_schema=STOPPED_EXPORT_SCHEMA)
                _write_once(self.root / "export.json", canonical_json_bytes(export))
            progress = {"phase": "complete" if done else "source_hash", "completed_bytes": state["offset"],
                "total_bytes": item["length"], "maximum_repeated_bytes": MAX_CHUNK,
                "source_export_sha256": _sha(_small(self.root / "export.json")) if done else None}
            _save(self.root / "progress.json", progress)
            _progress(self.progress, self.cancel_requested, "source_hash_bytes", state["offset"], item["length"])
            return progress

    def read_chunk(self, path: str, offset: int, length: int, *, expected_export_sha256: str) -> bytes:
        export_path = self.root / "export.json"
        pin = _identity(_plain(export_path, protected=True))
        if self._export_cache is None:
            export = _small(export_path)
            if (_sha(export) != expected_export_sha256 or export["status"] != "complete"
                    or _identity(_plain(export_path, protected=True)) != pin):
                _fail("export document differs from the receiver pin")
            self._export_cache, self._export_pin = export, pin
            self._file_index = {item["path"]: item for item in export["files"]}
            self._export_digest = expected_export_sha256
        if pin != self._export_pin or expected_export_sha256 != self._export_digest:
            _fail("cached export custody or receiver pin changed")
        export = self._export_cache
        if self.cancel_requested is not None and self.cancel_requested():
            raise TransferStopped("stopped before the next source range read")
        _root_admission(self.admission_path, self.admission_sha256)
        _source_custody(export["source"])
        item = self._file_index.get(path)
        if item is None:
            _fail("requested file is not an exact declared export member")
        return _export_chunk(item, offset, length)


def _pending_manifest(export: Mapping[str, Any]) -> recovery.BackupManifest:
    # A typed, explicitly incomplete template validates canonical records. It is
    # never written as manifest.json and never passed to completed admission.
    pending = recovery.RestoreTestRecord("pending", "pending", "not_run", 0, "0" * 64,
        "0" * 64, "0" * 64, "not_run", "0" * 64)
    body = {**export["backup"], "restore_test": pending.to_payload(), "complete": False}
    return recovery._manifest_from_payload({**body, "manifest_sha256": _sha(body)})


class BackupReceiver:
    """Resumable source→BackupSet→actual-target copy with existing restore seals.

    Caller creates empty, private directories and retains this operation's state.
    A fresh step is serialized by a kernel lease. Never delete the state or output
    to retry: replay reconciles only identified partial files and exact receipts.
    """
    def __init__(self, *, export: Mapping[str, Any], expected_export_sha256: str,
                 operation_root: Path | str, backup_root: Path | str, target_root: Path | str,
                 hash_connection: sqlite3.Connection, disk_reserve_bytes: int = RESERVE):
        self.export = loads_strict_json_bytes(canonical_json_bytes(export))
        if (_sha(self.export) != expected_export_sha256 or self.export.get("schema") != EXPORT_SCHEMA
                or self.export.get("status") != "complete" or self.export.get("source_exclusion_verified") is not True
                or self.export.get("canonical_effect") != "none"):
            _fail("receiver requires an independently pinned completed source export")
        validate_id(self.export["operation_id"])
        self.manifest = _pending_manifest(self.export)
        if (self.manifest.integrity_result != "stopped_copy_verified"
                or self.manifest.checkpoint_source is not None or self.manifest.store.current_writer_epoch is not None
                or self.manifest.store.writer_lifecycle != "quiesced"):
            _fail("source is not a stopped current Store")
        self.root, self.backup_root, self.target = map(_path, (operation_root, backup_root, target_root))
        _disjoint(self.root, self.backup_root, self.target)
        self.root_identity = _private_root(self.root)
        _plain(self.backup_root, directory=True)
        _plain(self.target, directory=True)
        self.connection = hash_connection
        if type(disk_reserve_bytes) is not int or disk_reserve_bytes < RESERVE:
            _fail("receiver reserve cannot be below2GiB")
        self.reserve = disk_reserve_bytes
        self.final = self.backup_root / self.manifest.backup_id
        self.stage = self.backup_root / (".transfer-" + self.export["operation_id"])
        self.export_sha = expected_export_sha256
        self.files = [{"path": self.manifest.sqlite_relative_path, "length": self.manifest.sqlite_length,
                       "sha256": self.manifest.sqlite_sha256},
                      *({"path": item.logical_path, "length": item.length, "sha256": item.sha256}
                        for item in self.manifest.evidence_inventory)]
        declared = [{key: item[key] for key in ("path", "length", "sha256")} for item in self.export["files"]]
        if declared != self.files:
            _fail("export file inventory differs from canonical backup records")
        recovery._validate_backup_relative_paths(["manifest.json", *(item["path"] for item in self.files)])
        restorable = {item.sha256 for item in recovery._restorable_inventory(
            self.manifest.evidence_inventory, self.manifest.deletion_directives)}
        self.restore_files = [self.files[0], *(item for item in self.files[1:] if item["sha256"] in restorable)]
        self.fence = canonical_json_bytes(recovery._deletion_fence_payload(self.manifest.deletion_directives, self.manifest.tombstones))
        self.restore_files.append({"path": "deletion_fence.json", "length": len(self.fence), "sha256": hashlib.sha256(self.fence).hexdigest()})
        self.total = sum(item["length"] for item in self.files + self.restore_files)
        self.binding = {"source_export_sha256": self.export_sha, "operation_id": self.export["operation_id"],
            "backup_root": str(self.backup_root), "backup_parent_identity": _pair(self.backup_root, directory=True),
            "target_root": str(self.target), "target_identity": _pair(self.target, directory=True),
            "state_identity": self.root_identity, "disk_reserve_bytes": self.reserve}
        self._verification = None
        self._verified_pin_prefixes = {}
        self._restore_bytes = sum(item["length"] for item in self.restore_files)

    _PIN_BLOCK = 128

    def check_cursor_binding(self, state: Mapping[str, Any]) -> None:
        expected = self.binding
        if "pin_blocks" in state:
            expected = {**expected, "receiver_pin_layout": "sha256-blocks.v1"}
        if state["binding"] != expected:
            _fail("receiver cursor belongs to another physical operation")

    def _pin_series(self, state):
        backup_count = state["index"] if state["phase"] == "backup_copy" else len(self.files)
        target_count = state["index"] if state["phase"] == "restore_copy" else 0
        return (("backup_pins", self.files, backup_count), ("target_pins", self.restore_files, target_count))

    def _unpack_pins(self, state):
        blocks = state["pin_blocks"]
        if (state["phase"] not in {"backup_copy", "restore_copy"}
                or not isinstance(blocks, dict) or set(blocks) != {"backup_pins", "target_pins"}):
            _fail("invalid receiver pin block descriptor")
        for name, items, count in self._pin_series(state):
            refs = blocks[name]
            tail = state[name]
            if (type(count) is not int or not 0 <= count <= len(items)
                    or not isinstance(refs, list) or len(refs) != count // self._PIN_BLOCK
                    or not isinstance(tail, dict)
                    or set(tail) != {i["path"] for i in items[len(refs)*self._PIN_BLOCK:count]}):
                _fail("receiver pin blocks differ from completed inventory prefix")
            previous, prefix = self._verified_pin_prefixes.get(name, ([], {}))
            if refs != previous:
                prefix = {}
                for index, digest in enumerate(refs):
                    if (not isinstance(digest, str) or len(digest) != 64
                            or any(ch not in "0123456789abcdef" for ch in digest)):
                        _fail("invalid receiver pin block digest")
                    block = _small(self.root / ("receiver-pins-" + digest + ".json"))
                    start = index * self._PIN_BLOCK
                    if (_sha(block) != digest
                            or set(block) != {i["path"] for i in items[start:start + self._PIN_BLOCK]}):
                        _fail("receiver pin block differs from its digest or declared extent")
                    prefix.update(block)
                self._verified_pin_prefixes[name] = (refs, prefix)
            state[name] = ChainMap(tail, prefix)
        state["binding"] = self.binding

    def _state(self) -> dict[str, Any]:
        path = self.root / "receiver-cursor.json"
        if path.exists():
            state = _small(path)
            self.check_cursor_binding(state)
            if "pin_blocks" in state:
                self._unpack_pins(state)
            else:
                self._verified_pin_prefixes.clear()
        else:
            if self.final.exists() or self.stage.exists() or any(self.target.iterdir()):
                _fail("new receiver requires empty target and absent backup stage")
            # Intent precedes mkdir. Only the exact empty stage named by this
            # durable operation can be reconciled before its inode is saved.
            state = {"binding": self.binding, "stage_identity": None,
                "phase": "backup_copy", "index": 0, "file": None, "completed_bytes": 0,
                "backup_pins": {}, "target_pins": {}, "restore_verification": None, "manifest": None}
            _save(path, state)
        if state["stage_identity"] is None:
            if self.final.exists():
                _fail("uninitialized receiver has a published backup")
            if self.stage.exists():
                _plain(self.stage, directory=True)
                if any(self.stage.iterdir()):
                    _fail("unbound receiver stage contains payload")
            else:
                self.stage.mkdir(mode=0o700)
            recovery._fsync_directory(self.backup_root)
            state["stage_identity"] = _pair(self.stage, directory=True)
            _save(path, state)
        return state

    def _save_state(self, state: dict[str, Any]) -> None:
        path = self.root / "receiver-cursor.json"
        if state["phase"] not in {"backup_copy", "restore_copy"}:
            # The unchanged sealing and publication code uses the complete
            # pin maps, and its terminal cursor is also readable by older tools.
            state.pop("pin_blocks", None)
            for name in ("backup_pins", "target_pins"):
                if isinstance(state[name], ChainMap):
                    state[name] = dict(state[name])
            _save(path, state)
            return
        series = self._pin_series(state)
        if "pin_blocks" not in state and all(count < self._PIN_BLOCK for _, _, count in series):
            _save(path, state)
            return
        # Persist each completed group exactly once. The cursor rename commits
        # its digest only after the block is durable. An orphan after a crash
        # can be reused only if its bytes exactly match the rederived group.
        old = state.get("pin_blocks", {})
        blocks = {}
        output = {**state, "binding": {**self.binding, "receiver_pin_layout": "sha256-blocks.v1"}}
        for name, items, count in series:
            pins = state[name]
            refs = list(old.get(name, []))
            if name not in old and len(pins) != count:
                _fail("legacy receiver pins differ from completed inventory prefix")
            previous, prefix = self._verified_pin_prefixes.get(name, ([], {}))
            if previous != refs:
                _fail("receiver pin prefix differs from validated state")
            for group in range(len(refs), count // self._PIN_BLOCK):
                start = group * self._PIN_BLOCK
                block = {i["path"]: pins[i["path"]] for i in items[start:start + self._PIN_BLOCK]}
                digest = _sha(block)
                block_path = self.root / ("receiver-pins-" + digest + ".json")
                if block_path.exists():
                    if _small(block_path) != block:
                        _fail("existing receiver pin block differs")
                else:
                    _save(block_path, block)
                refs.append(digest)
                prefix.update(block)
            blocks[name] = refs
            self._verified_pin_prefixes[name] = (refs, prefix)
            output[name] = {i["path"]: pins[i["path"]] for i in items[len(refs)*self._PIN_BLOCK:count]}
        state["pin_blocks"] = blocks
        _save(path, {**output, "pin_blocks": blocks})

    def _check_pins(self, root: Path, pins: Mapping[str, Any]) -> None:
        for relative, pin in pins.items():
            if _identity(_plain(root / relative, protected=True)) != pin:
                _fail("completed copied payload changed")

    def _progress(self, state: Mapping[str, Any]) -> dict[str, Any]:
        return {"phase": state["phase"], "completed_bytes": state["completed_bytes"], "total_bytes": self.total,
            "copy_maximum_repeated_bytes": MAX_CHUNK,
            "final_verification_payload_bytes": self._restore_bytes,
            "final_verification_maximum_repeated_bytes": max(
                2 * self._restore_bytes, self.total),
            "backup_manifest_sha256": state["manifest"]["manifest_sha256"] if state["manifest"] else None,
            **(self._verification or {})}

    def _verification_callback(self, state: Mapping[str, Any], phase: str, total: int,
                               stop_requested: Callable[[], bool] | None) -> Callable[[int], None]:
        self._verification = {"verification_phase": phase, "verification_completed_bytes": 0,
            "verification_total_bytes": total, "verification_remaining_bytes": total}
        _save(self.root / "progress.json", self._progress(state))
        last_saved = 0

        def advanced(count: int) -> None:
            nonlocal last_saved
            if type(count) is not int or count < 0:
                _fail("invalid verification byte callback")
            completed = self._verification["verification_completed_bytes"] + count
            if completed > total:
                _fail("verification read exceeded its declared payload")
            self._verification.update(verification_completed_bytes=completed,
                                      verification_remaining_bytes=total - completed)
            stopping = stop_requested is not None and stop_requested()
            if completed - last_saved >= MAX_CHUNK or completed == total or stopping:
                _save(self.root / "progress.json", self._progress(state))
                last_saved = completed
            if stopping:
                raise TransferStopped("stopped during retained final verification")

        return advanced

    def step(self, read_chunk: Callable[[str, int, int], bytes], *, byte_budget: int = MAX_CHUNK,
             stop_requested: Callable[[], bool] | None = None) -> dict[str, Any]:
        if type(byte_budget) is not int or not 1 <= byte_budget <= MAX_CHUNK:
            _fail("invalid receiver byte budget")
        with acquire_kernel_lease(self.root / "operation.lock", format_name=RECEIPT_SCHEMA,
                                  scope={"operation_id": self.export["operation_id"]}):
            if (_private_root(self.root) != self.root_identity
                    or _pair(self.target, directory=True) != self.binding["target_identity"]
                    or _pair(self.backup_root, directory=True) != self.binding["backup_parent_identity"]):
                _fail("receiver directory incarnation changed")
            state = self._state()
            if stop_requested is not None and stop_requested():
                raise TransferStopped("stopped before the next retained transfer step")
            phase = state["phase"]
            if phase in {"backup_copy", "restore_copy"}:
                items = self.files if phase == "backup_copy" else self.restore_files
                destination = self.stage if phase == "backup_copy" else self.target
                if _pair(self.stage, directory=True) != state["stage_identity"]:
                    _fail("receiver backup stage changed")
                if state["index"] == len(items):
                    state.update(phase="restore_copy" if phase == "backup_copy" else "restore_verification", index=0, file=None)
                    self._save_state(state)
                else:
                    item = items[state["index"]]
                    copier = ResumableFileTarget(destination)
                    if state["file"] is None:
                        state["file"] = {"offset": 0, "hash_state": None}
                        copier._open_part(item["path"], state["file"])
                        self._save_state(state)
                    cursor = state["file"]
                    offset = cursor["offset"]
                    length = min(byte_budget, item["length"] - offset)
                    if shutil.disk_usage(destination).free < self.reserve + length:
                        _fail("receiver free space would cross its reserve")
                    if phase == "backup_copy":
                        raw = read_chunk(item["path"], offset, length)
                    elif item["path"] == "deletion_fence.json":
                        raw = self.fence[offset:offset + length]
                    else:
                        pin = state["backup_pins"][item["path"]]
                        raw = _read_chunk(self.stage / item["path"], offset, length, pin, protected=True)
                    if not isinstance(raw, bytes) or len(raw) != length:
                        _fail("transport did not return the exact requested chunk")
                    final = offset + length == item["length"]
                    next_hash, digest = sha256_step(self.connection,
                        None if cursor["hash_state"] is None else bytes.fromhex(cursor["hash_state"]), raw, final=final)
                    if final and (digest is None or digest.hex() != item["sha256"]):
                        _fail("received whole-file SHA256 differs")
                    copier._write_chunk(item["path"], cursor, raw, offset, final=final)
                    written = destination / item["path"] if final else copier._part(item["path"])
                    pin = _identity(_plain(written))
                    if _read_chunk(written, offset, length, pin, protected=False) != raw:
                        _fail("fsynced destination readback differs")
                    state["completed_bytes"] += length
                    if final:
                        state["backup_pins" if phase == "backup_copy" else "target_pins"][item["path"]] = pin
                        state.update(index=state["index"] + 1, file=None)
                    else:
                        cursor.update(offset=offset + length, hash_state=next_hash.hex())
                    self._save_state(state)
            elif phase == "restore_verification":
                self._check_pins(self.stage, state["backup_pins"])
                # A death after sealing but before cursor publication can have
                # changed only the permission metadata. Authenticate the exact
                # payload again below before accepting that interrupted seal.
                if not (self.target / recovery._READ_ONLY_SEAL).exists():
                    self._check_pins(self.target, state["target_pins"])
                else:
                    for relative, pin in state["target_pins"].items():
                        if _identity(_plain(self.target / relative))[:4] != pin[:4]:
                            _fail("interrupted restore seal changed a payload incarnation")
                relative = [item["path"] for item in self.restore_files]
                # These existing recovery-owner reads have a known full-payload
                # cost. The phase is saved before entry, and may safely repeat.
                observed = self._verification_callback(state, "restore_verify",
                    sum(item["length"] for item in self.restore_files), stop_requested)
                restored_digest = recovery._tree_digest(self.target, relative, on_bytes=observed)
                expected_digest = _sha(sorted(self.restore_files, key=lambda item: item["path"]))
                if restored_digest != expected_digest:
                    _fail("independent restore closure differs")
                seal_path = self.target / recovery._READ_ONLY_SEAL
                if seal_path.exists():
                    seal = recovery._read_only_seal_payload(self.target, relative, verified_root_sha256=restored_digest)
                    _write_once(seal_path, canonical_json_bytes(seal))
                    recovery._protect_closed_tree(self.target, deny_delete=False)
                    seal_sha = _sha(seal)
                else:
                    seal_sha = recovery._seal_restored_tree(self.target, relative, deny_delete=False,
                        verified_root_sha256=restored_digest)
                verification = recovery.RestoreVerification(restored_digest, hashlib.sha256(self.fence).hexdigest(),
                    seal_sha, "not_run", len(self.restore_files) - 2, recovery._now())
                state["restore_verification"] = verification.__dict__
                state.update(phase="publish", target_pins={item["path"]: _identity(_plain(self.target / item["path"], protected=True)) for item in self.restore_files})
                self._save_state(state)
            elif phase == "publish":
                self._publish(state, stop_requested=stop_requested)
            elif phase != "complete":
                _fail("unknown receiver phase")
            progress = self._progress(state)
            _save(self.root / "progress.json", progress)
            return progress

    def _publish(self, state: dict[str, Any], *, stop_requested: Callable[[], bool] | None = None) -> None:
        self._check_pins(self.target, state["target_pins"])
        if state["manifest"] is None:
            verification = recovery.RestoreVerification(**state["restore_verification"])
            body = {**self.export["backup"], "restore_test": recovery._restore_test_record(verification).to_payload(), "complete": True}
            state["manifest"] = {**body, "manifest_sha256": _sha(body)}
            self._save_state(state)
        manifest = recovery._manifest_from_payload(state["manifest"])
        recovery._require_pinned_completed_backup_manifest(manifest, manifest.manifest_sha256)
        location = self.final if self.final.exists() else self.stage
        if _pair(location, directory=True) != state["stage_identity"]:
            _fail("published backup incarnation changed")
        # Protection changes mode/ctime, not payload bytes. Reuse full pins
        # before first protection; after a crash, the existing owner inspector
        # authenticates every final byte before accepting the completed result.
        if not (location / "manifest.json").exists():
            self._check_pins(location, state["backup_pins"])
        _write_once(location / "manifest.json", canonical_json_bytes(manifest.to_payload()))
        recovery._protect_closed_tree(location, deny_delete=False)
        observed = self._verification_callback(state, "backup_verify", sum(item["length"] for item in self.files), stop_requested)
        backup, _report = recovery.inspect_portable_backup_set(location,
            expected_manifest_sha256=manifest.manifest_sha256, on_bytes=observed)
        if location == self.stage:
            if self.final.exists():
                _fail("backup destination appeared concurrently")
            os.rename(self.stage, self.final)
            backup = recovery.BackupSet(path=self.final, manifest=manifest)
        # Reconcile a crash after rename but before its parent durability.
        recovery._fsync_directory(self.backup_root)
        observed = self._verification_callback(state, "target_verify", sum(item["length"] for item in self.restore_files), stop_requested)
        restored = recovery._inspect_portable_fixed_target_restore(backup=backup, target_root=self.target,
            verified_source=backup, on_bytes=observed)
        if restored is None:
            _fail("actual restored target was not admitted")
        receipt = {"schema": RECEIPT_SCHEMA, "operation_id": self.export["operation_id"],
            "source_export_sha256": self.export_sha, "backup_manifest_sha256": manifest.manifest_sha256,
            "source": self.export["source"], "destination": {"root": str(self.target),
                "root_identity": WorkspacePaths.from_root(self.target).root_identity,
                "directory_identity": _pair(self.target, directory=True),
                "database_identity": _pair(self.target / "workspace.sqlite3")},
            "source_exclusion_verified": True, "status": "complete", "total_bytes": self.total,
            "completed_bytes": state["completed_bytes"],
            "maximum_repeated_bytes": max(MAX_CHUNK,
                2 * sum(item["length"] for item in self.restore_files), self.total),
            "canonical_effect": "none"}
        _write_once(self.root / "receipt.json", canonical_json_bytes(receipt))
        state["phase"] = "complete"
        self._save_state(state)


class ClaimedCheckpointPreparation:
    """One exact immutable claimed-file hash, checkpointed in <=64 MiB units.

    This operation borrows the fixed claimed artifact, not a stopped live Store.
    Its private admission/cursor are computation custody, not a source digest
    cache. A completed, byte-bound source and offer exist only after the real
    SHA-256 is complete. Neither an interruption nor replay reclaims a new file.
    """
    def __init__(self, *, store: WorkspaceStore, cas: EvidenceCAS,
            checkpoint_admission: WorkspaceCheckpointSourceAdmission,
            operation_root: Path | str, installed_release_root: Path | str,
            executing_release_sha: str, operation_id: str, hash_connection: sqlite3.Connection):
        from .mission_attempt_runtime import installed_release_source_digest
        validate_id(operation_id)
        if not isinstance(store, WorkspaceStore) or cas.root != store.paths.root:
            _fail("checkpoint preparation requires its owning Store and CAS")
        store.verify_checkpoint_source_admission(checkpoint_admission)
        self.store, self.cas, self.admission = store, cas, checkpoint_admission
        self.root, self.release = _path(operation_root), _path(installed_release_root)
        self.root_identity = _private_root(self.root)
        _disjoint(self.root, store.paths.root)
        self.release_sha, self.operation_id, self.connection = executing_release_sha, operation_id, hash_connection
        self._source: WorkspaceCheckpointSource | None = None
        self._export: dict[str, Any] | None = None
        self._custody()
        record = self.release / ".vector-mosaic-rh-mission-release.json"
        self.prepared = {"schema": CHECKPOINT_PREPARE_SCHEMA, "operation_id": operation_id,
            "operation_root_identity": self.root_identity, "admission": checkpoint_admission.to_mapping(),
            "release": {"root": str(self.release), "sha": executing_release_sha,
                "record_sha256": recovery._sha256_file(record)[0],
                "bundle_sha256": installed_release_source_digest(self.release, executing_release_sha)}}
        self.binding = _sha(self.prepared)
        with acquire_kernel_lease(self.root / "operation.lock", format_name=CHECKPOINT_EXPORT_SCHEMA,
                                  scope={"operation_id": operation_id}):
            _write_once(self.root / "prepared.json", canonical_json_bytes(self.prepared))
            if not (self.root / "progress.json").exists():
                cursor_path = self.root / "hash-cursor.json"
                cursor = _small(cursor_path) if cursor_path.exists() else {"binding_sha256": self.binding, "offset": 0}
                if (cursor.get("binding_sha256") != self.binding or type(cursor.get("offset")) is not int
                        or not 0 <= cursor["offset"] <= self.admission.metadata.byte_length):
                    _fail("checkpoint progress cursor differs from its admission")
                published = (self.root / "export.json").exists()
                self._progress("source_metadata" if published or cursor.get("digest") is not None else "source_hash",
                    self.admission.metadata.byte_length if published else cursor["offset"])

    def _custody(self) -> None:
        self.store.paths.revalidate_physical(require_root=True, require_database=True)
        if (_private_root(self.root) != self.root_identity
                or self.admission.metadata.path != self.store._checkpoint_source_path(claimed=True)
                or tuple(_identity(_plain(self.admission.metadata.path, protected=True))) != self.admission.file_identity):
            _fail("claimed checkpoint custody changed")
        _sidecar_free(self.admission.metadata.path)

    def _progress(self, phase: str, offset: int) -> dict[str, Any]:
        progress = {"schema": CHECKPOINT_PREPARE_SCHEMA, "operation_id": self.operation_id,
            "binding_sha256": self.binding, "phase": phase, "completed_bytes": offset,
            "total_bytes": self.admission.metadata.byte_length,
            "maximum_repeated_bytes": MAX_CHUNK if phase == "source_hash" else 0 if phase == "complete" else None,
            "repeated_work_scope": ("one_source_hash_chunk" if phase == "source_hash" else "none"
                if phase == "complete" else "closure_and_cas_verification_phase"),
            "source_export_sha256": _sha(self._export) if self._export is not None else None}
        _save(self.root / "progress.json", progress)
        return progress

    @property
    def source(self) -> WorkspaceCheckpointSource:
        if self._source is None:
            _fail("checkpoint preparation has no completed byte-bound source")
        return self._source

    @property
    def export(self) -> dict[str, Any]:
        if self._export is None:
            _fail("checkpoint preparation has no completed source offer")
        return self._export

    def step(self, *, byte_budget: int = MAX_CHUNK) -> dict[str, Any]:
        if type(byte_budget) is not int or not 1 <= byte_budget <= MAX_CHUNK:
            _fail("invalid checkpoint hash byte budget")
        self._custody()
        if _small(self.root / "prepared.json") != self.prepared:
            _fail("checkpoint preparation binding changed")
        length = self.admission.metadata.byte_length
        export_path = self.root / "export.json"
        with acquire_kernel_lease(self.root / "operation.lock", format_name=CHECKPOINT_EXPORT_SCHEMA,
                                  scope={"operation_id": self.operation_id}):
            if export_path.exists():
                existing = _small(export_path)
                digest, offset = existing["files"][0]["sha256"], length
            else:
                cursor_path = self.root / "hash-cursor.json"
                state = _small(cursor_path) if cursor_path.exists() else {
                    "binding_sha256": self.binding, "offset": 0, "hash_state": None, "digest": None}
                if (set(state) != {"binding_sha256", "offset", "hash_state", "digest"}
                        or state["binding_sha256"] != self.binding or type(state["offset"]) is not int
                        or not 0 <= state["offset"] <= length
                        or (state["hash_state"] is None) != (state["offset"] == 0)
                        or state["digest"] is not None and state["offset"] != length):
                    _fail("checkpoint hash cursor differs from its admitted extent")
                offset = state["offset"]
                raw_state = None if state["hash_state"] is None else bytes.fromhex(state["hash_state"])
                if raw_state is not None and int.from_bytes(raw_state[16:24], "big") != offset:
                    _fail("checkpoint hash cursor offset differs from native state")
                if state["digest"] is None:
                    amount = min(byte_budget, length - offset)
                    raw = _read_chunk(self.admission.metadata.path, offset, amount,
                        list(self.admission.file_identity), protected=True)
                    new_state, final = sha256_step(self.connection, raw_state, raw, final=offset + amount == length)
                    offset += amount
                    state.update(offset=offset, hash_state=new_state.hex(),
                        digest=None if final is None else final.hex())
                    _save(cursor_path, state)
                else:
                    # The native owner supports terminal empty readback and
                    # validates the retained state, without rereading payload.
                    _validated, final = sha256_step(self.connection, raw_state, b"", final=True)
                    if final is None or final.hex() != state["digest"]:
                        _fail("checkpoint hash terminal digest differs")
                digest = state["digest"]
        if digest is not None:
            self._progress("source_metadata", offset)
            self.store.verify_checkpoint_source_admission(self.admission)
            self._source = self.admission.metadata.bind_database_digest(digest)
            self._export = prepare_claimed_checkpoint_export(store=self.store, cas=self.cas,
                checkpoint_source=self._source, operation_root=self.root, installed_release_root=self.release,
                executing_release_sha=self.release_sha, operation_id=self.operation_id,
                _verified_admission=self.admission, _verified_hash_connection=self.connection)
        return self._progress("complete" if self._export is not None else "source_hash", offset)


def prepare_claimed_checkpoint_export(*, store: WorkspaceStore, cas: EvidenceCAS,
        checkpoint_source: WorkspaceCheckpointSource, operation_root: Path | str,
        installed_release_root: Path | str, executing_release_sha: str,
        operation_id: str, _verified_admission: WorkspaceCheckpointSourceAdmission | None = None,
        _verified_hash_connection: sqlite3.Connection | None = None) -> dict[str, Any]:
    """Borrow the real pending-bound checkpoint; create no source-side DB copy.

    The source owner retains its claimed artifact until the ordinary backup
    transaction accepts the receiver's completed manifest/receipt. Live research
    may continue: exclusion here is custody of that immutable claimed artifact,
    not a claim that the live Store has stopped.
    """
    from .mission_attempt_runtime import installed_release_source_digest

    validate_id(operation_id)
    root = _path(operation_root)
    _private_root(root)
    if (not isinstance(store, WorkspaceStore) or cas.root != store.paths.root
            or type(checkpoint_source) is not WorkspaceCheckpointSource
            or checkpoint_source.state != "claimed" or not checkpoint_source.claim_id):
        _fail("checkpoint export requires its owning Store, CAS and actual claimed source")
    _disjoint(root, store.paths.root)
    release = _path(installed_release_root)
    record = release / ".vector-mosaic-rh-mission-release.json"
    with acquire_kernel_lease(root / "operation.lock", format_name=CHECKPOINT_EXPORT_SCHEMA,
                              scope={"operation_id": operation_id}):
        export_path = root / "export.json"
        if export_path.exists():
            export = _small(export_path)
            if (export.get("schema") != CHECKPOINT_EXPORT_SCHEMA or export.get("operation_id") != operation_id
                    or export["checkpoint_source"] != checkpoint_source.source_binding_payload()
                    or export["claim_id"] != checkpoint_source.claim_id
                    or export["files"][0]["source_path"] != str(checkpoint_source.path)
                    or export["release"]["sha"] != executing_release_sha
                    or recovery._sha256_file(record)[0] != export["release"]["record_sha256"]
                    or installed_release_source_digest(release, executing_release_sha) != export["release"]["bundle_sha256"]):
                _fail("existing checkpoint export belongs to another source")
            for item in export["files"]:
                if _identity(_plain(Path(item["source_path"]), protected=True)) != item["identity"]:
                    _fail("claimed export source changed before replay")
            return export
        if _verified_admission is None:
            source = store.inspect_checkpoint_source(mission_id=checkpoint_source.mission_id,
                expected_source_incarnation=checkpoint_source.source_incarnation,
                claim_id=checkpoint_source.claim_id)
        else:
            prepared = _small(root / "prepared.json")
            cursor = _small(root / "hash-cursor.json")
            if (prepared.get("schema") != CHECKPOINT_PREPARE_SCHEMA
                    or prepared.get("operation_id") != operation_id
                    or prepared.get("operation_root_identity") != _private_root(root)
                    or prepared.get("admission") != _verified_admission.to_mapping()
                    or prepared.get("release", {}).get("root") != str(release)
                    or prepared.get("release", {}).get("sha") != executing_release_sha
                    or cursor.get("binding_sha256") != _sha(prepared)
                    or cursor.get("offset") != checkpoint_source.byte_length
                    or cursor.get("digest") != checkpoint_source.database_sha256
                    or not isinstance(cursor.get("hash_state"), str) or _verified_hash_connection is None):
                _fail("claimed export has no exact completed hash computation")
            state = bytes.fromhex(cursor["hash_state"])
            if int.from_bytes(state[16:24], "big") != checkpoint_source.byte_length:
                _fail("completed native hash extent differs from the source")
            _state, digest = sha256_step(_verified_hash_connection, state, b"", final=True)
            if digest is None or digest.hex() != checkpoint_source.database_sha256:
                _fail("completed native hash state differs from the source digest")
            store.verify_checkpoint_source_admission(_verified_admission)
            source = _verified_admission.metadata.bind_database_digest(checkpoint_source.database_sha256)
            if source != checkpoint_source:
                _fail("completed hash differs from its source admission")
        if source.source_binding_payload() != checkpoint_source.source_binding_payload():
            _fail("checkpoint source changed before borrowed export")
        database = source.path
        pin = _identity(_plain(database, protected=True))
        _sidecar_free(database)
        record_before = recovery._sha256_file(record)
        bundle_sha = installed_release_source_digest(release, executing_release_sha)
        metadata, checkpoint = recovery._installed_current_snapshot_facts(database,
            mission_id=source.mission_id, project_id=store.project_id, require_quiesced_source=True, immutable=True)
        source_binding = recovery.CheckpointSourceBinding.from_source(source)
        recovery._require_checkpoint_source_snapshot_binding(source_binding, metadata=metadata, checkpoint=checkpoint)
        if int(metadata["schema_version"]) not in {12, 13} or int(metadata["root_digest_version"]) != 6:
            _fail("borrowed protected copy requires a supported native root6 generation")
        canonical = recovery._canonical_binding_from_installed_snapshot(database, immutable=True)
        recovery._verify_installed_release_canonical_binding(canonical, release, exact_source_commit=canonical.source_commit)
        selected = recovery._newest_journaled_closure_from_snapshot(database, immutable=True)
        persisted = recovery._load_persisted_backup_evidence(database, closure_id=selected.closure.closure_id,
            cas=cas, cas_inventory_contract=recovery._COMMITTED_BLOB_CAS_INVENTORY, immutable=True)
        binding = recovery._store_binding_from_retained_snapshot(store, database, immutable=True)
        if persisted.closure != selected.closure or pin[2] != source.byte_length:
            _fail("claimed source metadata changed")
        files = [{"path": "workspace.sqlite3", "source_path": str(database), "identity": pin,
            "length": source.byte_length, "sha256": source.database_sha256, "normalize_sqlite_header": False}]
        for item in persisted.inventory:
            path = cas.path_for_digest(item.sha256)
            identity = _identity(_plain(path, protected=True))
            if identity[2] != item.length:
                _fail("claimed CAS extent differs")
            files.append({"path": item.logical_path, "source_path": str(path), "identity": identity,
                "length": item.length, "sha256": item.sha256, "normalize_sqlite_header": False})
        backup = {"backup_id": source.claim_id, "created_at": recovery._now(),
            "store": binding.to_payload(), "canonical": canonical.to_payload(),
            "closure": persisted.closure.to_payload(), "cas_inventory_contract": persisted.cas_inventory_contract,
            "sqlite_relative_path": "workspace.sqlite3", "sqlite_sha256": source.database_sha256,
            "sqlite_length": source.byte_length, "evidence_inventory": [item.to_payload() for item in persisted.inventory],
            "evidence_root_sha256": _sha([item.to_payload() for item in persisted.inventory]),
            "evidence_metadata_sha256": persisted.metadata_sha256,
            "deletion_directives": [item.to_payload() for item in persisted.deletion_directives],
            "tombstones": [item.to_payload() for item in persisted.tombstones],
            "integrity_result": "checkpoint_copy_verified", "checkpoint_source": source_binding.to_payload(),
            "canonical_effect": "none"}
        export = {"schema": CHECKPOINT_EXPORT_SCHEMA, "operation_id": operation_id, "backup": backup,
            "checkpoint_source": source.source_binding_payload(), "claim_id": source.claim_id,
            "release": {"sha": executing_release_sha, "bundle_sha256": bundle_sha, "record_sha256": record_before[0]},
            "files": files, "status": "complete", "canonical_effect": "none"}
        if (recovery._sha256_file(record) != record_before
                or installed_release_source_digest(release, executing_release_sha) != bundle_sha):
            _fail("installed source release changed during export preparation")
        for item in files:
            if _identity(_plain(Path(item["source_path"]), protected=True)) != item["identity"]:
                _fail("borrowed source changed during metadata preparation")
        _pending_manifest(export)
        if len(canonical_json_bytes(export)) > MAX_METADATA:
            _fail("checkpoint export exceeds its metadata bound")
        _write_once(export_path, canonical_json_bytes(export))
        return export


class ClaimedCheckpointExport:
    """Exact cached member reads; no per-chunk rehash of the 63-GB source."""
    def __init__(self, *, store: WorkspaceStore, operation_root: Path | str, expected_export_sha256: str):
        self.store = store
        self.root = _path(operation_root)
        self.path = self.root / "export.json"
        self.pin = _identity(_plain(self.path, protected=True))
        self.export = _small(self.path)
        if (_sha(self.export) != expected_export_sha256 or self.export.get("schema") != CHECKPOINT_EXPORT_SCHEMA
                or self.export.get("status") != "complete" or self.export["backup"]["store"]["project_id"] != store.project_id
                or self.export["checkpoint_source"]["source_root_identity"] != store.paths.root_identity):
            _fail("claimed export differs from its independent pending pin")
        self.files = {item["path"]: item for item in self.export["files"]}
        source_path = store._checkpoint_source_path(claimed=True)
        if self.files["workspace.sqlite3"]["source_path"] != str(source_path):
            _fail("claimed export names another artifact")

    def read_chunk(self, path: str, offset: int, length: int) -> bytes:
        self.store.paths.revalidate_physical(require_root=True, require_database=True)
        if _identity(_plain(self.path, protected=True)) != self.pin:
            _fail("claimed export document changed")
        item = self.files.get(path)
        if item is None:
            _fail("chunk does not name an exported member")
        return _export_chunk(item, offset, length)


def finalize_claimed_checkpoint_export(*, store: WorkspaceStore, export: Mapping[str, Any],
        receipt: Mapping[str, Any]) -> tuple[recovery.BackupManifest, str]:
    """Use accepted receiver proof plus unchanged source custody, not another scan.

    The caller must load the retained export through its independently pinned
    pending offer, as for acceptance. Source deletion stays in the Store owner.
    """
    manifest = complete_checkpoint_manifest(export, receipt)
    source = manifest.checkpoint_source
    item = export["files"][0]
    if (source is None or item["path"] != "workspace.sqlite3"
            or item["source_path"] != str(store._checkpoint_source_path(claimed=True))
            or item["sha256"] != manifest.sqlite_sha256 or item["length"] != manifest.sqlite_length
            or export["claim_id"] != manifest.backup_id):
        _fail("accepted checkpoint export names another source artifact")
    disposition = store.finalize_claimed_checkpoint_source_from_verified_export(
        mission_id=source.mission_id, claim_id=export["claim_id"],
        source_binding=source.to_payload(), expected_file_identity=item["identity"])
    return manifest, disposition


def complete_checkpoint_manifest(export: Mapping[str, Any], receipt: Mapping[str, Any]) -> recovery.BackupManifest:
    """Authenticate receiver acceptance for source claim finalization, without I/O.

    The ordinary backup transaction authenticates the receiver's local custody.
    This pure check binds its real RestoreTestRecord to the original source offer;
    it neither invents that test nor independently claims to observe remote files.
    """
    return _complete_portable_manifest(export, receipt, expected_schema=CHECKPOINT_EXPORT_SCHEMA)


def complete_stopped_manifest(export: Mapping[str, Any], receipt: Mapping[str, Any]) -> recovery.BackupManifest:
    """Accept the genuine copy proof for a stopped offer; no claim or deletion.

    Source protection and its original permissions remain root-operation-owned
    until accepted archive custody is durable. This function cannot release that
    exclusion or manufacture a checkpoint-source lease.
    """
    return _complete_portable_manifest(export, receipt, expected_schema=STOPPED_EXPORT_SCHEMA)


def _portable_offer_manifest(export: Mapping[str, Any], *, expected_schema: str) -> recovery.BackupManifest:
    if (export.get("schema") != expected_schema or export.get("status") != "complete"
            or export.get("canonical_effect") != "none"):
        _fail("portable receiver requires its exact authenticated complete offer")
    manifest = _pending_manifest(export)
    if expected_schema == CHECKPOINT_EXPORT_SCHEMA:
        if manifest.checkpoint_source is None or manifest.integrity_result != "checkpoint_copy_verified":
            _fail("portable receive requires genuine claimed checkpoint custody")
        return manifest
    if expected_schema != STOPPED_EXPORT_SCHEMA:
        _fail("portable receiver does not reinterpret historical stopped transfer offers")
    fields = {"schema", "operation_id", "admission_sha256", "source", "backup", "files",
              "source_exclusion_verified", "status", "maximum_repeated_bytes", "canonical_effect",
              "release", "backup_engine_release", "recovery_cut", "historical_checkpoint"}
    if (set(export) != fields or export["source_exclusion_verified"] is not True
            or manifest.integrity_result != "stopped_copy_verified" or manifest.checkpoint_source is not None
            or manifest.store.schema_version != 13 or manifest.store.root_digest_version != 6
            or manifest.store.writer_lifecycle != "quiesced" or manifest.store.current_writer_epoch is not None):
        _fail("portable stopped offer is not a genuine quiesced native current cut")
    _engine_release(export["backup_engine_release"])
    release = export["release"]
    if (not isinstance(release, dict) or set(release) != {"sha", "bundle_sha256", "record_sha256"}
            or not isinstance(release["sha"], str) or re.fullmatch(r"[0-9a-f]{40}", release["sha"]) is None
            or any(not isinstance(release[key], str) or re.fullmatch(r"[0-9a-f]{64}", release[key]) is None
                   for key in ("bundle_sha256", "record_sha256"))
            or not isinstance(export["admission_sha256"], str)
            or re.fullmatch(r"[0-9a-f]{64}", export["admission_sha256"]) is None):
        _fail("stopped offer selected Host or independent admission provenance is invalid")
    source = export["source"]
    if (not isinstance(source, dict) or set(source) != {"root", "root_identity", "directory_identity",
            "database_identity", "prior_writer_epoch", "prior_writer_owner"}
            or source["root_identity"] != manifest.store.root_identity
            or type(source["prior_writer_epoch"]) is not int
            or source["prior_writer_epoch"] != manifest.store.writer_epoch_high_watermark
            or not isinstance(source["prior_writer_owner"], str) or not source["prior_writer_owner"]):
        _fail("stopped offer no longer identifies its genuine released writer/source")
    cut = _recovery_cut(export["recovery_cut"])
    if cut != {"project_commit": manifest.store.project_commit_id, "root_digest": manifest.store.project_root_digest,
               "canonical_authority_digest": manifest.store.canonical_authority_digest,
               "source_root_identity": manifest.store.root_identity}:
        _fail("stopped offer recovery cut differs from its manifest")
    checkpoint = export["historical_checkpoint"]
    if checkpoint is not None and (not isinstance(checkpoint, dict) or set(checkpoint) != {
            "checkpoint_id", "checkpoint_sha256", "checkpoint_project_commit"}
            or not isinstance(checkpoint["checkpoint_id"], str) or not checkpoint["checkpoint_id"]
            or not isinstance(checkpoint["checkpoint_sha256"], str)
            or re.fullmatch(r"[0-9a-f]{64}", checkpoint["checkpoint_sha256"]) is None
            or type(checkpoint["checkpoint_project_commit"]) is not int
            or not 0 <= checkpoint["checkpoint_project_commit"] <= cut["project_commit"]):
        _fail("stopped offer historical checkpoint is not an earlier exact identity")
    return manifest


def _complete_portable_manifest(export: Mapping[str, Any], receipt: Mapping[str, Any],
                               *, expected_schema: str) -> recovery.BackupManifest:
    _portable_offer_manifest(export, expected_schema=expected_schema)
    if (
            export.get("schema") != expected_schema or export.get("status") != "complete"
            or set(receipt) != {"schema", "operation_id", "source_export_sha256", "backup_manifest_sha256",
                "restore_test", "copied_bytes", "total_bytes", "maximum_repeated_bytes", "status", "canonical_effect"}
            or receipt["schema"] != PORTABLE_RECEIPT_SCHEMA or receipt["status"] != "complete"
            or receipt["operation_id"] != export["operation_id"] or receipt["source_export_sha256"] != _sha(export)
            or receipt["canonical_effect"] != "none" or receipt["copied_bytes"] != receipt["total_bytes"]):
        _fail("portable receiver receipt differs from its source offer")
    body = {**export["backup"], "restore_test": receipt["restore_test"], "complete": True}
    manifest = recovery._manifest_from_payload({**body, "manifest_sha256": _sha(body)})
    recovery._require_pinned_completed_backup_manifest(manifest, receipt["backup_manifest_sha256"])
    if expected_schema == CHECKPOINT_EXPORT_SCHEMA and (manifest.checkpoint_source is None
            or manifest.checkpoint_source.to_payload() != export["checkpoint_source"]):
        _fail("receiver changed the actual checkpoint binding")
    protected, restored_digest, fence_digest, evidence_count = recovery._expected_restored_materialization(manifest)
    expected_seal = {"format": "research-workspace-read-only-v1", "lifecycle": "verified_read_only",
        "protected_files": list(protected), "protected_root_sha256": restored_digest,
        "writable": False, "mission_auto_resume": False, "canonical_effect": "none"}
    proof = manifest.restore_test
    if (proof.restored_root_sha256 != restored_digest or proof.deletion_fence_sha256 != fence_digest
            or proof.evidence_count != evidence_count or proof.read_only_seal_sha256 != _sha(expected_seal)
            or proof.sqlite_integrity != "not_run"):
        _fail("receiver restore proof differs from the exact source closure")
    expected_bytes = sum(item["length"] for item in export["files"]) + len(canonical_json_bytes(
        recovery._deletion_fence_payload(manifest.deletion_directives, manifest.tombstones)))
    if receipt["total_bytes"] != expected_bytes or type(receipt["maximum_repeated_bytes"]) is not int or receipt["maximum_repeated_bytes"] < 0:
        _fail("receiver work accounting differs from the declared bytes")
    return manifest


class PortableBackupReceiver:
    """Native-free off-host copy proof and temporary canonical BackupSet.

    One independent raw materialization earns the actual restore-copy proof. The
    same payload then becomes the temporary BackupSet for the existing archive
    owner. Only its two small restore-only metadata files are retired. Fenced
    blobs, if any, are added to the BackupSet only after the restore test, never
    to the tested restored tree. No SQLite connection or native library is used.

    hashlib state stays in memory. On restart only the current file's already
    copied prefix is rehashed, in bounded visible steps; copied bytes are retained.
    This maximum repeated work is the exact largest file, not a 64-MiB promise.
    Complete small files share one bounded durable intent and completion cursor.
    Interrupted batches replay at most MAX_CHUNK bytes and BATCH_FILES files;
    that additional bound does not replace the large-file prefix-rehash bound.
    """
    BATCH_FILES = 128
    BATCH_KIND = "portable_small_files_v1"

    def __init__(self, *, export: Mapping[str, Any], expected_export_sha256: str,
                 operation_root: Path | str, backup_root: Path | str,
                 disk_reserve_bytes: int = RESERVE,
                 local_volume: tuple[int, int] | None = None,
                 cancel_requested: Callable[[], bool] | None = None,
                 progress: Callable[[str, int, int], None] | None = None):
        if local_volume is not None and (
                type(local_volume) is not tuple or len(local_volume) != 2
                or any(type(value) is not int or value < 0 for value in local_volume)):
            _fail("invalid local receiver volume binding")
        self.local_volume = local_volume
        self.export = loads_strict_json_bytes(canonical_json_bytes(export))
        if (self.export.get("schema") not in {CHECKPOINT_EXPORT_SCHEMA, STOPPED_EXPORT_SCHEMA} or self.export.get("status") != "complete"
                or _sha(self.export) != expected_export_sha256 or self.export.get("canonical_effect") != "none"):
            _fail("portable receiver requires its authenticated checkpoint offer")
        validate_id(self.export["operation_id"])
        self.manifest = _portable_offer_manifest(self.export, expected_schema=self.export["schema"])
        self.root, self.backup_root = map(_path, (operation_root, backup_root))
        _disjoint(self.root, self.backup_root)
        self.root_identity = _private_root(self.root)
        self.parent_identity = _pair(self.backup_root, directory=True)
        self.stage = self.backup_root / (".receive-" + self.export["operation_id"])
        self.final = self.backup_root / self.manifest.backup_id
        self.export_sha = expected_export_sha256
        if type(disk_reserve_bytes) is not int or disk_reserve_bytes < RESERVE:
            _fail("portable receiver reserve cannot be below2GiB")
        self.reserve = disk_reserve_bytes
        self.files = [{"path": "workspace.sqlite3", "length": self.manifest.sqlite_length, "sha256": self.manifest.sqlite_sha256},
            *({"path": item.logical_path, "length": item.length, "sha256": item.sha256} for item in self.manifest.evidence_inventory)]
        if [{key: item[key] for key in ("path", "length", "sha256")} for item in self.export["files"]] != self.files:
            _fail("portable file declaration differs from canonical inventory")
        for item in self.files:
            if normalize_logical_path(item["path"]) != item["path"]:
                _fail("noncanonical portable member path")
        recovery._validate_backup_relative_paths(["manifest.json", *(item["path"] for item in self.files)])
        restorable = {item.sha256 for item in recovery._restorable_inventory(self.manifest.evidence_inventory, self.manifest.deletion_directives)}
        self.fence = canonical_json_bytes(recovery._deletion_fence_payload(self.manifest.deletion_directives, self.manifest.tombstones))
        self.restore_files = [self.files[0], *(item for item in self.files[1:] if item["sha256"] in restorable),
            {"path": "deletion_fence.json", "length": len(self.fence), "sha256": hashlib.sha256(self.fence).hexdigest()}]
        self.extra_files = [item for item in self.files[1:] if item["sha256"] not in restorable]
        self.total = sum(item["length"] for item in self.files) + len(self.fence)
        self.maximum_repeated = max(MAX_CHUNK, *(item["length"] for item in self.files))
        self.binding = {"source_export_sha256": self.export_sha, "backup_root": str(self.backup_root),
            "backup_parent_identity": self._durable_pin(self.parent_identity),
            "state_identity": self._durable_pin(self.root_identity),
            "disk_reserve_bytes": self.reserve}
        self._hasher = None
        self._hash_key = None
        self._hash_offset = 0
        self._copy_failure = None
        self.cancel_requested = cancel_requested
        self.progress = progress

    def _durable_pin(self, physical: list[int]) -> list[int]:
        """Only an enrolled local filesystem changes how its device number is saved.

        The caller authenticates the current device and its enrollment. All
        open/descriptor comparisons still use actual kernel identities.
        """
        if self.local_volume is None:
            return physical
        current, enrolled = self.local_volume
        if physical[0] != current:
            _fail("local receiver path is outside its enrolled volume")
        return [enrolled, *physical[1:]]

    def _open_target(self, copier: ResumableFileTarget, relative: str) -> list[int]:
        if self.local_volume is not None:
            parent = self.stage
            for part in Path(relative).parts[:-1]:
                parent = parent / part
                if not parent.exists():
                    break
                self._durable_pin(_pair(parent, directory=True))
        cursor = {}
        copier._open_part(relative, cursor)
        return self._durable_pin(cursor["target_identity"])

    def _check_cancel(self) -> None:
        callback = getattr(self, "cancel_requested", None)
        if callback is not None and callback():
            raise TransferStopped("portable receive stopped at a recoverable boundary")

    def _emit(self, phase: str, completed: int, total: int) -> None:
        self._check_cancel()
        callback = getattr(self, "progress", None)
        if callback is not None:
            callback(phase, completed, total)
        self._check_cancel()

    def _entries(self, phase: str, entries):
        """Count actual metadata visits; an interrupted pass may repeat on resume."""
        entries = tuple(entries)
        self._emit(phase, 0, len(entries))
        for index, entry in enumerate(entries, 1):
            yield entry
            self._emit(phase, index, len(entries))

    def _file_closure(self, location: Path, phase: str) -> set[str]:
        files = set()
        for path in self._entries(phase, location.rglob("*")):
            if self.local_volume is not None:
                self._durable_pin([path.lstat().st_dev])
            if path.is_file():
                files.add(path.relative_to(location).as_posix())
        return files

    def _protect(self, location: Path, prefix: str) -> None:
        recovery._protect_closed_tree(location, deny_delete=False, explicit_windows_acl=True,
            entry_progress=lambda phase, completed, total:
                self._emit(f"{prefix}_{phase}_entries", completed, total))

    @contextmanager
    def _copy_boundary(self, stage: str):
        """Remember only the exact failing call, without changing its exception."""
        try:
            yield
        except Exception as exc:
            try:
                self._copy_failure = (exc, stage)
            except Exception:
                pass  # Diagnostics must never replace the operational failure.
            raise

    def failure_stage(self, exc: Exception) -> str:
        failure = self._copy_failure
        return failure[1] if failure is not None and failure[0] is exc else "unclassified"

    def _save(self, state: Mapping[str, Any]) -> None:
        with self._copy_boundary("cursor_save"):
            _save(self.root / "portable-cursor.json", state)

    def _state(self) -> dict[str, Any]:
        path = self.root / "portable-cursor.json"
        if path.exists():
            state = _small(path)
            if state["binding"] != self.binding:
                _fail("portable receive cursor belongs to another operation")
        else:
            if self.final.exists() or self.stage.exists():
                _fail("new portable receive target already exists")
            state = {"binding": self.binding, "stage_identity": None, "phase": "restore_copy", "index": 0,
                "file": None, "pins": {}, "copied_bytes": 0, "restore_test": None, "manifest": None}
            self._save(state)
        if state["stage_identity"] is None:
            if self.stage.exists():
                _plain(self.stage, directory=True)
                if any(self.stage.iterdir()):
                    _fail("unbound portable stage contains data")
            else:
                self.stage.mkdir(mode=0o700)
            recovery._fsync_directory(self.backup_root)
            state["stage_identity"] = self._durable_pin(_pair(self.stage, directory=True))
            self._save(state)
        return state

    def _pins(self, state: Mapping[str, Any], *, permission_replay: bool = False) -> None:
        for relative, expected in self._entries("portable_restore_validate_entries", state["pins"].items()):
            actual = self._durable_pin(_identity(_plain(self.stage / relative)))
            if (actual[:4] != expected[:4] if permission_replay else actual != expected):
                _fail("portable completed payload changed")

    def step(self, read_chunk: Callable[[str, int, int], bytes], *, byte_budget: int = MAX_CHUNK) -> dict[str, Any]:
        self._copy_failure = None
        self._check_cancel()
        if type(byte_budget) is not int or not 1 <= byte_budget <= MAX_CHUNK:
            _fail("invalid portable copy budget")
        if self.local_volume is not None:
            # Existing control files can also be individually mounted. Reject
            # a displaced owner before opening a lease or reading saved proof.
            self._durable_pin(_private_root(self.root))
            for name in ("operation.lock", "portable-cursor.json", "receipt.json", "progress.json"):
                control = self.root / name
                if control.exists():
                    self._durable_pin(_pair(control))
        with acquire_kernel_lease(self.root / "operation.lock", format_name=PORTABLE_RECEIPT_SCHEMA,
                                  scope={"operation_id": self.export["operation_id"]}):
            if _private_root(self.root) != self.root_identity or _pair(self.backup_root, directory=True) != self.parent_identity:
                _fail("portable receiver root changed")
            state = self._state()
            location = self.final if self.final.exists() else self.stage
            if self._durable_pin(_pair(location, directory=True)) != state["stage_identity"]:
                _fail("portable materialization incarnation changed")
            rehash = False
            if state["phase"] in {"restore_copy", "extra_copy"}:
                items = self.restore_files if state["phase"] == "restore_copy" else self.extra_files
                active_batch = isinstance(state["file"], dict) and "kind" in state["file"]
                if active_batch:
                    self._copy_batch(state, items, read_chunk, byte_budget)
                elif state["index"] == len(items):
                    state.update(phase="seal_restore" if state["phase"] == "restore_copy" else "publish", index=0, file=None)
                    self._save(state)
                elif state["file"] is None and self._copy_batch(state, items, read_chunk, byte_budget):
                    pass
                else:
                    rehash = self._copy_step(state, items[state["index"]], read_chunk, byte_budget)
            elif state["phase"] == "seal_restore":
                with self._copy_boundary("seal_restore"):
                    self._seal(state)
            elif state["phase"] == "convert":
                with self._copy_boundary("convert"):
                    self._convert(state)
            elif state["phase"] == "publish":
                with self._copy_boundary("publish"):
                    self._publish_portable(state)
            elif state["phase"] == "complete":
                with self._copy_boundary("completed_validation"):
                    for relative, expected in self._entries("portable_complete_verify_entries", state["completed_pins"].items()):
                        if self._durable_pin(_identity(_plain(self.final / relative, protected=True))) != expected:
                            _fail("completed portable BackupSet changed before archive custody")
                    if self._file_closure(self.final, "portable_complete_closure_entries") != set(state["completed_pins"]):
                        _fail("completed portable BackupSet closure changed")
            else:
                _fail("unknown portable receiver phase")
            progress = {"phase": "rehash_prefix" if rehash else state["phase"],
                "copied_bytes": state["copied_bytes"], "total_bytes": self.total,
                "current_file_hash_bytes": self._hash_offset, "current_file_prefix_bytes": state["file"]["offset"] if state["file"] else 0,
                "maximum_repeated_bytes": self.maximum_repeated,
                "backup_manifest_sha256": state["manifest"]["manifest_sha256"] if state["manifest"] else None}
            with self._copy_boundary("progress_save"):
                _save(self.root / "progress.json", progress)
            return progress

    def _copy_batch(self, state: dict[str, Any], items: list[Mapping[str, Any]],
                    reader: Callable, budget: int) -> bool:
        """Bind every target before payload, then checkpoint one whole batch.

        ``file`` is a tagged active transfer, deliberately without the legacy
        ``offset`` field: old readers fail before writing a pending new batch.
        Prior completed pins/index/bytes remain unchanged until its commit.
        """
        intent = state["file"]
        if intent is None:
            selected, total = [], 0
            for item in items[state["index"]:state["index"] + self.BATCH_FILES]:
                if total + item["length"] > budget:
                    break
                selected.append(item)
                total += item["length"]
            if len(selected) < 2:
                return False
            targets = []
            with self._copy_boundary("target_open"):
                copier = ResumableFileTarget(self.stage)
                for item in selected:
                    self._check_cancel()
                    targets.append({"path": item["path"],
                                    "target_identity": self._open_target(copier, item["path"])})
                    self._check_cancel()
            intent = {"kind": self.BATCH_KIND, "phase": state["phase"],
                      "index": state["index"], "copied_bytes": state["copied_bytes"], "targets": targets}
            state["file"] = intent
            self._save(state)

        with self._copy_boundary("target_metadata"):
            if (not isinstance(intent, dict)
                    or set(intent) != {"kind", "phase", "index", "copied_bytes", "targets"}
                    or intent["kind"] != self.BATCH_KIND
                    or intent["phase"] not in {"restore_copy", "extra_copy"}
                    or intent["phase"] != state["phase"]
                    or type(intent["index"]) is not int or intent["index"] != state["index"]
                    or not 0 <= intent["index"] < len(items)
                    or type(intent["copied_bytes"]) is not int or intent["copied_bytes"] < 0
                    or intent["copied_bytes"] != state["copied_bytes"]
                    or not isinstance(intent["targets"], list)
                    or not 2 <= len(intent["targets"]) <= self.BATCH_FILES):
                _fail("invalid portable batch intent")
            selected = items[state["index"]:state["index"] + len(intent["targets"])]
            if (len(selected) != len(intent["targets"])
                    or sum(item["length"] for item in selected) > min(budget, MAX_CHUNK)
                    or len({item["path"] for item in selected}) != len(selected)):
                _fail("portable batch exceeds its current phase or byte budget")
            copier = ResumableFileTarget(self.stage)
            for item, target in zip(selected, intent["targets"]):
                self._check_cancel()
                if (not isinstance(target, dict) or set(target) != {"path", "target_identity"}
                        or target["path"] != item["path"]
                        or not isinstance(target["target_identity"], list)
                        or len(target["target_identity"]) != 2
                        or any(type(value) is not int or value < 0 for value in target["target_identity"])):
                    _fail("portable batch target differs from its ordered inventory")
                destination, part = self.stage / item["path"], copier._part(item["path"])
                published = os.path.lexists(destination)
                if published and os.path.lexists(part):
                    _fail("portable batch has conflicting publication names")
                actual = self._durable_pin(_identity(_plain(destination if published else part)))
                writable = recovery._write_bit_present((actual[5],))
                if (actual[:2] != target["target_identity"] or actual[2] > item["length"]
                        or (published or not writable) and actual[2] != item["length"]
                        or published and writable):
                    _fail("portable batch target incarnation, extent or protection changed")
                self._check_cancel()

        # Only this private working value advances during the batch. The saved
        # intent remains replayable after any exception, including a lost final
        # snapshot return. Existing file publication owns all replay barriers.
        working = {**state, "pins": dict(state["pins"])}
        for item, target in zip(selected, intent["targets"]):
            self._check_cancel()
            working["file"] = {"offset": 0, "last_identity": None,
                               "target_identity": target["target_identity"]}
            self._copy_step(working, item, reader, budget, checkpoint=False)
            self._check_cancel()
        self._save(working)
        state.update(working)
        return True

    def _copy_step(self, state: dict[str, Any], item: Mapping[str, Any], reader: Callable,
                   budget: int, *, checkpoint: bool = True) -> bool:
        with self._copy_boundary("target_open"):
            copier = ResumableFileTarget(self.stage)
        if state["file"] is None:
            state["file"] = {"offset": 0, "last_identity": None}
            with self._copy_boundary("target_open"):
                state["file"]["target_identity"] = self._open_target(copier, item["path"])
            self._save(state)
        cursor = state["file"]
        offset = cursor["offset"]
        destination = self.stage / item["path"]
        with self._copy_boundary("target_metadata"):
            current = destination if destination.exists() else copier._part(item["path"])
            physical = _identity(_plain(current))
            actual = self._durable_pin(physical)
            if actual[:2] != cursor["target_identity"] or actual[2] < offset:
                _fail("portable partial file incarnation or extent changed")
            if cursor["last_identity"] is not None and actual != cursor["last_identity"] and actual[2] == offset:
                _fail("portable committed prefix changed")
        key = (state["phase"], state["index"], tuple(cursor["target_identity"]))
        if key != self._hash_key or self._hash_offset > offset:
            self._hasher, self._hash_key, self._hash_offset = hashlib.sha256(), key, 0
        if self._hash_offset < offset:
            length = min(budget, offset - self._hash_offset)
            with self._copy_boundary("prefix_read"):
                self._check_cancel()
                prefix = _read_chunk(current, self._hash_offset, length, physical, protected=False)
                self._check_cancel()
                self._hasher.update(prefix)
            self._hash_offset += length
            return True
        length = min(budget, item["length"] - offset)
        with self._copy_boundary("target_metadata"):
            if shutil.disk_usage(self.stage).free < self.reserve + length:
                _fail("portable copy would cross its disk reserve")
        with self._copy_boundary("source_read"):
            self._check_cancel()
            raw = (self.fence[offset:offset + length] if item["path"] == "deletion_fence.json"
                   else reader(item["path"], offset, length))
            self._check_cancel()
        with self._copy_boundary("source_validation"):
            if type(raw) is not bytes or len(raw) != length:
                _fail("portable transport returned a different byte range")
            candidate = self._hasher.copy()
            candidate.update(raw)
            final = offset + length == item["length"]
            if final and candidate.hexdigest() != item["sha256"]:
                _fail("portable file SHA256 differs from authenticated source")
        with self._copy_boundary("target_write_publish"):
            self._check_cancel()
            copier._write_chunk(item["path"], {"target_identity": physical[:2]}, raw, offset, final=final)
            self._check_cancel()
        with self._copy_boundary("target_readback"):
            self._check_cancel()
            written = destination if final else copier._part(item["path"])
            physical = _identity(_plain(written))
            pin = self._durable_pin(physical)
            if _read_chunk(written, offset, length, physical, protected=False) != raw:
                _fail("portable fsynced readback differs")
            self._check_cancel()
        state["copied_bytes"] += length
        if final:
            state["pins"][item["path"]] = pin
            state.update(index=state["index"] + 1, file=None)
        else:
            cursor.update(offset=offset + length, last_identity=pin)
        if checkpoint:
            self._save(state)
        self._hasher, self._hash_offset = candidate, offset + length
        return False

    def _seal(self, state: dict[str, Any]) -> None:
        seal_path = self.stage / recovery._READ_ONLY_SEAL
        self._pins(state, permission_replay=seal_path.exists())
        protected, digest, fence_digest, count = recovery._expected_restored_materialization(self.manifest)
        actual = self._file_closure(self.stage, "portable_restore_closure_entries")
        if actual != set(protected) | ({recovery._READ_ONLY_SEAL} if seal_path.exists() else set()):
            _fail("portable restore closure contains unexpected files")
        seal = recovery._read_only_seal_payload(self.stage, protected, verified_root_sha256=digest)
        _write_once(seal_path, canonical_json_bytes(seal))
        self._protect(self.stage, "portable_restore")
        verification = recovery.RestoreVerification(digest, fence_digest, _sha(seal), "not_run", count, recovery._now())
        state["restore_test"] = recovery._restore_test_record(verification).to_payload()
        state["pins"] = {name: self._durable_pin(_identity(_plain(self.stage / name, protected=True)))
                         for name in self._entries("portable_restore_pin_entries", state["pins"])}
        state["phase"] = "convert"
        self._save(state)

    def _convert(self, state: dict[str, Any]) -> None:
        # The actual completed restore test is durable before its two temporary
        # metadata files are removed. No DB/CAS payload is deleted or rewritten.
        payload_pins = {name: pin for name, pin in state["pins"].items() if name != "deletion_fence.json"}
        for name, pin in self._entries("portable_convert_validate_entries", payload_pins.items()):
            # An interrupted directory ACL transition may change inherited ACL
            # bookkeeping/ctime, but never the independently denied payload's
            # incarnation, extent or content mtime.
            if self._durable_pin(_identity(_plain(self.stage / name, protected=True)))[:4] != pin[:4]:
                _fail("tested portable payload changed before backup publication")
        for directory in self._entries("portable_convert_permissions_entries",
                (self.stage, *(p for p in self.stage.rglob("*") if p.is_dir()))):
            # Retain the explicit per-file denies earned by _seal. Removing all
            # ACLs recursively would unnecessarily expose the tested payloads.
            if self.local_volume is not None:
                self._durable_pin(_pair(directory, directory=True))
            recovery._remove_windows_write_deny(directory)
            recovery._make_owner_writable(directory)
        protected, digest, _fence, _count = recovery._expected_restored_materialization(self.manifest)
        metadata = {"deletion_fence.json": self.fence, recovery._READ_ONLY_SEAL: canonical_json_bytes(
            recovery._read_only_seal_payload(self.stage, protected, verified_root_sha256=digest))}
        for name, expected in self._entries("portable_convert_metadata_entries", metadata.items()):
            path = self.stage / name
            if path.exists():
                pin = _identity(_plain(path))
                self._durable_pin(pin)
                if pin[2] != len(expected) or _read_chunk(path, 0, len(expected), pin, protected=False) != expected:
                    _fail("restore-only metadata differs before retirement")
                if os.name == "nt":
                    recovery._remove_windows_write_deny(path)
                    recovery._make_owner_writable(path)
                path.unlink()
                recovery._fsync_directory(self.stage)
        payload_pins = {name: self._durable_pin(_identity(_plain(self.stage / name, protected=True)))
                       for name in self._entries("portable_convert_pin_entries", payload_pins)}
        state.update(pins=payload_pins, phase="extra_copy", index=0, file=None)
        self._save(state)

    def _publish_portable(self, state: dict[str, Any]) -> None:
        if state["manifest"] is None:
            body = {**self.export["backup"], "restore_test": state["restore_test"], "complete": True}
            state["manifest"] = {**body, "manifest_sha256": _sha(body)}
            self._save(state)
        manifest = recovery._manifest_from_payload(state["manifest"])
        recovery._require_pinned_completed_backup_manifest(manifest, manifest.manifest_sha256)
        location = self.final if self.final.exists() else self.stage
        manifest_path = location / "manifest.json"
        permission_replay = manifest_path.exists()
        for name, pin in self._entries("portable_publish_validate_entries", state["pins"].items()):
            # Additional fenced CAS members were copied only after the restore
            # test and have not acquired the enclosing BackupSet ACL yet. Check
            # earned byte identities first, then protect and verify the complete
            # tree below before emitting any completion receipt.
            actual_pin = self._durable_pin(_identity(_plain(location / name)))
            if (actual_pin[:4] != pin[:4] if permission_replay else actual_pin != pin):
                _fail("portable verified member changed before publication")
        expected = {item["path"] for item in self.files}
        actual = self._file_closure(location, "portable_publish_closure_entries")
        if actual != expected | ({"manifest.json"} if manifest_path.exists() else set()):
            _fail("portable BackupSet closure differs")
        _write_once(manifest_path, canonical_json_bytes(manifest.to_payload()))
        self._protect(location, "portable_publish")
        self._emit("portable_publish_commit", 0, 3)
        if location == self.stage:
            if self.final.exists():
                _fail("portable final target appeared concurrently")
            os.rename(self.stage, self.final)
        recovery._fsync_directory(self.backup_root)
        self._emit("portable_publish_commit", 1, 3)
        receipt = {"schema": PORTABLE_RECEIPT_SCHEMA, "operation_id": self.export["operation_id"],
            "source_export_sha256": self.export_sha, "backup_manifest_sha256": manifest.manifest_sha256,
            "restore_test": state["restore_test"], "copied_bytes": state["copied_bytes"], "total_bytes": self.total,
            "maximum_repeated_bytes": self.maximum_repeated, "status": "complete", "canonical_effect": "none"}
        _complete_portable_manifest(self.export, receipt, expected_schema=self.export["schema"])
        _write_once(self.root / "receipt.json", canonical_json_bytes(receipt))
        self._emit("portable_publish_commit", 2, 3)
        state["completed_pins"] = {name: self._durable_pin(_identity(_plain(self.final / name, protected=True)))
            for name in self._entries("portable_publish_pin_entries",
                sorted({"manifest.json", *(item["path"] for item in self.files)}))}
        state["phase"] = "complete"
        self._save(state)
        self._emit("portable_publish_commit", 3, 3)
