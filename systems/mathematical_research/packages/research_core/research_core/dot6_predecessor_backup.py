"""Closed owner bridge for the retained ``mission.example.rh.fixture6`` backup.

The installed predecessor remains the schema-8 Store owner.  This module runs
that release's Store package in one isolated same-principal subprocess to
quiesce its writer, choose the newest unambiguous journaled Evidence closure,
and export the SQLite snapshot.  The executing successor release then publishes
the ordinary current full-CAS BackupSet and strongly verifies it.  No old CLI,
provider, canonical writer, or alternate backup representation is introduced.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from .dot6_successor_conversion import DOT6_MISSION_ID, DOT6_PROJECT_ID
from .dot6_successor_upgrade import (
    Dot6SuccessorUpgradeError,
    inspect_exact_live_dot6_successor_source,
)
from .evidence_store import EvidenceCAS
from .json_support import canonical_json_bytes, loads_strict_json_object
from .workspace_paths import WorkspacePathError, WorkspacePaths
from .workspace_recovery import (
    BackupSet,
    RecoveryError,
    _COMMITTED_BLOB_CAS_INVENTORY,
    _canonical_binding_from_database,
    _contained,
    _copy_verified,
    _load_persisted_backup_evidence,
    _publish_bound_backup_stage,
    _remove_tree,
    _sha256_file,
    _sqlite_integrity,
    _store_binding_from_verified_snapshot,
    _verify_installed_release_canonical_binding,
    verify_backup_set,
)
from .workspace_schema import open_snapshot_connection
from .workspace_store import (
    WorkspaceBackupReport,
    WorkspaceIntegrityReport,
    WorkspaceStore,
    _verify_historical_schema8_snapshot,
)


DOT6_PREDECESSOR_BACKUP_PREPARE_RESULT_SCHEMA_VERSION = (
    "mathematical_research.dot6_predecessor_backup_prepare_result.v1"
)
DOT6_PREDECESSOR_BACKUP_SOURCE_SCHEMA_VERSION = (
    "mathematical_research.dot6_predecessor_backup_source.v1"
)
_PREDECESSOR_BRIDGE_REQUEST_SCHEMA_VERSION = (
    "mathematical_research.dot6_predecessor_backup_bridge_request.v1"
)
_PREDECESSOR_BRIDGE_RESULT_SCHEMA_VERSION = (
    "mathematical_research.dot6_predecessor_backup_bridge_result.v1"
)
_RELEASE_RECORD_SCHEMA_VERSION = "wc.rh_mission_host_release.v1"
_RELEASE_RECORD_RELATIVE_PATH = Path(".vector-mosaic-rh-mission-release.json")
_SERVICE_PACKAGE = "@workstation-control/rh-mission-host"
_GIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_RELEASE_RECORD_KEYS = {
    "schema_version",
    "release_sha",
    "bundle_sha256",
    "bundle_size",
    "node_version",
    "pnpm_version",
    "codex_version",
    "service_package",
}
_BRIDGE_RESULT_KEYS = {
    "schema_version",
    "mission_id",
    "workspace_root",
    "closure",
    "metadata",
    "backup_report",
    "integrity_report",
    "quiesced_now",
}
_BRIDGE_CLOSURE_KEYS = {
    "closure_id",
    "closure_digest",
    "project_commit",
}
_BRIDGE_METADATA_KEYS = {
    "project_id",
    "schema_version",
    "root_digest_version",
    "operating_mode",
    "lifecycle",
    "current_writer_epoch",
    "current_project_commit",
    "current_root_digest",
    "transition_head_digest",
    "canonical_authority_digest",
}
_BACKUP_REPORT_KEYS = set(WorkspaceBackupReport.__dataclass_fields__)
_INTEGRITY_REPORT_KEYS = set(WorkspaceIntegrityReport.__dataclass_fields__)


class Dot6PredecessorBackupError(RuntimeError):
    """Fail-closed error from the one retained predecessor-backup operation."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _reject(code: str, message: str) -> Dot6PredecessorBackupError:
    return Dot6PredecessorBackupError(code, message)


@dataclass(frozen=True, slots=True)
class Dot6PredecessorBackupResult:
    mission_id: str
    workspace_root: str
    target_release: str
    source_release: str
    source_release_root: str
    source_envelope_sha256: str
    backup_id: str
    backup_manifest_sha256: str
    closure_id: str
    project_commit: int
    project_root_digest: str
    idempotent: bool

    def to_payload(self) -> dict[str, object]:
        return {
            "schema_version": DOT6_PREDECESSOR_BACKUP_PREPARE_RESULT_SCHEMA_VERSION,
            "mission_id": self.mission_id,
            "workspace_root": self.workspace_root,
            "target_release": self.target_release,
            "source_release": self.source_release,
            "source_release_root": self.source_release_root,
            "source_envelope_sha256": self.source_envelope_sha256,
            "backup_id": self.backup_id,
            "backup_manifest_sha256": self.backup_manifest_sha256,
            "closure_id": self.closure_id,
            "project_commit": self.project_commit,
            "project_root_digest": self.project_root_digest,
            "idempotent": self.idempotent,
        }


def _ordinary_path(path: Path, *, label: str, directory: bool) -> Path:
    try:
        details = path.lstat()
    except OSError as exc:
        raise _reject("installed_release_invalid", f"{label} is unavailable") from exc
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    if (
        path.is_symlink()
        or bool(getattr(details, "st_file_attributes", 0) & reparse)
        or not (stat.S_ISDIR(details.st_mode) if directory else stat.S_ISREG(details.st_mode))
    ):
        raise _reject(
            "installed_release_invalid",
            f"{label} must be one ordinary non-link "
            f"{'directory' if directory else 'file'}",
        )
    return path.resolve(strict=True)


def _validate_installed_source_release(
    *,
    source_release_root: Path,
    source_release: str,
    target_release_root: Path,
    target_release: str,
) -> tuple[Path, Mapping[str, Any]]:
    if _GIT_SHA_RE.fullmatch(source_release) is None:
        raise _reject(
            "source_release_invalid", "source release must be one lowercase Git SHA"
        )
    target_root = _ordinary_path(
        Path(os.path.abspath(target_release_root)),
        label="executing target release",
        directory=True,
    )
    source_root = _ordinary_path(
        Path(os.path.abspath(source_release_root)),
        label="installed predecessor release",
        directory=True,
    )
    if (
        target_root.name != target_release
        or source_root.name != source_release
        or source_root.parent != target_root.parent
        or source_root == target_root
    ):
        raise _reject(
            "installed_release_invalid",
            "predecessor root is not the exact sibling installed release",
        )
    record_path = _ordinary_path(
        source_root / _RELEASE_RECORD_RELATIVE_PATH,
        label="predecessor release record",
        directory=False,
    )
    try:
        record = loads_strict_json_object(record_path.read_bytes())
    except (OSError, TypeError, UnicodeError, ValueError) as exc:
        raise _reject(
            "installed_release_invalid", "predecessor release record is invalid"
        ) from exc
    if (
        set(record) != _RELEASE_RECORD_KEYS
        or record.get("schema_version") != _RELEASE_RECORD_SCHEMA_VERSION
        or record.get("release_sha") != source_release
        or record.get("service_package") != _SERVICE_PACKAGE
        or not isinstance(record.get("bundle_sha256"), str)
        or _SHA256_RE.fullmatch(str(record.get("bundle_sha256"))) is None
        or not isinstance(record.get("bundle_size"), int)
        or isinstance(record.get("bundle_size"), bool)
        or int(record["bundle_size"]) <= 0
        or any(
            not isinstance(record.get(key), str) or not str(record[key]).strip()
            for key in ("node_version", "pnpm_version", "codex_version")
        )
    ):
        raise _reject(
            "installed_release_invalid",
            "predecessor release record does not bind its exact installed source",
        )
    return source_root, record


_PREDECESSOR_BRIDGE = r'''
import dataclasses,json,sys
from pathlib import Path

request=json.loads(sys.stdin.read())
if set(request)!={"schema_version","mission_id","workspace_root","output_database"}:
    raise ValueError("bridge request has the wrong closed shape")
if request["schema_version"]!="mathematical_research.dot6_predecessor_backup_bridge_request.v1":
    raise ValueError("bridge request schema is invalid")
source_root=Path(sys.argv[1]).resolve(strict=True)
package_root=source_root/"systems"/"mathematical_research"/"packages"/"research_core"
workstation_packages=source_root/"systems"/"workstation_control"/"packages"
sys.path.insert(0,str(workstation_packages))
sys.path.insert(0,str(package_root))

from research_core.workspace_paths import WorkspacePaths,attest_current_principal
from research_core.workspace_schema import open_snapshot_connection
from research_core.workspace_store import WorkspaceStore,_validated_persisted_closure_authority_at_write,_validated_transition_journal_chain

mission_id=request["mission_id"]
if mission_id!="mission.example.rh.fixture6":
    raise ValueError("bridge accepts only the retained .6 Mission")
workspace=Path(request["workspace_root"])
output=Path(request["output_database"])
if not workspace.is_absolute() or not output.is_absolute():
    raise ValueError("bridge paths must be absolute")
paths=WorkspacePaths.from_root(workspace)
paths.revalidate_physical(require_root=True,require_database=True)
if output.exists() or output.is_symlink() or output.parent.is_symlink() or not output.parent.is_dir():
    raise ValueError("bridge output must be one absent file under a plain existing parent")
store=WorkspaceStore.open(paths,expected_project_id="project.riemann_hypothesis")
metadata=dict(store.read_metadata())
quiesced_now=False
if metadata["current_writer_epoch"] is not None or metadata["lifecycle"]=="active":
    if metadata["current_writer_epoch"] is None or metadata["lifecycle"]!="active":
        raise ValueError("schema8 writer lifecycle is internally inconsistent")
    lease=store.reissue_writer_lease(attest_current_principal())
    current=dict(store.read_metadata())
    store.release_writer(
        lease,
        expected_project_commit=int(current["current_project_commit"]),
        expected_root_digest=str(current["current_root_digest"]),
        expected_canonical_authority_digest=str(current["canonical_authority_digest"]),
        lifecycle="quiesced",
    )
    quiesced_now=True
metadata=dict(store.read_metadata())
if (
    int(metadata["schema_version"])!=8
    or int(metadata["root_digest_version"])!=4
    or metadata["operating_mode"]!="mission_runtime"
    or metadata["current_writer_epoch"] is not None
    or metadata["lifecycle"] not in {"offline","quiesced"}
):
    raise ValueError("predecessor owner is not one quiesced schema8/root4 Mission store")
integrity=store.verify_integrity()
connection=open_snapshot_connection(paths.database)
try:
    journaled_closure_ids=set()
    for journal in _validated_transition_journal_chain(connection,project_id=str(metadata["project_id"])):
        for reference in journal.auxiliary_writes:
            if not isinstance(reference,dict) or reference.get("table")!="closure_manifest":
                continue
            primary_key=reference.get("primary_key")
            if (
                not isinstance(primary_key,dict)
                or set(primary_key)!={"closure_id"}
                or not isinstance(primary_key["closure_id"],str)
                or not primary_key["closure_id"]
            ):
                raise ValueError("journaled closure reference is malformed")
            journaled_closure_ids.add(primary_key["closure_id"])
    origins=[
        _validated_persisted_closure_authority_at_write(connection,closure_id=value)
        for value in sorted(journaled_closure_ids)
    ]
finally:
    connection.close()
if not origins:
    raise ValueError("schema8 predecessor has no valid journaled Evidence closure")
latest_commit=max(item.project_commit_no for item in origins)
latest=[item for item in origins if item.project_commit_no==latest_commit]
if len(latest)!=1:
    raise ValueError("schema8 predecessor newest journaled Evidence closure is ambiguous")
closure=latest[0]
report=store.export_verified_backup(output)
final_metadata=dict(store.read_metadata())
if (
    final_metadata!=metadata
    or report.current_writer_epoch is not None
    or report.project_commit!=int(metadata["current_project_commit"])
    or report.root_digest!=str(metadata["current_root_digest"])
    or report.schema_version!=8
    or report.root_digest_version!=4
    or report.operating_mode!="mission_runtime"
):
    raise ValueError("predecessor changed during its verified owner export")
backup_report=dataclasses.asdict(report)
backup_report["target"]=str(report.target.resolve(strict=True))
payload={
    "schema_version":"mathematical_research.dot6_predecessor_backup_bridge_result.v1",
    "mission_id":mission_id,
    "workspace_root":str(paths.root),
    "closure":{
        "closure_id":closure.closure_id,
        "closure_digest":closure.closure_digest,
        "project_commit":closure.project_commit_no,
    },
    "metadata":{
        key:metadata[key]
        for key in (
            "project_id","schema_version","root_digest_version","operating_mode",
            "lifecycle","current_writer_epoch","current_project_commit",
            "current_root_digest","transition_head_digest","canonical_authority_digest",
        )
    },
    "backup_report":backup_report,
    "integrity_report":dataclasses.asdict(integrity),
    "quiesced_now":quiesced_now,
}
sys.stdout.write(json.dumps(payload,sort_keys=True,separators=(",",":"),ensure_ascii=True)+"\n")
'''


def _run_predecessor_bridge(
    *,
    source_root: Path,
    workspace_root: Path,
    output_database: Path,
) -> Mapping[str, Any]:
    request = {
        "schema_version": _PREDECESSOR_BRIDGE_REQUEST_SCHEMA_VERSION,
        "mission_id": DOT6_MISSION_ID,
        "workspace_root": str(workspace_root),
        "output_database": str(output_database),
    }
    completed = subprocess.run(
        [sys.executable, "-I", "-B", "-c", _PREDECESSOR_BRIDGE, str(source_root)],
        input=canonical_json_bytes(request).decode("ascii"),
        capture_output=True,
        text=True,
        check=False,
        env={},
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip()
        raise _reject(
            "predecessor_owner_bridge_failed",
            detail or "predecessor owner bridge exited without a result",
        )
    try:
        result = loads_strict_json_object(completed.stdout.encode("utf-8"))
    except (TypeError, UnicodeError, ValueError) as exc:
        raise _reject(
            "predecessor_owner_bridge_failed",
            "predecessor owner bridge returned invalid JSON",
        ) from exc
    if (
        set(result) != _BRIDGE_RESULT_KEYS
        or result.get("schema_version") != _PREDECESSOR_BRIDGE_RESULT_SCHEMA_VERSION
        or result.get("mission_id") != DOT6_MISSION_ID
        or set(result.get("closure", {})) != _BRIDGE_CLOSURE_KEYS
        or set(result.get("metadata", {})) != _BRIDGE_METADATA_KEYS
        or set(result.get("backup_report", {})) != _BACKUP_REPORT_KEYS
        or set(result.get("integrity_report", {})) != _INTEGRITY_REPORT_KEYS
        or not isinstance(result.get("quiesced_now"), bool)
    ):
        raise _reject(
            "predecessor_owner_bridge_failed",
            "predecessor owner bridge returned the wrong closed result",
        )
    return result


def _exact_source_envelope(
    *,
    workspace_root: Path,
    source_root: Path,
    source_release: str,
    release_record: Mapping[str, Any],
    bridge: Mapping[str, Any],
) -> Mapping[str, Any]:
    closure = bridge["closure"]
    metadata = bridge["metadata"]
    return {
        "schema_version": DOT6_PREDECESSOR_BACKUP_SOURCE_SCHEMA_VERSION,
        "mission_id": DOT6_MISSION_ID,
        "workspace_root": str(workspace_root),
        "source_release": source_release,
        "source_release_root": str(source_root),
        "source_bundle_sha256": release_record["bundle_sha256"],
        "source_bundle_size": release_record["bundle_size"],
        "project_id": metadata["project_id"],
        "project_commit": metadata["current_project_commit"],
        "project_root_digest": metadata["current_root_digest"],
        "canonical_authority_digest": metadata["canonical_authority_digest"],
        "transition_head_digest": metadata["transition_head_digest"],
        "closure_id": closure["closure_id"],
        "closure_digest": closure["closure_digest"],
        "closure_project_commit": closure["project_commit"],
    }


def _bridge_reports(
    bridge: Mapping[str, Any],
    *,
    expected_database: Path,
) -> tuple[WorkspaceBackupReport, WorkspaceIntegrityReport]:
    report_payload = dict(bridge["backup_report"])
    report_payload["target"] = Path(str(report_payload["target"]))
    try:
        backup_report = WorkspaceBackupReport(**report_payload)
        integrity_report = WorkspaceIntegrityReport(**dict(bridge["integrity_report"]))
    except (TypeError, ValueError) as exc:
        raise _reject(
            "predecessor_owner_bridge_failed",
            "predecessor owner bridge reports are malformed",
        ) from exc
    if backup_report.target.resolve(strict=True) != expected_database.resolve(strict=True):
        raise _reject(
            "predecessor_owner_bridge_failed",
            "predecessor owner bridge exported another database",
        )
    return backup_report, integrity_report


def _require_report_matches_binding(
    report: WorkspaceBackupReport,
    binding: Any,
) -> None:
    if (
        report.project_id,
        report.root_identity,
        report.canonical_authority_digest,
        report.current_writer_epoch,
        report.project_commit,
        report.root_digest,
        report.transition_head_digest,
        report.schema_version,
        report.operating_mode,
        report.root_digest_version,
        report.migration_digest,
        report.schema_object_digest,
        report.writer_epoch_high_watermark,
    ) != (
        binding.project_id,
        binding.root_identity,
        binding.canonical_authority_digest,
        binding.current_writer_epoch,
        binding.project_commit_id,
        binding.project_root_digest,
        binding.transition_head,
        binding.schema_version,
        binding.operating_mode,
        binding.root_digest_version,
        binding.migration_digest,
        binding.schema_object_digest,
        binding.writer_epoch_high_watermark,
    ):
        raise _reject(
            "predecessor_owner_bridge_failed",
            "predecessor export report differs from its copied schema8 Store",
        )


def _require_exact_predecessor_backup(
    backup_path: Path,
    *,
    source_release: str,
    closure_id: str,
    project_commit: int,
    project_root_digest: str,
) -> BackupSet:
    try:
        verified = verify_backup_set(backup_path)
    except RecoveryError as exc:
        raise _reject(exc.code, str(exc)) from exc
    manifest = verified.manifest
    if (
        manifest.backup_id != verified.path.name
        or manifest.canonical.source_commit != source_release
        or manifest.closure.closure_id != closure_id
        or manifest.cas_inventory_contract != _COMMITTED_BLOB_CAS_INVENTORY
        or manifest.store.schema_version != 8
        or manifest.store.root_digest_version != 4
        or manifest.store.operating_mode != "mission_runtime"
        or manifest.store.current_writer_epoch is not None
        or manifest.store.writer_lifecycle not in {"offline", "quiesced"}
        or manifest.store.project_commit_id != project_commit
        or manifest.store.project_root_digest != project_root_digest
        or not manifest.complete
        or manifest.restore_test.status != "passed"
    ):
        raise _reject(
            "dot6_predecessor_backup_mismatch",
            "BackupSet is not the exact full-CAS restore-tested schema8 predecessor",
        )
    try:
        inspection = inspect_exact_live_dot6_successor_source(
            backup=verified,
            source_release=source_release,
        )
    except Dot6SuccessorUpgradeError as exc:
        raise _reject(exc.code, str(exc)) from exc
    if (
        inspection.get("backup_manifest_sha256") != manifest.manifest_sha256
        or inspection.get("project_commit") != project_commit
        or inspection.get("project_root_digest") != project_root_digest
    ):
        raise _reject(
            "dot6_predecessor_backup_mismatch",
            "BackupSet inspection differs from the exact live predecessor",
        )
    return verified


def prepare_dot6_predecessor_backup(
    *,
    workspace_root: Path | str,
    source_release_root: Path | str,
    source_release: str,
    target_release: str,
    target_release_root: Path | str,
) -> Dot6PredecessorBackupResult:
    """Quiesce and publish the sole deterministic ``.6`` predecessor BackupSet."""

    if (
        _GIT_SHA_RE.fullmatch(target_release) is None
        or source_release == target_release
    ):
        raise _reject(
            "target_release_invalid",
            "successor target must be one different lowercase Git SHA",
        )
    try:
        paths = WorkspacePaths.from_root(Path(workspace_root))
        paths.revalidate_physical(require_root=True, require_database=True)
    except (OSError, WorkspacePathError) as exc:
        raise _reject("dot6_predecessor_workspace_invalid", str(exc)) from exc
    source_root, release_record = _validate_installed_source_release(
        source_release_root=Path(source_release_root),
        source_release=source_release,
        target_release_root=Path(target_release_root),
        target_release=target_release,
    )
    temporary_stage = _contained(
        paths.backups,
        paths.backups / f".prepare-dot6-{uuid.uuid4().hex}",
    )
    restore_test_root: Path | None = None
    stage = temporary_stage
    temporary_stage.mkdir(mode=0o700)
    try:
        database = temporary_stage / "workspace.sqlite3"
        bridge = _run_predecessor_bridge(
            source_root=source_root,
            workspace_root=paths.root,
            output_database=database,
        )
        if Path(str(bridge["workspace_root"])).resolve(strict=True) != paths.root:
            raise _reject(
                "predecessor_owner_bridge_failed",
                "predecessor owner bridge names another Workspace",
            )
        metadata = bridge["metadata"]
        closure = bridge["closure"]
        if (
            metadata["project_id"] != DOT6_PROJECT_ID
            or metadata["schema_version"] != 8
            or metadata["root_digest_version"] != 4
            or metadata["operating_mode"] != "mission_runtime"
            or metadata["current_writer_epoch"] is not None
            or metadata["lifecycle"] not in {"offline", "quiesced"}
            or not isinstance(metadata["current_project_commit"], int)
            or isinstance(metadata["current_project_commit"], bool)
            or not isinstance(closure["project_commit"], int)
            or isinstance(closure["project_commit"], bool)
            or int(closure["project_commit"]) > int(metadata["current_project_commit"])
            or _SHA256_RE.fullmatch(str(metadata["current_root_digest"])) is None
            or _SHA256_RE.fullmatch(str(metadata["canonical_authority_digest"])) is None
            or _SHA256_RE.fullmatch(str(closure["closure_digest"])) is None
            or not isinstance(closure["closure_id"], str)
            or not str(closure["closure_id"])
        ):
            raise _reject(
                "predecessor_owner_bridge_failed",
                "predecessor owner bridge did not return one exact schema8 source",
            )
        backup_report, integrity_report = _bridge_reports(
            bridge,
            expected_database=database,
        )
        envelope = _exact_source_envelope(
            workspace_root=paths.root,
            source_root=source_root,
            source_release=source_release,
            release_record=release_record,
            bridge=bridge,
        )
        envelope_sha256 = hashlib.sha256(canonical_json_bytes(envelope)).hexdigest()
        backup_id = f"backup.dot6.{envelope_sha256}"
        final = _contained(paths.backups, paths.backups / backup_id)
        if final.exists():
            _remove_tree(temporary_stage, owned_parent=paths.backups)
            existing = _require_exact_predecessor_backup(
                final,
                source_release=source_release,
                closure_id=str(closure["closure_id"]),
                project_commit=int(metadata["current_project_commit"]),
                project_root_digest=str(metadata["current_root_digest"]),
            )
            _verify_installed_release_canonical_binding(
                existing.manifest.canonical,
                source_root,
                exact_source_commit=source_release,
            )
            return Dot6PredecessorBackupResult(
                mission_id=DOT6_MISSION_ID,
                workspace_root=str(paths.root),
                target_release=target_release,
                source_release=source_release,
                source_release_root=str(source_root),
                source_envelope_sha256=envelope_sha256,
                backup_id=backup_id,
                backup_manifest_sha256=existing.manifest.manifest_sha256,
                closure_id=str(closure["closure_id"]),
                project_commit=int(metadata["current_project_commit"]),
                project_root_digest=str(metadata["current_root_digest"]),
                idempotent=True,
            )

        stage = _contained(
            paths.backups,
            paths.backups / f".stage-{backup_id}-{uuid.uuid4().hex}",
        )
        os.rename(temporary_stage, stage)
        database = stage / "workspace.sqlite3"
        _sqlite_integrity(database)
        sqlite_sha256, sqlite_length = _sha256_file(database)
        if (sqlite_sha256, sqlite_length) != (
            backup_report.backup_sha256,
            backup_report.byte_length,
        ):
            raise _reject(
                "predecessor_owner_bridge_failed",
                "predecessor export bytes differ from its verified report",
            )
        canonical = _canonical_binding_from_database(
            database,
            source_commit=source_release,
        )
        _verify_installed_release_canonical_binding(
            canonical,
            source_root,
            exact_source_commit=source_release,
        )
        cas = EvidenceCAS(paths)
        persisted = _load_persisted_backup_evidence(
            database,
            closure_id=str(closure["closure_id"]),
            cas=cas,
            cas_inventory_contract=_COMMITTED_BLOB_CAS_INVENTORY,
        )
        if persisted.closure.manifest_sha256 != closure["closure_digest"]:
            raise _reject(
                "predecessor_owner_bridge_failed",
                "selected closure differs from the exported predecessor snapshot",
            )
        store = WorkspaceStore(paths, DOT6_PROJECT_ID)
        connection = open_snapshot_connection(database)
        try:
            schema = _verify_historical_schema8_snapshot(connection)
            if (
                schema.schema_version != backup_report.schema_version
                or schema.migration_digest != backup_report.migration_digest
                or schema.schema_object_digest != backup_report.schema_object_digest
            ):
                raise _reject(
                    "predecessor_owner_bridge_failed",
                    "target historical verifier differs from predecessor export authority",
                )
            binding = _store_binding_from_verified_snapshot(
                store,
                connection,
                integrity_report,
            )
        finally:
            connection.close()
        _require_report_matches_binding(backup_report, binding)
        for record in persisted.inventory:
            source = cas.path_for_digest(record.sha256)
            target = _contained(stage, stage / record.logical_path)
            _copy_verified(
                source,
                target,
                record.sha256,
                record.length,
                read_only=True,
            )
        restore_test_root = _contained(
            paths.recovery,
            paths.recovery / f".restore-test-{backup_id}-{uuid.uuid4().hex}",
        )
        published = _publish_bound_backup_stage(
            stage=stage,
            final=final,
            backup_root=paths.backups,
            recovery_root=paths.recovery,
            restore_test_root=restore_test_root,
            backup_id=backup_id,
            store_binding=binding,
            canonical=canonical,
            persisted=persisted,
            sqlite_sha256=sqlite_sha256,
            sqlite_length=sqlite_length,
            fault_hook=None,
        )
        verified = _require_exact_predecessor_backup(
            published.path,
            source_release=source_release,
            closure_id=str(closure["closure_id"]),
            project_commit=int(metadata["current_project_commit"]),
            project_root_digest=str(metadata["current_root_digest"]),
        )
        return Dot6PredecessorBackupResult(
            mission_id=DOT6_MISSION_ID,
            workspace_root=str(paths.root),
            target_release=target_release,
            source_release=source_release,
            source_release_root=str(source_root),
            source_envelope_sha256=envelope_sha256,
            backup_id=backup_id,
            backup_manifest_sha256=verified.manifest.manifest_sha256,
            closure_id=str(closure["closure_id"]),
            project_commit=int(metadata["current_project_commit"]),
            project_root_digest=str(metadata["current_root_digest"]),
            idempotent=False,
        )
    except Dot6PredecessorBackupError:
        raise
    except (OSError, RecoveryError, TypeError, ValueError) as exc:
        code = getattr(exc, "code", "dot6_predecessor_backup_failed")
        raise _reject(str(code), str(exc)) from exc
    finally:
        for candidate, parent in (
            (restore_test_root, paths.recovery),
            (stage, paths.backups),
            (temporary_stage, paths.backups),
        ):
            if candidate is not None and candidate.exists():
                _remove_tree(candidate, owned_parent=parent, ignore_errors=True)


__all__ = [
    "DOT6_PREDECESSOR_BACKUP_PREPARE_RESULT_SCHEMA_VERSION",
    "Dot6PredecessorBackupError",
    "Dot6PredecessorBackupResult",
    "prepare_dot6_predecessor_backup",
]
