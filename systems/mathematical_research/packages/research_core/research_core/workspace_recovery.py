"""Bound backup and fail-closed recovery for the inactive Research Workspace.

Every backup is derived from a verified :class:`WorkspaceStore`, an exact
typed Evidence closure, and a fresh live-canonical readback.  This module may
prepare a takeover permit, but it cannot activate a writer, select a live root,
resume a Mission, migrate a schema, or mutate canonical mathematics.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any, Iterable, Mapping, Sequence

from .canonical_snapshot import CANONICAL_STATE_REPO_PATH, validation_contract_digest
from .evidence_store import (
    BlobRecord,
    ClosureManifest,
    ClosureMember,
    ClosureReference,
    DeletionDirective,
    EvidenceCAS,
    EvidenceStoreError,
    EvidenceTombstone,
    cas_relative_path,
    verify_closure_manifest,
)
from .json_support import canonical_json_bytes, loads_strict_json_bytes, loads_strict_json_object
from .observability import (
    NOOP_WORKSPACE_OBSERVER,
    EventKind,
    ObservationEnvironment,
    WorkspaceObserver,
    emit_event_safely,
)
from .workspace_schema import (
    load_migrations,
    open_snapshot_connection,
    schema_object_digest,
)
from .workspace_paths import WorkspacePaths
from .workspace_store import (
    ResearchControlStoreSnapshot,
    WorkspaceBackupReport,
    WorkspaceIntegrityError,
    WorkspaceStore,
)


_RECOVERY_ISSUER_TOKEN = object()
_RECOVERY_ISSUER_SECRET = os.urandom(32)


BACKUP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
TAKEOVER_UNSEAL_MARKER = ".takeover-unseal.json"
_CARD11_MODE_SCHEMA_VERSION = 4


class RecoveryError(RuntimeError):
    """Fail-closed recovery error with a stable machine code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class RecoveryLifecycle(str, Enum):
    OFFLINE = "offline"
    RECOVERING = "recovering"
    VERIFIED_READ_ONLY = "verified_read_only"
    TAKEOVER_PENDING = "takeover_pending"
    ACTIVE = "active"
    DRAINING = "draining"
    QUIESCED = "quiesced"
    BLOCKED_READ_ONLY = "blocked_read_only"


@dataclass(frozen=True, slots=True)
class ResearchControlRecoveryReadback:
    """Exact recovery view of the shared P11-D control projection.

    It does not derive a second scheduler or resume policy.  The value merely
    preserves the store projection's zero-launch boundary for recovery-facing
    inspection.
    """

    project_id: str
    project_commit: int
    research_control_snapshot_sha256: str
    research_control_source_sha256: str
    research_control_projection_sha256: str
    zero_launch_reasons: tuple[str, ...]
    ambiguity_present: bool
    a1_intake_incomplete: bool
    mission_auto_resume: bool = False
    dispatch_authorized: bool = False
    adapter_state: str = "inactive"
    mathematical_effect: str = "none"
    _issuer_token: object = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._issuer_token is not _RECOVERY_ISSUER_TOKEN:
            raise ValueError(
                "research-control recovery readback must be issued by recovery"
            )
        if not isinstance(self.project_id, str) or not self.project_id:
            raise ValueError("recovery control project identity is required")
        if self.project_commit < 0:
            raise ValueError("recovery control project commit must be nonnegative")
        for value, label in (
            (self.research_control_snapshot_sha256, "control snapshot"),
            (self.research_control_source_sha256, "control source"),
            (self.research_control_projection_sha256, "control projection"),
        ):
            _require_digest(value, label)
        if (
            not self.zero_launch_reasons
            or "adapter_not_active" not in self.zero_launch_reasons
            or len(set(self.zero_launch_reasons)) != len(self.zero_launch_reasons)
        ):
            raise ValueError(
                "recovery control readback requires exact inactive zero-launch reasons"
            )
        object.__setattr__(
            self,
            "zero_launch_reasons",
            tuple(sorted(self.zero_launch_reasons)),
        )
        if (
            self.mission_auto_resume
            or self.dispatch_authorized
            or self.adapter_state != "inactive"
            or self.mathematical_effect != "none"
        ):
            raise ValueError(
                "pre-Card-11 recovery control remains zero-launch and proof-neutral"
            )
        if not hmac.compare_digest(
            self._issuer_seal,
            _research_control_recovery_seal(self.to_payload()),
        ):
            raise ValueError("research-control recovery issuer binding is stale")

    def to_payload(self) -> dict[str, Any]:
        return {
            "kind": "research_control_recovery_readback",
            "project_id": self.project_id,
            "project_commit": self.project_commit,
            "research_control_snapshot_sha256": (
                self.research_control_snapshot_sha256
            ),
            "research_control_source_sha256": self.research_control_source_sha256,
            "research_control_projection_sha256": (
                self.research_control_projection_sha256
            ),
            "zero_launch_reasons": list(self.zero_launch_reasons),
            "ambiguity_present": self.ambiguity_present,
            "a1_intake_incomplete": self.a1_intake_incomplete,
            "mission_auto_resume": self.mission_auto_resume,
            "dispatch_authorized": self.dispatch_authorized,
            "adapter_state": self.adapter_state,
            "mathematical_effect": self.mathematical_effect,
        }

    @property
    def digest_sha256(self) -> str:
        return _digest(canonical_json_bytes(self.to_payload()))

    def verify_issued(self) -> None:
        if type(self) is not ResearchControlRecoveryReadback:
            raise ValueError("recovery readback subclasses have no authority")
        if self._issuer_token is not _RECOVERY_ISSUER_TOKEN or not hmac.compare_digest(
            self._issuer_seal,
            _research_control_recovery_seal(self.to_payload()),
        ):
            raise ValueError("research-control recovery readback was not issued")


def _research_control_recovery_seal(payload: Mapping[str, Any]) -> str:
    return hmac.new(
        _RECOVERY_ISSUER_SECRET,
        canonical_json_bytes(
            {
                "domain": "research_control_recovery_readback",
                "payload": payload,
            }
        ),
        hashlib.sha256,
    ).hexdigest()


def derive_research_control_recovery_readback(
    control_snapshot: ResearchControlStoreSnapshot,
) -> ResearchControlRecoveryReadback:
    """Consume the exact store projection without authorizing auto-resume."""

    if type(control_snapshot) is not ResearchControlStoreSnapshot:
        raise RecoveryError(
            "research_control_snapshot_invalid",
            "recovery requires an exact store-issued research-control snapshot",
        )
    try:
        control_snapshot.verify_issued()
    except (TypeError, ValueError, WorkspaceIntegrityError) as exc:
        raise RecoveryError(
            "research_control_snapshot_invalid",
            str(exc),
        ) from exc
    projection = control_snapshot.projection.payload
    zero_launch_reasons = tuple(projection["zero_launch_reasons"])
    if (
        "adapter_not_active" not in zero_launch_reasons
        or any(item["launch_eligible"] for item in projection["session_eligibility"])
    ):
        raise RecoveryError(
            "research_control_launch_boundary_invalid",
            "pre-Card-11 recovery requires the shared projection's zero-launch state",
        )
    values = {
        "project_id": control_snapshot.project_id,
        "project_commit": control_snapshot.project_commit,
        "research_control_snapshot_sha256": control_snapshot.digest_sha256,
        "research_control_source_sha256": (
            control_snapshot.source_snapshot.digest_sha256
        ),
        "research_control_projection_sha256": (
            control_snapshot.projection.digest_sha256
        ),
        "zero_launch_reasons": zero_launch_reasons,
        "ambiguity_present": bool(projection["ambiguity"]["present"]),
        "a1_intake_incomplete": bool(
            projection["a1_intake_incomplete"]["present"]
        ),
    }
    payload = {
        "kind": "research_control_recovery_readback",
        **values,
        "zero_launch_reasons": list(zero_launch_reasons),
        "mission_auto_resume": False,
        "dispatch_authorized": False,
        "adapter_state": "inactive",
        "mathematical_effect": "none",
    }
    return ResearchControlRecoveryReadback(
        **values,
        _issuer_token=_RECOVERY_ISSUER_TOKEN,
        _issuer_seal=_research_control_recovery_seal(payload),
    )


@dataclass(frozen=True, slots=True)
class MissionAttemptRecoveryReadback:
    """Observation-only recovery position for one generic Session Attempt."""

    project_id: str
    session_id: str
    project_commit: int
    root_digest: str
    classification: str
    next_action: str
    intent_id: str | None
    intent_digest: str | None
    attempt_id: str | None
    workstation_state: str | None
    result_receipt_id: str | None
    result_digest: str | None
    evidence_binding_id: str | None
    settlement_id: str | None
    blind_relaunch_permitted: bool = False
    canonical_effect: str = "none"

    def __post_init__(self) -> None:
        actions = {
            "not_started": "start_fresh_execution",
            "intent_persisted": "inspect_workstation_intent_binding",
            "prepared_not_dispatched": "explicit_dispatch_decision",
            "result_persistence_pending": "reconcile_without_dispatch",
            "awaiting_reconciliation": "reconcile_without_dispatch",
            "blocked_unknown": "reconcile_without_dispatch",
            "evidence_materialization_pending": "materialize_verified_evidence",
            "settlement_pending": "settle_from_verified_evidence",
            "evidence_only_complete": "none",
            "settled": "none",
        }
        if self.classification not in actions or self.next_action != actions[
            self.classification
        ]:
            raise ValueError("Mission Attempt recovery state is not canonical")
        if (
            self.project_commit < 0
            or not SHA256_RE.fullmatch(self.root_digest)
            or self.blind_relaunch_permitted
            or self.canonical_effect != "none"
        ):
            raise ValueError("Mission Attempt recovery readback is not proof-neutral")
        for digest in (self.intent_digest, self.result_digest):
            if digest is not None and not SHA256_RE.fullmatch(digest):
                raise ValueError("Mission Attempt recovery digest is invalid")

    def to_payload(self) -> dict[str, Any]:
        return {
            name: getattr(self, name)
            for name in self.__dataclass_fields__
        }

    @property
    def digest_sha256(self) -> str:
        return _digest(canonical_json_bytes(self.to_payload()))


def derive_mission_attempt_recovery_readback(
    store: WorkspaceStore,
    *,
    session_id: str,
    workstation_journal: Any | None = None,
) -> MissionAttemptRecoveryReadback:
    """Classify persisted work without launching or mutating either owner."""

    if type(store) is not WorkspaceStore:
        raise TypeError("Mission Attempt recovery requires the owning WorkspaceStore")
    snapshot = store.read_mission_attempt_snapshot(session_id=session_id)
    intent = snapshot.intent
    prepared = snapshot.prepared_binding
    result_receipt = snapshot.result_receipts[-1] if snapshot.result_receipts else None
    attempt_id = str(prepared["attempt_id"]) if prepared is not None else None
    workstation_state = None
    if workstation_journal is not None and attempt_id is not None:
        try:
            record = workstation_journal.get_attempt(attempt_id)
        except Exception as exc:
            raise RecoveryError(
                "workstation_attempt_unavailable",
                "persisted prepared binding is absent from the Workstation journal",
            ) from exc
        if (
            record.attempt_id != attempt_id
            or record.intent.intent_id != intent["intent_id"]
            or record.intent.intent_digest != intent["envelope_digest"]
        ):
            raise RecoveryError(
                "workstation_attempt_binding_mismatch",
                "Workstation Attempt does not bind the persisted Session intent",
            )
        workstation_state = record.state.value

    if intent is None:
        classification = "not_started"
    elif prepared is None:
        classification = "intent_persisted"
    elif result_receipt is None:
        classification = (
            "prepared_not_dispatched"
            if workstation_state in {None, "prepared"}
            else "result_persistence_pending"
        )
    else:
        result = result_receipt["envelope"]
        lifecycle = str(result["lifecycle"])
        if lifecycle == "unknown":
            classification = "blocked_unknown"
        elif lifecycle not in {"succeeded", "failed", "cancelled"}:
            classification = "awaiting_reconciliation"
        elif snapshot.evidence_binding is None:
            classification = "evidence_materialization_pending"
        elif snapshot.settlement is not None:
            classification = "settled"
        elif bool(result["late"]):
            classification = "evidence_only_complete"
        else:
            classification = "settlement_pending"
    actions = {
        "not_started": "start_fresh_execution",
        "intent_persisted": "inspect_workstation_intent_binding",
        "prepared_not_dispatched": "explicit_dispatch_decision",
        "result_persistence_pending": "reconcile_without_dispatch",
        "awaiting_reconciliation": "reconcile_without_dispatch",
        "blocked_unknown": "reconcile_without_dispatch",
        "evidence_materialization_pending": "materialize_verified_evidence",
        "settlement_pending": "settle_from_verified_evidence",
        "evidence_only_complete": "none",
        "settled": "none",
    }
    return MissionAttemptRecoveryReadback(
        project_id=snapshot.project_id,
        session_id=session_id,
        project_commit=snapshot.project_commit,
        root_digest=snapshot.root_digest,
        classification=classification,
        next_action=actions[classification],
        intent_id=str(intent["intent_id"]) if intent is not None else None,
        intent_digest=(
            str(intent["envelope_digest"]) if intent is not None else None
        ),
        attempt_id=attempt_id,
        workstation_state=workstation_state,
        result_receipt_id=(
            str(result_receipt["receipt_id"])
            if result_receipt is not None
            else None
        ),
        result_digest=(
            str(result_receipt["envelope_digest"])
            if result_receipt is not None
            else None
        ),
        evidence_binding_id=(
            str(snapshot.evidence_binding["binding_id"])
            if snapshot.evidence_binding is not None
            else None
        ),
        settlement_id=(
            str(snapshot.settlement["settlement_id"])
            if snapshot.settlement is not None
            else None
        ),
    )


@dataclass(frozen=True)
class AppliedMigrationBinding:
    """One migration row derived from the backed-up database itself."""

    version: int
    name: str
    digest_sha256: str
    applied_at: str

    def __post_init__(self) -> None:
        if isinstance(self.version, bool) or self.version < 1:
            raise ValueError("applied migration version must be positive")
        if not self.name or not self.applied_at:
            raise ValueError("applied migration name and timestamp are required")
        _require_digest(self.digest_sha256, "applied migration digest")

    def to_payload(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "name": self.name,
            "digest_sha256": self.digest_sha256,
            "applied_at": self.applied_at,
        }


# TAKEOVER_PENDING intentionally has no generic ACTIVE edge.  Only an explicit
# TakeoverPermit may be consumed by the writer-owned transaction.
ALLOWED_TRANSITIONS: Mapping[RecoveryLifecycle, frozenset[RecoveryLifecycle]] = {
    RecoveryLifecycle.OFFLINE: frozenset({RecoveryLifecycle.RECOVERING}),
    RecoveryLifecycle.RECOVERING: frozenset(
        {RecoveryLifecycle.VERIFIED_READ_ONLY, RecoveryLifecycle.BLOCKED_READ_ONLY}
    ),
    RecoveryLifecycle.VERIFIED_READ_ONLY: frozenset(
        {
            RecoveryLifecycle.TAKEOVER_PENDING,
            RecoveryLifecycle.QUIESCED,
            RecoveryLifecycle.BLOCKED_READ_ONLY,
        }
    ),
    RecoveryLifecycle.TAKEOVER_PENDING: frozenset({RecoveryLifecycle.BLOCKED_READ_ONLY}),
    RecoveryLifecycle.ACTIVE: frozenset(
        {RecoveryLifecycle.DRAINING, RecoveryLifecycle.BLOCKED_READ_ONLY}
    ),
    RecoveryLifecycle.DRAINING: frozenset(
        {RecoveryLifecycle.QUIESCED, RecoveryLifecycle.BLOCKED_READ_ONLY}
    ),
    RecoveryLifecycle.QUIESCED: frozenset({RecoveryLifecycle.OFFLINE}),
    RecoveryLifecycle.BLOCKED_READ_ONLY: frozenset({RecoveryLifecycle.RECOVERING}),
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _require_digest(value: str, label: str) -> str:
    if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
        raise ValueError(f"{label} must be a lowercase SHA-256")
    return value


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    length = 0
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            length += len(chunk)
    return digest.hexdigest(), length


def _contained(root: Path, candidate: Path) -> Path:
    root = root.resolve()
    resolved = candidate.resolve(strict=False)
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise RecoveryError("restore_path_escape", f"path escapes recovery root: {candidate}") from exc
    return resolved


def _is_reparse_point(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        if callable(is_junction) and is_junction():
            return True
        attributes = getattr(path.lstat(), "st_file_attributes", 0)
        return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    except FileNotFoundError:
        return False


def _assert_plain_tree(root: Path, *, code: str) -> None:
    if _is_reparse_point(root) or not root.is_dir():
        raise RecoveryError(code, f"recovery-owned root is not a plain directory: {root}")
    for item in root.rglob("*"):
        if _is_reparse_point(item):
            raise RecoveryError(code, f"recovery-owned tree contains a reparse point: {item}")


def _workspace_paths_for_backup(path: Path, backup_id: str | None = None) -> WorkspacePaths:
    """Recover and validate the owning root from ``root/backups/<backup-id>``."""

    resolved = path.resolve(strict=False)
    if resolved.parent.name != "backups":
        raise RecoveryError("backup_path_invalid", "backup must be under WorkspacePaths.backups")
    paths = WorkspacePaths.from_root(resolved.parent.parent)
    paths.revalidate_physical(require_root=True)
    if resolved.parent != paths.backups.resolve(strict=True):
        raise RecoveryError("backup_path_invalid", "backup parent is not the owning backups root")
    if backup_id is not None and not (
        resolved.name == backup_id or resolved.name.startswith(f".stage-{backup_id}-")
    ):
        raise RecoveryError("backup_path_invalid", "backup directory name is not bound to backup ID")
    return paths


def _make_owner_read_only(path: Path) -> None:
    mode = stat.S_IMODE(path.stat().st_mode)
    os.chmod(path, mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def _make_owner_writable(path: Path) -> None:
    mode = stat.S_IMODE(path.stat().st_mode)
    os.chmod(path, mode | stat.S_IWUSR)


def _windows_acl_principal() -> str:
    result = subprocess.run(
        ["whoami"],
        check=False,
        capture_output=True,
        text=True,
    )
    principal = result.stdout.strip()
    if result.returncode != 0 or not principal or "\n" in principal or "\r" in principal:
        raise RecoveryError(
            "restore_not_physically_read_only",
            "unable to resolve the effective Windows identity for recovery ACLs",
        )
    return principal


def _apply_windows_write_deny(root: Path, *, deny_delete: bool = True) -> None:
    if os.name != "nt":
        return
    principal = _windows_acl_principal()
    denied_rights = "WD,AD,WEA,WA,DC,DE" if deny_delete else "WD,AD,WEA,WA"
    result = subprocess.run(
        [
            "icacls",
            str(root),
            "/deny",
            f"{principal}:(OI)(CI)({denied_rights})",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RecoveryError(
            "restore_not_physically_read_only",
            "unable to install the recovery-owned Windows write-deny ACL",
        )


def _remove_windows_write_deny(root: Path, *, recursive: bool = False) -> None:
    if os.name != "nt" or not root.exists():
        return
    command = ["icacls", str(root), "/remove:d", _windows_acl_principal()]
    if recursive:
        command.extend(["/T", "/C", "/Q"])
    result = subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RecoveryError(
            "takeover_unseal_forbidden",
            "unable to remove the recovery-owned Windows write-deny ACL",
        )


def _verify_windows_write_denied(root: Path, *, deny_delete: bool = True) -> None:
    if os.name != "nt":
        return
    probe = root / f".read-only-probe-{uuid.uuid4().hex}"
    descriptor: int | None = None
    try:
        descriptor = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except PermissionError:
        return
    except OSError as exc:
        raise RecoveryError(
            "restore_not_physically_read_only",
            f"unable to verify the recovery ACL: {exc}",
        ) from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
    try:
        _remove_windows_write_deny(root)
        probe.unlink(missing_ok=True)
        _apply_windows_write_deny(root, deny_delete=deny_delete)
    finally:
        _force_owner_read_only_tree(root, apply_windows_acl=False)
    raise RecoveryError(
        "restore_not_physically_read_only",
        "recovery-owned Windows root still permits file creation",
    )


def _force_owner_read_only_tree(root: Path, *, apply_windows_acl: bool = True) -> None:
    """Best-effort physical fail-closed protection for a recovery-owned tree."""

    for item in root.rglob("*"):
        if item.is_file():
            try:
                _make_owner_read_only(item)
            except OSError:
                pass
    for directory in sorted(
        (item for item in root.rglob("*") if item.is_dir()),
        key=lambda item: len(item.parts),
        reverse=True,
    ):
        try:
            _make_owner_read_only(directory)
        except OSError:
            pass
    try:
        _make_owner_read_only(root)
    except OSError:
        pass
    if apply_windows_acl and os.name == "nt":
        try:
            _apply_windows_write_deny(root)
        except RecoveryError:
            pass


def _protect_closed_tree(root: Path, *, deny_delete: bool = True) -> None:
    for item in root.rglob("*"):
        if item.is_file():
            _make_owner_read_only(item)
    for directory in sorted(
        (item for item in root.rglob("*") if item.is_dir()),
        key=lambda item: len(item.parts),
        reverse=True,
    ):
        _make_owner_read_only(directory)
    _make_owner_read_only(root)
    _apply_windows_write_deny(root, deny_delete=deny_delete)
    _verify_closed_tree_protection(root, deny_delete=deny_delete)


def _verify_closed_tree_protection(root: Path, *, deny_delete: bool = True) -> None:
    if any(
        stat.S_IMODE(item.stat().st_mode) & stat.S_IWUSR
        for item in root.rglob("*")
        if item.is_file()
    ):
        raise RecoveryError(
            "recovery_tree_mutable",
            "recovery-owned closed tree contains an owner-writable file",
        )
    if os.name != "nt":
        directories = (root, *(item for item in root.rglob("*") if item.is_dir()))
        if any(stat.S_IMODE(path.stat().st_mode) & stat.S_IWUSR for path in directories):
            raise RecoveryError(
                "recovery_tree_mutable",
                "recovery-owned closed tree contains an owner-writable directory",
            )
    else:
        _verify_windows_write_denied(root, deny_delete=deny_delete)


def _read_only_seal_payload(root: Path, relative_files: Iterable[str]) -> dict[str, Any]:
    protected = tuple(sorted(set(relative_files)))
    return {
        "format": "research-workspace-read-only-v1",
        "lifecycle": RecoveryLifecycle.VERIFIED_READ_ONLY.value,
        "protected_files": list(protected),
        "protected_root_sha256": _tree_digest(root, protected),
        "writable": False,
        "mission_auto_resume": False,
        "canonical_effect": "none",
    }


def _seal_restored_tree(root: Path, relative_files: Iterable[str]) -> str:
    protected = tuple(sorted(set(relative_files)))
    seal_raw = canonical_json_bytes(_read_only_seal_payload(root, protected))
    seal_path = root / "read_only_seal.json"
    _write_exclusive(seal_path, seal_raw, read_only=True)
    _protect_closed_tree(root)
    return _digest(seal_raw)


def _verify_read_only_seal(root: Path, relative_files: Iterable[str], expected_sha256: str) -> None:
    seal_path = _contained(root, root / "read_only_seal.json")
    if seal_path.is_symlink() or not seal_path.is_file():
        raise RecoveryError("restore_not_physically_read_only", "read-only seal is absent")
    expected = canonical_json_bytes(_read_only_seal_payload(root, relative_files))
    if seal_path.read_bytes() != expected or _digest(expected) != expected_sha256:
        raise RecoveryError("restore_not_physically_read_only", "read-only seal binding changed")
    for relative in (*tuple(relative_files), "read_only_seal.json"):
        path = _contained(root, root / relative)
        if stat.S_IMODE(path.stat().st_mode) & stat.S_IWUSR:
            raise RecoveryError("restore_not_physically_read_only", f"restored file is writable: {relative}")
    if os.name != "nt":
        directories = (root, *(item for item in root.rglob("*") if item.is_dir()))
        if any(stat.S_IMODE(path.stat().st_mode) & stat.S_IWUSR for path in directories):
            raise RecoveryError("restore_not_physically_read_only", "restored directory is writable")
    else:
        _verify_windows_write_denied(root)


def _fsync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _remove_tree(
    path: Path,
    *,
    owned_parent: Path,
    ignore_errors: bool = False,
) -> None:
    """Remove one plain direct child of an explicitly named task-owned parent."""

    target = Path(os.path.abspath(path))
    parent = Path(os.path.abspath(owned_parent))
    if _is_reparse_point(parent) or not parent.is_dir():
        raise RecoveryError(
            "recovery_cleanup_unsafe",
            f"cleanup parent is not a plain directory: {owned_parent}",
        )
    try:
        same_parent = os.path.samefile(target.parent, parent)
    except OSError as exc:
        raise RecoveryError(
            "recovery_cleanup_unsafe",
            "cleanup parent identity could not be verified",
        ) from exc
    if not same_parent:
        raise RecoveryError(
            "recovery_cleanup_unsafe",
            "cleanup target must be a direct child of the task-owned parent",
        )
    if _is_reparse_point(target):
        raise RecoveryError(
            "recovery_cleanup_unsafe",
            f"cleanup target is a reparse point: {path}",
        )
    if not target.exists():
        return
    _assert_plain_tree(target, code="recovery_cleanup_unsafe")

    try:
        if os.name == "nt":
            _remove_windows_write_deny(target, recursive=True)
        entries = tuple(target.rglob("*"))
        directories = (target, *(item for item in entries if item.is_dir()))
        files = tuple(item for item in entries if item.is_file())
        for item in (*directories, *files):
            if _is_reparse_point(item):
                raise RecoveryError(
                    "recovery_cleanup_unsafe",
                    f"cleanup tree changed to a reparse point: {item}",
                )
            mode = stat.S_IMODE(item.stat().st_mode) | stat.S_IWUSR
            if item.is_dir():
                mode |= stat.S_IRUSR | stat.S_IXUSR
            os.chmod(item, mode)
        # Python 3.12 rmtree retains fd-relative symlink-attack resistance where
        # the platform exposes it.  The explicit boundary/plain-tree preflight
        # guards other platforms.  Preconditioning avoids an unsafe generic
        # retry callback while handling POSIX 0555 directories and Windows
        # read-only files produced by the recovery seal.
        shutil.rmtree(target)
    except Exception:
        if target.exists():
            # Permission changes are disposal-only.  If disposal aborts, put
            # every still-plain residue back behind the recovery protection.
            # A reparse point introduced during cleanup is a security failure
            # and is never hidden by ignore_errors.
            _assert_plain_tree(target, code="recovery_cleanup_unsafe")
            _force_owner_read_only_tree(target)
        if ignore_errors:
            return
        raise


def _sqlite_integrity(path: Path) -> None:
    try:
        connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try:
            result = connection.execute("PRAGMA integrity_check").fetchone()
            foreign_key_failures = connection.execute("PRAGMA foreign_key_check").fetchall()
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise RecoveryError("backup_sqlite_invalid", f"SQLite verification failed: {exc}") from exc
    if not result or result[0] != "ok" or foreign_key_failures:
        raise RecoveryError("backup_sqlite_invalid", "SQLite integrity or foreign keys failed")


def _store_mode_binding_from_metadata(
    metadata: Any,
    *,
    schema_version: int,
) -> tuple[str, int]:
    """Read the integrity-bearing mode pair without inventing Card-11 state.

    Schema targets before migration 4 predate both columns and have exactly one
    legal historical interpretation.  Current images must persist both values;
    a partial or missing current binding is corruption, not a defaulting case.
    """

    keys = set(metadata.keys())
    mode_present = "operating_mode" in keys
    version_present = "root_digest_version" in keys
    if schema_version < _CARD11_MODE_SCHEMA_VERSION:
        if mode_present or version_present:
            raise RecoveryError(
                "backup_store_binding_invalid",
                "historical schema unexpectedly carries Card-11 mode columns",
            )
        return ("inactive_foundation", 1)
    if not mode_present or not version_present:
        raise RecoveryError(
            "backup_store_binding_invalid",
            "current schema lacks its explicit operating-mode binding",
        )
    return (str(metadata["operating_mode"]), int(metadata["root_digest_version"]))


def _verify_sqlite_store_binding(
    path: Path,
    expected: StoreBinding,
    canonical: CanonicalBinding,
) -> None:
    """Bind manifest store metadata to the exported SQLite image itself."""

    revision_tables = (
        "mission_revision",
        "branch_revision",
        "strategy_revision",
        "context_revision",
        "session_revision",
        "candidate_revision",
    )
    try:
        connection = open_snapshot_connection(path)
        try:
            schema_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            migration_history = _migration_history(connection)
            migration_digest = _history_set_digest(migration_history)
            migration_history_sha256 = _digest(
                canonical_json_bytes([item.to_payload() for item in migration_history])
            )
            object_digest = schema_object_digest(connection)
            metadata = connection.execute(
                "SELECT * FROM workspace_metadata WHERE singleton = 1"
            ).fetchone()
            if metadata is None:
                raise RecoveryError(
                    "backup_store_binding_invalid",
                    "exported SQLite image lacks workspace metadata",
                )
            high_watermark = int(
                connection.execute(
                    "SELECT COALESCE(MAX(epoch), 0) FROM writer_epoch"
                ).fetchone()[0]
            )
            revision_count = sum(
                int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                for table in revision_tables
            )
            command_count = int(
                connection.execute("SELECT COUNT(*) FROM command_result").fetchone()[0]
            )
            journal_count = int(
                connection.execute("SELECT COUNT(*) FROM transition_journal").fetchone()[0]
            )
        finally:
            connection.close()
    except RecoveryError:
        raise
    except Exception as exc:
        raise RecoveryError(
            "backup_store_binding_invalid",
            f"unable to verify exported WorkspaceStore binding: {exc}",
        ) from exc
    current_epoch = (
        int(metadata["current_writer_epoch"])
        if metadata["current_writer_epoch"] is not None
        else None
    )
    if schema_version != int(metadata["schema_version"]):
        raise RecoveryError(
            "backup_store_binding_invalid",
            "exported SQLite user_version differs from workspace metadata",
        )
    operating_mode, root_digest_version = _store_mode_binding_from_metadata(
        metadata,
        schema_version=schema_version,
    )
    actual = (
        str(metadata["project_id"]),
        str(metadata["root_identity"]),
        str(metadata["application_version"]),
        int(metadata["schema_version"]),
        operating_mode,
        root_digest_version,
        migration_digest,
        migration_history,
        migration_history_sha256,
        object_digest,
        str(metadata["canonical_authority_digest"]),
        current_epoch,
        high_watermark,
        str(metadata["lifecycle"]),
        int(metadata["current_project_commit"]),
        str(metadata["current_root_digest"]),
        (
            str(metadata["transition_head_digest"])
            if metadata["transition_head_digest"] is not None
            else None
        ),
    )
    declared = (
        expected.project_id,
        expected.root_identity,
        expected.application_version,
        expected.schema_version,
        expected.operating_mode,
        expected.root_digest_version,
        expected.migration_digest,
        expected.migration_history,
        expected.migration_history_sha256,
        expected.schema_object_digest,
        expected.canonical_authority_digest,
        expected.current_writer_epoch,
        expected.writer_epoch_high_watermark,
        expected.writer_lifecycle,
        expected.project_commit_id,
        expected.project_root_digest,
        expected.transition_head,
    )
    if actual != declared:
        raise RecoveryError(
            "backup_store_binding_invalid",
            "backup manifest store binding differs from exported SQLite metadata",
        )
    if _digest(str(metadata["canonical_authority_json"]).encode("utf-8")) != str(
        metadata["canonical_authority_digest"]
    ):
        raise RecoveryError(
            "backup_store_binding_invalid",
            "exported canonical-authority binding digest is corrupt",
        )
    try:
        authority = loads_strict_json_object(str(metadata["canonical_authority_json"]))
        persisted_canonical = CanonicalBinding(
            path=str(authority["canonical_state_path"]),
            sha256=str(authority["canonical_state_sha256"]),
            source_commit=str(authority["source_commit"]),
            validation_contract_sha256=str(authority["validation_contract_sha256"]),
            authority_vector=authority,
        )
    except Exception as exc:
        raise RecoveryError(
            "backup_store_binding_invalid",
            f"exported canonical authority vector is invalid: {exc}",
        ) from exc
    if persisted_canonical != canonical:
        raise RecoveryError(
            "backup_store_binding_invalid",
            "backup canonical binding differs from exported WorkspaceStore authority",
        )
    integrity_payload = {
        "project_id": str(metadata["project_id"]),
        "schema_version": int(metadata["schema_version"]),
        "current_writer_epoch": current_epoch,
        "current_project_commit": int(metadata["current_project_commit"]),
        "current_root_digest": str(metadata["current_root_digest"]),
        "transition_head_digest": (
            str(metadata["transition_head_digest"])
            if metadata["transition_head_digest"] is not None
            else None
        ),
        "revision_count": revision_count,
        "command_count": command_count,
        "journal_count": journal_count,
    }
    if _digest(canonical_json_bytes(integrity_payload)) != expected.integrity_report_sha256:
        raise RecoveryError(
            "backup_store_binding_invalid",
            "backup manifest integrity report does not describe the exported SQLite image",
        )


def _write_exclusive(path: Path, raw: bytes, *, read_only: bool = False) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    if read_only:
        os.chmod(path, stat.S_IREAD if os.name == "nt" else 0o444)


def _copy_verified(
    source: Path,
    target: Path,
    expected_digest: str,
    expected_length: int,
    *,
    read_only: bool = False,
) -> None:
    if source.is_symlink() or not source.is_file():
        raise RecoveryError("backup_copy_source_invalid", f"copy source is not a regular file: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    digest = hashlib.sha256()
    length = 0
    try:
        with source.open("rb") as input_stream, os.fdopen(descriptor, "wb") as output:
            while True:
                chunk = input_stream.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                length += len(chunk)
                output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
    except Exception:
        target.unlink(missing_ok=True)
        raise
    if length != expected_length or digest.hexdigest() != expected_digest:
        target.unlink(missing_ok=True)
        raise RecoveryError("backup_copy_mismatch", f"copied bytes differ for {source}")
    if read_only:
        os.chmod(target, stat.S_IREAD if os.name == "nt" else 0o444)


def _git_head(repo_root: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
        check=False,
        capture_output=True,
        text=True,
    )
    value = result.stdout.strip().lower()
    if result.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40,64}", value):
        raise RecoveryError("canonical_source_commit_unavailable", "unable to verify repository HEAD")
    return value


@dataclass(frozen=True)
class CanonicalBinding:
    path: str
    sha256: str
    source_commit: str
    validation_contract_sha256: str
    authority_vector: Mapping[str, Any]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.path, str)
            or not self.path
            or "\\" in self.path
            or Path(self.path).is_absolute()
            or ".." in Path(self.path).parts
            or Path(self.path).parts[0].endswith(":")
        ):
            raise ValueError("canonical binding path must be a logical relative path")
        _require_digest(self.sha256, "canonical sha256")
        _require_digest(self.validation_contract_sha256, "validation contract sha256")
        if not re.fullmatch(r"[0-9a-f]{40,64}", self.source_commit):
            raise ValueError("canonical binding requires an exact source commit")
        authority = dict(self.authority_vector)
        required = {
            "canonical_state_path": self.path,
            "canonical_state_sha256": self.sha256,
            "source_commit": self.source_commit,
            "validation_contract_sha256": self.validation_contract_sha256,
        }
        if any(authority.get(key) != value for key, value in required.items()):
            raise ValueError("canonical authority vector differs from its exact source fields")
        object.__setattr__(self, "authority_vector", MappingProxyType(authority))

    def to_payload(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "sha256": self.sha256,
            "source_commit": self.source_commit,
            "validation_contract_sha256": self.validation_contract_sha256,
            "authority_vector": dict(self.authority_vector),
        }

    def authority_payload(self) -> dict[str, Any]:
        return dict(self.authority_vector)


@dataclass(frozen=True)
class StoreBinding:
    project_id: str
    root_identity: str
    application_version: str
    schema_version: int
    operating_mode: str
    root_digest_version: int
    migration_digest: str
    migration_history: tuple[AppliedMigrationBinding, ...]
    migration_history_sha256: str
    schema_object_digest: str
    canonical_authority_digest: str
    current_writer_epoch: int | None
    writer_epoch_high_watermark: int
    writer_lifecycle: str
    project_commit_id: int
    project_root_digest: str
    transition_head: str | None
    integrity_report_sha256: str

    def __post_init__(self) -> None:
        if (
            not self.project_id
            or not self.application_version
            or not self.writer_lifecycle
            or not self.operating_mode
        ):
            raise ValueError("store binding text fields are required")
        _require_digest(self.root_identity, "root identity")
        _require_digest(self.project_root_digest, "project root digest")
        _require_digest(self.integrity_report_sha256, "integrity report digest")
        _require_digest(self.migration_digest, "migration digest")
        _require_digest(self.migration_history_sha256, "migration-history digest")
        _require_digest(self.schema_object_digest, "schema-object digest")
        _require_digest(self.canonical_authority_digest, "canonical-authority digest")
        if self.transition_head is not None:
            _require_digest(self.transition_head, "transition head")
        counters = (
            self.schema_version,
            self.root_digest_version,
            self.writer_epoch_high_watermark,
            self.project_commit_id,
        )
        if any(isinstance(value, bool) or not isinstance(value, int) for value in counters):
            raise ValueError("store schema and project commit must be integers")
        if (
            self.schema_version < 1
            or self.root_digest_version < 1
            or self.writer_epoch_high_watermark < 0
            or self.project_commit_id < 0
        ):
            raise ValueError("store schema and project commit are out of range")
        if (self.operating_mode, self.root_digest_version) not in {
            ("inactive_foundation", 1),
            ("pre_cutover_observer", 2),
            ("mission_runtime", 3),
        }:
            raise ValueError(
                "store operating mode and root-digest version are not an authorized pair"
            )
        expected_versions = tuple(range(1, self.schema_version + 1))
        if tuple(item.version for item in self.migration_history) != expected_versions:
            raise ValueError("migration history must be contiguous through schema_version")
        if _digest(
            canonical_json_bytes([item.to_payload() for item in self.migration_history])
        ) != self.migration_history_sha256:
            raise ValueError("migration-history digest does not bind the applied rows")
        if self.current_writer_epoch is not None and (
            isinstance(self.current_writer_epoch, bool) or self.current_writer_epoch < 1
        ):
            raise ValueError("current writer epoch must be positive or absent")
        if (
            self.current_writer_epoch is not None
            and self.current_writer_epoch > self.writer_epoch_high_watermark
        ):
            raise ValueError("current writer epoch cannot exceed its high-watermark")

    def to_payload(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "root_identity": self.root_identity,
            "application_version": self.application_version,
            "schema_version": self.schema_version,
            "operating_mode": self.operating_mode,
            "root_digest_version": self.root_digest_version,
            "migration_digest": self.migration_digest,
            "migration_history": [item.to_payload() for item in self.migration_history],
            "migration_history_sha256": self.migration_history_sha256,
            "schema_object_digest": self.schema_object_digest,
            "canonical_authority_digest": self.canonical_authority_digest,
            "current_writer_epoch": self.current_writer_epoch,
            "writer_epoch_high_watermark": self.writer_epoch_high_watermark,
            "writer_lifecycle": self.writer_lifecycle,
            "project_commit_id": self.project_commit_id,
            "project_root_digest": self.project_root_digest,
            "transition_head": self.transition_head,
            "integrity_report_sha256": self.integrity_report_sha256,
        }


@dataclass(frozen=True)
class RestoreTestRecord:
    verification_id: str
    verified_at: str
    sqlite_integrity: str
    evidence_count: int
    restored_root_sha256: str
    deletion_fence_sha256: str
    read_only_seal_sha256: str
    status: str
    receipt_sha256: str

    def body_payload(self) -> dict[str, Any]:
        return {
            "verification_id": self.verification_id,
            "verified_at": self.verified_at,
            "sqlite_integrity": self.sqlite_integrity,
            "evidence_count": self.evidence_count,
            "restored_root_sha256": self.restored_root_sha256,
            "deletion_fence_sha256": self.deletion_fence_sha256,
            "read_only_seal_sha256": self.read_only_seal_sha256,
            "status": self.status,
        }

    def to_payload(self) -> dict[str, Any]:
        return {**self.body_payload(), "receipt_sha256": self.receipt_sha256}


@dataclass(frozen=True)
class BackupManifest:
    backup_id: str
    created_at: str
    store: StoreBinding
    canonical: CanonicalBinding
    closure: ClosureManifest
    sqlite_relative_path: str
    sqlite_sha256: str
    sqlite_length: int
    evidence_inventory: tuple[BlobRecord, ...]
    evidence_root_sha256: str
    evidence_metadata_sha256: str
    deletion_directives: tuple[DeletionDirective, ...]
    tombstones: tuple[EvidenceTombstone, ...]
    integrity_result: str
    restore_test: RestoreTestRecord
    complete: bool
    manifest_sha256: str
    canonical_effect: str = "none"

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "evidence_inventory",
            tuple(sorted(self.evidence_inventory, key=lambda item: item.sha256)),
        )
        object.__setattr__(
            self,
            "deletion_directives",
            tuple(sorted(self.deletion_directives, key=lambda item: item.directive_id)),
        )
        object.__setattr__(
            self,
            "tombstones",
            tuple(sorted(self.tombstones, key=lambda item: item.tombstone_id)),
        )

    def body_payload(self) -> dict[str, Any]:
        return {
            "backup_id": self.backup_id,
            "created_at": self.created_at,
            "store": self.store.to_payload(),
            "canonical": self.canonical.to_payload(),
            "closure": self.closure.to_payload(),
            "sqlite_relative_path": self.sqlite_relative_path,
            "sqlite_sha256": self.sqlite_sha256,
            "sqlite_length": self.sqlite_length,
            "evidence_inventory": [item.to_payload() for item in self.evidence_inventory],
            "evidence_root_sha256": self.evidence_root_sha256,
            "evidence_metadata_sha256": self.evidence_metadata_sha256,
            "deletion_directives": [item.to_payload() for item in self.deletion_directives],
            "tombstones": [item.to_payload() for item in self.tombstones],
            "integrity_result": self.integrity_result,
            "restore_test": self.restore_test.to_payload(),
            "complete": self.complete,
            "canonical_effect": "none",
        }

    def to_payload(self) -> dict[str, Any]:
        return {**self.body_payload(), "manifest_sha256": self.manifest_sha256}

    @property
    def takeover_classification(self) -> str:
        """Classify recovery use without changing the sealed manifest bytes.

        An online backup taken while a writer epoch is active is a valid,
        restore-tested inspection snapshot.  It is not a takeover generation:
        the later fence proving that writer dead cannot already belong to this
        backup's immutable Evidence closure.  A quiesced/offline generation is
        therefore required before the existing persisted-fence takeover path
        can be used.
        """

        if self.store.operating_mode == "pre_cutover_observer":
            return "inspection_only_card11_observer"
        if (
            self.store.current_writer_epoch is not None
            or self.store.writer_lifecycle == RecoveryLifecycle.ACTIVE.value
        ):
            return "inspection_only_active_writer"
        return "takeover_candidate_requires_persisted_fence"


@dataclass(frozen=True)
class BackupSet:
    path: Path
    manifest: BackupManifest


@dataclass(frozen=True)
class RecoveryState:
    lifecycle: RecoveryLifecycle
    previous_lifecycle: RecoveryLifecycle
    writer_epoch: int | None
    clean_shutdown_observed: bool
    mission_auto_resume: bool = False
    reason: str = "startup_reconciliation_required"


@dataclass(frozen=True)
class ExternalReconciliation:
    unresolved_attempt_ids: tuple[str, ...] = ()
    unknown_effect_attempt_ids: tuple[str, ...] = ()
    late_result_ids: tuple[str, ...] = ()
    unsettled_reservation_ids: tuple[str, ...] = ()
    persisted_state_sha256: str = "0" * 64

    def __post_init__(self) -> None:
        for name in (
            "unresolved_attempt_ids",
            "unknown_effect_attempt_ids",
            "late_result_ids",
            "unsettled_reservation_ids",
        ):
            values = tuple(sorted(set(getattr(self, name))))
            if any(not isinstance(value, str) or not value for value in values):
                raise ValueError(f"{name} requires non-empty persisted IDs")
            object.__setattr__(self, name, values)
        _require_digest(self.persisted_state_sha256, "reconciliation state digest")

    @property
    def blocks_takeover(self) -> bool:
        return bool(
            self.unresolved_attempt_ids
            or self.unknown_effect_attempt_ids
            or self.unsettled_reservation_ids
        )

    def to_payload(self) -> dict[str, Any]:
        return {
            "unresolved_attempt_ids": list(self.unresolved_attempt_ids),
            "unknown_effect_attempt_ids": list(self.unknown_effect_attempt_ids),
            "late_result_ids": list(self.late_result_ids),
            "unsettled_reservation_ids": list(self.unsettled_reservation_ids),
            "persisted_state_sha256": self.persisted_state_sha256,
            "blocks_takeover": self.blocks_takeover,
        }


@dataclass(frozen=True)
class RestoreVerification:
    restored_root_sha256: str
    deletion_fence_sha256: str
    read_only_seal_sha256: str
    sqlite_integrity: str
    evidence_count: int
    verified_at: str


@dataclass(frozen=True)
class RestoredWorkspace:
    root: Path
    backup: BackupSet
    lifecycle: RecoveryLifecycle
    reconciliation: ExternalReconciliation
    verification: RestoreVerification
    selected_live_root: bool = False
    mission_auto_resume: bool = False


@dataclass(frozen=True)
class WriterFenceProof:
    evidence_id: str
    evidence_revision: int
    evidence_payload_sha256: str

    def __post_init__(self) -> None:
        if not self.evidence_id or self.evidence_revision < 1:
            raise ValueError("writer-fence proof requires an exact persisted Evidence revision")
        _require_digest(self.evidence_payload_sha256, "writer-fence Evidence payload")


@dataclass(frozen=True)
class TakeoverPlan:
    restored_root: Path
    source_root_identity: str
    target_root_identity: str
    backup_manifest_sha256: str
    canonical: CanonicalBinding
    prior_epoch: int | None
    prior_owner: str | None
    proposed_epoch: int
    lifecycle: RecoveryLifecycle
    fence_evidence_sha256: str
    fence_evidence_id: str
    fence_evidence_revision: int
    restored_root_sha256: str
    read_only_seal_sha256: str
    reconciliation: ExternalReconciliation
    mission_auto_resume: bool = False
    canonical_effect: str = "none"
    _issuer_token: object = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        _require_digest(self.source_root_identity, "takeover source-root identity")
        _require_digest(self.target_root_identity, "takeover target-root identity")
        _require_digest(self.backup_manifest_sha256, "takeover backup manifest")
        _require_digest(self.fence_evidence_sha256, "takeover fence evidence")
        _require_digest(self.read_only_seal_sha256, "takeover read-only seal")
        _require_digest(self.restored_root_sha256, "takeover restored-root digest")
        if not self.fence_evidence_id or self.fence_evidence_revision < 1:
            raise ValueError("takeover requires exact fence Evidence identity")
        if self.lifecycle is not RecoveryLifecycle.TAKEOVER_PENDING:
            raise ValueError("takeover plans must remain pending")
        expected_epoch = (self.prior_epoch or 0) + 1
        if self.proposed_epoch != expected_epoch:
            raise ValueError("takeover proposed epoch must follow the fenced high-watermark")
        if self.mission_auto_resume or self.canonical_effect != "none":
            raise ValueError("takeover plans cannot resume Missions or affect canonical truth")
        if self._issuer_token is not _RECOVERY_ISSUER_TOKEN:
            raise ValueError("takeover plans are issued only by verified recovery preparation")
        expected_seal = hmac.new(
            _RECOVERY_ISSUER_SECRET,
            canonical_json_bytes(self.to_payload()),
            hashlib.sha256,
        ).hexdigest()
        if self._issuer_seal and not hmac.compare_digest(self._issuer_seal, expected_seal):
            raise ValueError("takeover plan issuer binding is stale")
        object.__setattr__(self, "_issuer_seal", expected_seal)

    def verify_issued(self) -> None:
        expected_seal = hmac.new(
            _RECOVERY_ISSUER_SECRET,
            canonical_json_bytes(self.to_payload()),
            hashlib.sha256,
        ).hexdigest()
        if (
            self._issuer_token is not _RECOVERY_ISSUER_TOKEN
            or not hmac.compare_digest(self._issuer_seal, expected_seal)
        ):
            raise RecoveryError(
                "takeover_plan_unissued",
                "takeover plan was not issued by verified recovery preparation",
            )

    def to_payload(self) -> dict[str, Any]:
        return {
            "source_root_identity": self.source_root_identity,
            "target_root_identity": self.target_root_identity,
            "backup_manifest_sha256": self.backup_manifest_sha256,
            "canonical": self.canonical.to_payload(),
            "prior_epoch": self.prior_epoch,
            "prior_owner": self.prior_owner,
            "proposed_epoch": self.proposed_epoch,
            "lifecycle": self.lifecycle.value,
            "fence_evidence_sha256": self.fence_evidence_sha256,
            "fence_evidence_id": self.fence_evidence_id,
            "fence_evidence_revision": self.fence_evidence_revision,
            "restored_root_sha256": self.restored_root_sha256,
            "read_only_seal_sha256": self.read_only_seal_sha256,
            "reconciliation": self.reconciliation.to_payload(),
            "mission_auto_resume": self.mission_auto_resume,
            "canonical_effect": self.canonical_effect,
        }



@dataclass(frozen=True)
class TakeoverPermit:
    plan: TakeoverPlan
    command_id: str
    actor: str
    explicit: bool
    canonical_freshness_sha256: str
    canonical_authority_root: Path
    proposed_lifecycle: RecoveryLifecycle = RecoveryLifecycle.ACTIVE
    requires_writer_transaction: bool = True
    mission_auto_resume: bool = False
    canonical_effect: str = "none"
    _issuer_token: object = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        self.plan.verify_issued()
        if (
            not self.command_id
            or not self.actor
            or not self.explicit
            or self.proposed_lifecycle is not RecoveryLifecycle.ACTIVE
            or not self.requires_writer_transaction
            or self.mission_auto_resume
            or self.canonical_effect != "none"
        ):
            raise ValueError("takeover permit is not an explicit proof-neutral activation permit")
        _require_digest(self.canonical_freshness_sha256, "takeover canonical freshness")
        authority_root = Path(self.canonical_authority_root).resolve(strict=True)
        if not authority_root.is_dir():
            raise ValueError("takeover canonical authority root must be a directory")
        object.__setattr__(self, "canonical_authority_root", authority_root)
        if self._issuer_token is not _RECOVERY_ISSUER_TOKEN:
            raise ValueError("takeover permits are issued only by explicit recovery confirmation")
        expected_seal = hmac.new(
            _RECOVERY_ISSUER_SECRET,
            canonical_json_bytes(self.to_payload()),
            hashlib.sha256,
        ).hexdigest()
        if self._issuer_seal and not hmac.compare_digest(self._issuer_seal, expected_seal):
            raise ValueError("takeover permit issuer binding is stale")
        object.__setattr__(self, "_issuer_seal", expected_seal)

    def verify_issued(self) -> None:
        self.plan.verify_issued()
        expected_seal = hmac.new(
            _RECOVERY_ISSUER_SECRET,
            canonical_json_bytes(self.to_payload()),
            hashlib.sha256,
        ).hexdigest()
        if (
            self._issuer_token is not _RECOVERY_ISSUER_TOKEN
            or not hmac.compare_digest(self._issuer_seal, expected_seal)
        ):
            raise RecoveryError(
                "takeover_permit_unissued",
                "takeover permit was not issued by explicit recovery confirmation",
            )

    def to_payload(self) -> dict[str, Any]:
        return {
            "plan": self.plan.to_payload(),
            "command_id": self.command_id,
            "actor": self.actor,
            "explicit": self.explicit,
            "canonical_freshness_sha256": self.canonical_freshness_sha256,
            "canonical_authority_root": str(self.canonical_authority_root),
            "proposed_lifecycle": self.proposed_lifecycle.value,
            "requires_writer_transaction": self.requires_writer_transaction,
            "mission_auto_resume": self.mission_auto_resume,
            "canonical_effect": self.canonical_effect,
        }



@dataclass(frozen=True)
class OfflineMigrationPlan:
    current_schema_version: int
    target_schema_version: int
    verified_backup_manifest_sha256: str
    applied_history_sha256: str
    pending_migrations: tuple[tuple[int, str, str], ...]
    lifecycle: RecoveryLifecycle
    automatic: bool = False
    downgrade: bool = False


@dataclass(frozen=True)
class _PersistedBackupEvidence:
    closure: ClosureManifest
    blobs: Mapping[str, BlobRecord]
    deletion_directives: tuple[DeletionDirective, ...]
    tombstones: tuple[EvidenceTombstone, ...]
    metadata_sha256: str


def begin_recovery(
    observed_lifecycle: RecoveryLifecycle | str,
    *,
    writer_epoch: int | None,
    clean_shutdown_observed: bool,
) -> RecoveryState:
    observed = RecoveryLifecycle(observed_lifecycle)
    if writer_epoch is not None and writer_epoch < 1:
        raise ValueError("writer_epoch must be positive or absent")
    reason = (
        "clean_offline_verification_required"
        if observed is RecoveryLifecycle.OFFLINE and clean_shutdown_observed
        else "unclean_or_nonterminal_writer_requires_reconciliation"
    )
    return RecoveryState(
        lifecycle=RecoveryLifecycle.RECOVERING,
        previous_lifecycle=observed,
        writer_epoch=writer_epoch,
        clean_shutdown_observed=clean_shutdown_observed,
        reason=reason,
    )


def transition_recovery(
    state: RecoveryState,
    target: RecoveryLifecycle | str,
    *,
    reason: str,
) -> RecoveryState:
    target_state = RecoveryLifecycle(target)
    if target_state not in ALLOWED_TRANSITIONS[state.lifecycle]:
        raise RecoveryError(
            "invalid_recovery_transition",
            f"{state.lifecycle.value} cannot transition to {target_state.value}",
        )
    return RecoveryState(
        lifecycle=target_state,
        previous_lifecycle=state.lifecycle,
        writer_epoch=state.writer_epoch,
        clean_shutdown_observed=state.clean_shutdown_observed,
        reason=reason,
    )


def _canonical_binding_from_metadata(metadata: Mapping[str, Any]) -> CanonicalBinding:
    try:
        authority = loads_strict_json_object(str(metadata["canonical_authority_json"]))
        binding = CanonicalBinding(
            path=str(authority["canonical_state_path"]),
            sha256=str(authority["canonical_state_sha256"]),
            source_commit=str(authority["source_commit"]),
            validation_contract_sha256=str(authority["validation_contract_sha256"]),
            authority_vector=authority,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise RecoveryError(
            "workspace_canonical_binding_invalid",
            f"WorkspaceStore lacks an exact canonical authority vector: {exc}",
        ) from exc
    if str(metadata["canonical_authority_digest"]) != _digest(
        canonical_json_bytes(authority)
    ):
        raise RecoveryError("workspace_canonical_binding_invalid", "stored authority digest mismatch")
    return binding


def _canonical_binding_from_store(store: WorkspaceStore) -> CanonicalBinding:
    return _canonical_binding_from_metadata(store.read_metadata())


def _canonical_binding_from_database(database: Path) -> CanonicalBinding:
    connection = open_snapshot_connection(database)
    try:
        metadata = connection.execute(
            "SELECT * FROM workspace_metadata WHERE singleton = 1"
        ).fetchone()
        if metadata is None:
            raise RecoveryError(
                "workspace_canonical_binding_invalid",
                "copied WorkspaceStore metadata is absent",
            )
        return _canonical_binding_from_metadata(metadata)
    finally:
        connection.close()


def verify_live_canonical_binding(binding: CanonicalBinding, repo_root: Path | str) -> str:
    root = Path(repo_root).resolve()
    if binding.path != CANONICAL_STATE_REPO_PATH:
        raise RecoveryError("canonical_source_not_authoritative", "binding is not the RH canonical path")
    canonical_path = _contained(root, root / binding.path)
    if canonical_path.is_symlink() or not canonical_path.is_file():
        raise RecoveryError("canonical_source_not_authoritative", "canonical source is unavailable")
    actual_sha256, _ = _sha256_file(canonical_path)
    if actual_sha256 != binding.sha256:
        raise RecoveryError("canonical_binding_stale", "canonical bytes changed")
    actual_contract = validation_contract_digest(root)
    if actual_contract != binding.validation_contract_sha256:
        raise RecoveryError("canonical_binding_stale", "validation-contract bytes changed")
    if _git_head(root) != binding.source_commit:
        raise RecoveryError("canonical_binding_stale", "repository source commit changed")
    return _digest(canonical_json_bytes(binding.to_payload()))


def _json_value(raw: Any, label: str) -> Any:
    if not isinstance(raw, str):
        raise RecoveryError("persisted_evidence_invalid", f"{label} is not canonical JSON text")
    try:
        return loads_strict_json_bytes(raw.encode("utf-8"))
    except Exception as exc:
        raise RecoveryError("persisted_evidence_invalid", f"{label} is invalid: {exc}") from exc


def _migration_history(connection: sqlite3.Connection) -> tuple[AppliedMigrationBinding, ...]:
    rows = tuple(connection.execute("SELECT * FROM schema_migration ORDER BY version"))
    try:
        history = tuple(
            AppliedMigrationBinding(
                version=int(row["version"]),
                name=str(row["name"]),
                digest_sha256=str(row["digest_sha256"]),
                applied_at=str(row["applied_at"]),
            )
            for row in rows
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise RecoveryError("migration_history_invalid", f"invalid applied migration row: {exc}") from exc
    if tuple(item.version for item in history) != tuple(range(1, len(history) + 1)):
        raise RecoveryError("migration_history_invalid", "applied migration versions are not contiguous")
    return history


def _history_set_digest(history: Sequence[AppliedMigrationBinding]) -> str:
    return _digest(
        canonical_json_bytes(
            [
                {
                    "version": item.version,
                    "name": item.name,
                    "sha256": item.digest_sha256,
                }
                for item in history
            ]
        )
    )


def _normalized_row(
    table: str,
    row: sqlite3.Row,
    *,
    json_columns: Iterable[str] = (),
) -> dict[str, Any]:
    json_names = set(json_columns)
    return {
        "table": table,
        "values": {
            key: _json_value(row[key], f"{table}.{key}") if key in json_names else row[key]
            for key in row.keys()
        },
    }


def _persisted_provenance_digest(row: sqlite3.Row) -> str:
    payload = {
        "provenance_id": str(row["provenance_id"]),
        "evidence_id": str(row["evidence_id"]),
        "evidence_revision": int(row["evidence_revision"]),
        "origin": _json_value(row["origin_json"], "provenance.origin"),
        "activity": _json_value(row["activity_json"], "provenance.activity"),
        "agent": _json_value(row["agent_json"], "provenance.agent"),
        "tool": _json_value(row["tool_json"], "provenance.tool"),
        "input": _json_value(row["input_json"], "provenance.input"),
        "transformation": _json_value(
            row["transformation_json"], "provenance.transformation"
        ),
        "custody": _json_value(row["custody_json"], "provenance.custody"),
    }
    return _digest(canonical_json_bytes(payload))


def _persisted_independence_digest(row: sqlite3.Row) -> str:
    payload = {
        "disclosure_id": str(row["disclosure_id"]),
        "evidence_id": str(row["evidence_id"]),
        "evidence_revision": int(row["evidence_revision"]),
        "model": _json_value(row["model_json"], "independence.model"),
        "exposure": _json_value(row["exposure_json"], "independence.exposure"),
        "method": _json_value(row["method_json"], "independence.method"),
        "sources": _json_value(row["sources_json"], "independence.sources"),
        "implementation": _json_value(
            row["implementation_json"], "independence.implementation"
        ),
        "environment": _json_value(row["environment_json"], "independence.environment"),
        "correlation": _json_value(row["correlation_json"], "independence.correlation"),
    }
    return _digest(canonical_json_bytes(payload))


def _closure_from_persisted_row(row: sqlite3.Row) -> ClosureManifest:
    members = _json_value(row["members_json"], "closure.members")
    contract = _json_value(row["contract_json"], "closure.contract")
    if not isinstance(members, list) or not isinstance(contract, Mapping):
        raise RecoveryError("persisted_closure_invalid", "persisted closure shape is invalid")
    expected_contract = {
        "closure_id",
        "root",
        "members",
        "omissions",
        "conflicts",
        "canonical_pre_state",
        "canonical_effect",
        "manifest_sha256",
    }
    if set(contract) != expected_contract or contract["members"] != members:
        raise RecoveryError("persisted_closure_invalid", "persisted closure contract is not closed")
    payload = dict(contract)
    try:
        closure = _closure_from_payload(payload)
    except Exception as exc:
        if isinstance(exc, RecoveryError):
            raise
        raise RecoveryError("persisted_closure_invalid", str(exc)) from exc
    if (
        str(row["closure_id"]) != closure.closure_id
        or str(row["root_kind"]) != closure.root.target_kind
        or str(row["root_digest"]) != closure.manifest_sha256
    ):
        raise RecoveryError("persisted_closure_invalid", "closure root kind is inconsistent")
    if _digest(canonical_json_bytes(closure.body_payload())) != closure.manifest_sha256:
        raise RecoveryError("persisted_closure_invalid", "closure digest is inconsistent")
    return closure


def _directive_from_row(row: sqlite3.Row) -> DeletionDirective:
    authorization = _json_value(row["authorization_json"], "deletion.authorization")
    scope = _json_value(row["exact_scope_json"], "deletion.scope")
    if not isinstance(authorization, Mapping) or set(authorization) != {"authorization_sha256"}:
        raise RecoveryError("persisted_deletion_invalid", "deletion authorization is not closed")
    if not isinstance(scope, Mapping) or set(scope) != {
        "reason",
        "blob_sha256s",
        "evidence_references",
    }:
        raise RecoveryError("persisted_deletion_invalid", "deletion scope is not closed")
    try:
        return DeletionDirective(
            directive_id=str(row["directive_id"]),
            authorization_sha256=str(authorization["authorization_sha256"]),
            reason=str(scope["reason"]),
            blob_sha256s=tuple(str(item) for item in scope["blob_sha256s"]),
            evidence_references=tuple(
                (str(item[0]), int(item[1])) for item in scope["evidence_references"]
            ),
            lifecycle=str(row["lifecycle"]),
        )
    except Exception as exc:
        raise RecoveryError("persisted_deletion_invalid", f"invalid deletion directive: {exc}") from exc


def _tombstone_from_row(row: sqlite3.Row) -> EvidenceTombstone:
    reason = _json_value(row["reason_json"], "tombstone.reason")
    if not isinstance(reason, Mapping) or set(reason) != {"reason_sha256"}:
        raise RecoveryError("persisted_deletion_invalid", "tombstone reason is not closed")
    try:
        return EvidenceTombstone(
            tombstone_id=str(row["tombstone_id"]),
            evidence_id=str(row["evidence_id"]),
            evidence_revision=int(row["evidence_revision"]),
            directive_id=str(row["directive_id"]),
            reason_sha256=str(reason["reason_sha256"]),
        )
    except Exception as exc:
        raise RecoveryError("persisted_deletion_invalid", f"invalid Evidence tombstone: {exc}") from exc


def _load_persisted_backup_evidence(
    database: Path,
    *,
    closure_id: str,
    cas: EvidenceCAS,
) -> _PersistedBackupEvidence:
    """Derive the complete backup Evidence set from one SQLite snapshot."""

    connection = open_snapshot_connection(database)
    try:
        closure_row = connection.execute(
            "SELECT * FROM closure_manifest WHERE closure_id = ?", (closure_id,)
        ).fetchone()
        if closure_row is None:
            raise RecoveryError("persisted_closure_absent", "selected closure is not persisted")
        closure = _closure_from_persisted_row(closure_row)
        member_by_key = {member.key: member for member in closure.members}
        evidence_refs = {
            (member.member_id, int(member.revision))
            for member in closure.members
            if member.kind == "evidence" and member.revision is not None
        }
        normalized_rows: list[dict[str, Any]] = [
            _normalized_row(
                "closure_manifest",
                closure_row,
                json_columns=("members_json", "contract_json"),
            )
        ]

        blobs: dict[str, BlobRecord] = {}
        for digest in closure.blob_sha256s:
            row = connection.execute("SELECT * FROM blob WHERE sha256 = ?", (digest,)).fetchone()
            if row is None:
                raise RecoveryError("persisted_evidence_invalid", f"Blob row is absent: {digest}")
            try:
                record = BlobRecord(
                    sha256=str(row["sha256"]),
                    length=int(row["byte_length"]),
                    media_type=str(row["media_type"]),
                    encoding=(str(row["encoding"]) if row["encoding"] is not None else None),
                    logical_path=str(row["logical_cas_path"]),
                    integrity_state=str(row["integrity_state"]),
                    availability_state=str(row["availability_state"]),
                    quarantine_state=str(row["quarantine_state"]),
                    first_verified_at=(
                        str(row["first_verified_at"])
                        if row["first_verified_at"] is not None
                        else ""
                    ),
                    last_verified_at=(
                        str(row["last_verified_at"])
                        if row["last_verified_at"] is not None
                        else ""
                    ),
                )
            except Exception as exc:
                raise RecoveryError("persisted_evidence_invalid", f"invalid Blob row: {exc}") from exc
            if not record.ordinary_available:
                raise RecoveryError("backup_evidence_unavailable", "closure Blob is not available")
            try:
                cas.verify_record(record)
            except EvidenceStoreError as exc:
                raise RecoveryError("backup_closure_invalid", str(exc)) from exc
            blobs[digest] = record
            normalized_rows.append(_normalized_row("blob", row))

        for evidence_id, revision in sorted(evidence_refs):
            row = connection.execute(
                "SELECT * FROM evidence_item_revision WHERE evidence_id = ? AND revision = ?",
                (evidence_id, revision),
            ).fetchone()
            head = connection.execute(
                "SELECT * FROM evidence_item_head WHERE evidence_id = ?", (evidence_id,)
            ).fetchone()
            member = member_by_key[("evidence", evidence_id, revision)]
            if row is None or str(row["payload_digest"]) != member.payload_sha256:
                raise RecoveryError("persisted_evidence_invalid", "Evidence revision digest mismatch")
            if (
                head is None
                or int(head["revision"]) != revision
                or str(head["payload_digest"]) != member.payload_sha256
            ):
                raise RecoveryError("persisted_evidence_invalid", "Evidence head differs from closure")
            if str(row["canonical_effect"]) != "none":
                raise RecoveryError("persisted_evidence_invalid", "Evidence claims canonical effect")
            if "availability_state" in row.keys() and str(row["availability_state"]) != "verified_available":
                raise RecoveryError("backup_evidence_unavailable", "Evidence revision is not available")
            normalized_rows.append(
                _normalized_row(
                    "evidence_item_revision",
                    row,
                    json_columns=(
                        "subject_json",
                        "exact_scope_json",
                        "limitations_json",
                        "non_inferences_json",
                        "security_json",
                        "retention_json",
                    ),
                )
            )
            bindings = tuple(
                connection.execute(
                    "SELECT * FROM evidence_blob WHERE evidence_id = ? AND evidence_revision = ? "
                    "ORDER BY ordinal",
                    (evidence_id, revision),
                )
            )
            if not bindings:
                raise RecoveryError("persisted_evidence_invalid", "Evidence has no persisted Blob binding")
            bound_digests = {str(item["blob_sha256"]) for item in bindings}
            referenced_digests = {
                reference.target_id
                for reference in member.references
                if reference.relation == "blob"
            }
            if bound_digests != referenced_digests:
                raise RecoveryError("persisted_evidence_invalid", "Evidence Blob bindings differ from closure")
            normalized_rows.extend(_normalized_row("evidence_blob", item) for item in bindings)

            provenance_rows = tuple(
                connection.execute(
                    "SELECT * FROM provenance_event WHERE evidence_id = ? AND evidence_revision = ? "
                    "ORDER BY provenance_id",
                    (evidence_id, revision),
                )
            )
            disclosure_rows = tuple(
                connection.execute(
                    "SELECT * FROM independence_disclosure WHERE evidence_id = ? "
                    "AND evidence_revision = ? ORDER BY disclosure_id",
                    (evidence_id, revision),
                )
            )
            expected_provenance = {
                reference.target_id: member_by_key[reference.key].payload_sha256
                for reference in member.references
                if reference.relation == "provenance"
            }
            expected_disclosures = {
                reference.target_id: member_by_key[reference.key].payload_sha256
                for reference in member.references
                if reference.relation == "independence_disclosure"
            }
            actual_provenance = {
                str(item["provenance_id"]): _persisted_provenance_digest(item)
                for item in provenance_rows
            }
            actual_disclosures = {
                str(item["disclosure_id"]): _persisted_independence_digest(item)
                for item in disclosure_rows
            }
            if actual_provenance != expected_provenance or actual_disclosures != expected_disclosures:
                raise RecoveryError(
                    "persisted_evidence_invalid",
                    "persisted provenance or independence differs from closure",
                )
            normalized_rows.extend(
                _normalized_row(
                    "provenance_event",
                    item,
                    json_columns=(
                        "origin_json",
                        "activity_json",
                        "agent_json",
                        "tool_json",
                        "input_json",
                        "transformation_json",
                        "custody_json",
                    ),
                )
                for item in provenance_rows
            )
            normalized_rows.extend(
                _normalized_row(
                    "independence_disclosure",
                    item,
                    json_columns=(
                        "model_json",
                        "exposure_json",
                        "method_json",
                        "sources_json",
                        "implementation_json",
                        "environment_json",
                        "correlation_json",
                    ),
                )
                for item in disclosure_rows
            )

        relation_rows = tuple(connection.execute("SELECT * FROM evidence_relation ORDER BY relation_id"))
        for row in relation_rows:
            source = (str(row["source_evidence_id"]), int(row["source_revision"]))
            target = (str(row["target_evidence_id"]), int(row["target_revision"]))
            if (source in evidence_refs) != (target in evidence_refs):
                raise RecoveryError(
                    "persisted_evidence_invalid",
                    "closure cuts across a persisted Evidence relation",
                )
            if source in evidence_refs:
                normalized_rows.append(
                    _normalized_row("evidence_relation", row, json_columns=("scope_json",))
                )

        directive_rows = tuple(connection.execute("SELECT * FROM deletion_directive ORDER BY directive_id"))
        tombstone_rows = tuple(connection.execute("SELECT * FROM evidence_tombstone ORDER BY tombstone_id"))
        directives = tuple(_directive_from_row(row) for row in directive_rows)
        tombstones = tuple(_tombstone_from_row(row) for row in tombstone_rows)
        normalized_rows.extend(
            _normalized_row(
                "deletion_directive",
                row,
                json_columns=("authorization_json", "exact_scope_json"),
            )
            for row in directive_rows
        )
        normalized_rows.extend(
            _normalized_row("evidence_tombstone", row, json_columns=("reason_json",))
            for row in tombstone_rows
        )
    finally:
        connection.close()
    try:
        verify_closure_manifest(
            closure,
            blobs=blobs,
            cas=cas,
            deletion_directives=directives,
            tombstones=tombstones,
        )
    except EvidenceStoreError as exc:
        raise RecoveryError("backup_closure_invalid", str(exc)) from exc
    metadata_sha256 = _digest(
        canonical_json_bytes(
            sorted(
                normalized_rows,
                key=lambda item: canonical_json_bytes(item),
            )
        )
    )
    return _PersistedBackupEvidence(
        closure=closure,
        blobs=blobs,
        deletion_directives=directives,
        tombstones=tombstones,
        metadata_sha256=metadata_sha256,
    )


def _derive_external_reconciliation(database: Path) -> ExternalReconciliation:
    connection = open_snapshot_connection(database)
    try:
        attempts = tuple(connection.execute("SELECT * FROM attempt_reference ORDER BY attempt_id"))
        reservations = tuple(
            connection.execute("SELECT * FROM reservation ORDER BY reservation_id")
        )
        settlements = tuple(
            connection.execute("SELECT * FROM session_settlement ORDER BY settlement_id")
        )
        settled_attempt_ids: set[str] = set()
        for settlement in settlements:
            references = _json_value(
                settlement["attempt_references_json"], "session_settlement.attempt_references"
            )
            if not isinstance(references, list) or any(not isinstance(item, str) for item in references):
                raise RecoveryError(
                    "external_reconciliation_invalid",
                    "settlement Attempt references are not a string array",
                )
            settled_attempt_ids.update(references)
        terminal = {"succeeded", "failed", "cancelled"}
        unresolved: list[str] = []
        unknown: list[str] = []
        late: list[str] = []
        for row in attempts:
            attempt_id = str(row["attempt_id"])
            lifecycle = str(row["observed_lifecycle"])
            settlement_state = str(row["settlement_state"])
            unknown_effect = bool(int(row["unknown_effect"]))
            if unknown_effect or lifecycle == "unknown":
                unknown.append(attempt_id)
            if settlement_state == "evidence_only":
                late.append(attempt_id)
            elif lifecycle not in terminal or attempt_id not in settled_attempt_ids:
                unresolved.append(attempt_id)
        unsettled_reservations = [
            str(row["reservation_id"])
            for row in reservations
            if str(row["lifecycle"]) not in {"settled", "released"}
        ]
        persisted_payload = {
            "attempts": [_normalized_row("attempt_reference", row) for row in attempts],
            "reservations": [
                _normalized_row("reservation", row, json_columns=("ceiling_json",))
                for row in reservations
            ],
            "settlements": [
                _normalized_row(
                    "session_settlement",
                    row,
                    json_columns=(
                        "attempt_references_json",
                        "charge_basis_json",
                        "release_conversion_json",
                    ),
                )
                for row in settlements
            ],
        }
    finally:
        connection.close()
    return ExternalReconciliation(
        unresolved_attempt_ids=tuple(unresolved),
        unknown_effect_attempt_ids=tuple(unknown),
        late_result_ids=tuple(late),
        unsettled_reservation_ids=tuple(unsettled_reservations),
        persisted_state_sha256=_digest(canonical_json_bytes(persisted_payload)),
    )


def _store_binding(
    store: WorkspaceStore,
    backup_report: WorkspaceBackupReport,
    backup_database: Path,
) -> StoreBinding:
    connection = open_snapshot_connection(backup_database)
    try:
        integrity = store.verify_integrity(
            _connection_override=connection,
            _allow_sealed_delete=True,
        )
        metadata = connection.execute(
            "SELECT * FROM workspace_metadata WHERE singleton = 1"
        ).fetchone()
        if metadata is None:
            raise RecoveryError("workspace_store_changed", "backup metadata is absent")
        history = _migration_history(connection)
    finally:
        connection.close()
    integrity_payload = {
        "project_id": integrity.project_id,
        "schema_version": integrity.schema_version,
        "current_writer_epoch": integrity.current_writer_epoch,
        "current_project_commit": integrity.current_project_commit,
        "current_root_digest": integrity.current_root_digest,
        "transition_head_digest": integrity.transition_head_digest,
        "revision_count": integrity.revision_count,
        "command_count": integrity.command_count,
        "journal_count": integrity.journal_count,
    }
    history_sha256 = _digest(
        canonical_json_bytes([item.to_payload() for item in history])
    )
    history_set_digest = _history_set_digest(history)
    if history_set_digest != backup_report.migration_digest:
        raise RecoveryError(
            "workspace_store_changed",
            "WorkspaceStore backup report differs from persisted migration history",
        )
    binding = StoreBinding(
        project_id=str(metadata["project_id"]),
        root_identity=str(metadata["root_identity"]),
        application_version=str(metadata["application_version"]),
        schema_version=int(metadata["schema_version"]),
        operating_mode=str(metadata["operating_mode"]),
        root_digest_version=int(metadata["root_digest_version"]),
        migration_digest=history_set_digest,
        migration_history=history,
        migration_history_sha256=history_sha256,
        schema_object_digest=backup_report.schema_object_digest,
        canonical_authority_digest=str(metadata["canonical_authority_digest"]),
        current_writer_epoch=(
            int(metadata["current_writer_epoch"])
            if metadata["current_writer_epoch"] is not None
            else None
        ),
        writer_epoch_high_watermark=backup_report.writer_epoch_high_watermark,
        writer_lifecycle=str(metadata["lifecycle"]),
        project_commit_id=int(metadata["current_project_commit"]),
        project_root_digest=str(metadata["current_root_digest"]),
        transition_head=(
            str(metadata["transition_head_digest"])
            if metadata["transition_head_digest"] is not None
            else None
        ),
        integrity_report_sha256=_digest(canonical_json_bytes(integrity_payload)),
    )
    if binding.project_id != store.project_id:
        raise RecoveryError("workspace_store_changed", "store project identity changed")
    report_binding = (
        backup_report.project_id,
        backup_report.root_identity,
        backup_report.canonical_authority_digest,
        backup_report.current_writer_epoch,
        backup_report.project_commit,
        backup_report.root_digest,
        backup_report.transition_head_digest,
        backup_report.schema_version,
        backup_report.operating_mode,
        backup_report.root_digest_version,
    )
    snapshot_binding = (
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
    )
    if report_binding != snapshot_binding:
        raise RecoveryError(
            "workspace_store_changed",
            "verified backup report and copied WorkspaceStore binding differ",
        )
    return binding


def _deletion_fence_payload(
    directives: Sequence[DeletionDirective],
    tombstones: Sequence[EvidenceTombstone],
) -> dict[str, Any]:
    return {
        "deletion_directives": [
            item.to_payload() for item in sorted(directives, key=lambda value: value.directive_id)
        ],
        "tombstones": [
            item.to_payload() for item in sorted(tombstones, key=lambda value: value.tombstone_id)
        ],
        "effect": "retrieval_fence_only",
        "automatic_byte_deletion": False,
        "canonical_effect": "none",
    }


def _tree_digest(root: Path, relative_files: Iterable[str]) -> str:
    entries: list[dict[str, Any]] = []
    for relative in sorted(relative_files):
        path = _contained(root, root / relative)
        digest, length = _sha256_file(path)
        entries.append({"path": relative, "sha256": digest, "length": length})
    return _digest(canonical_json_bytes(entries))


def _execute_restore_copy(
    *,
    source_root: Path,
    target_root: Path,
    owned_parent: Path,
    sqlite_sha256: str,
    sqlite_length: int,
    inventory: Sequence[BlobRecord],
    directives: Sequence[DeletionDirective],
    tombstones: Sequence[EvidenceTombstone],
) -> RestoreVerification:
    target_root.mkdir(mode=0o700, parents=True, exist_ok=False)
    try:
        _copy_verified(
            source_root / "workspace.sqlite3",
            target_root / "workspace.sqlite3",
            sqlite_sha256,
            sqlite_length,
        )
        relative_files = ["workspace.sqlite3"]
        deleted_blobs = {
            digest
            for directive in directives
            if directive.lifecycle == "active"
            for digest in directive.blob_sha256s
        }
        for record in inventory:
            if record.sha256 in deleted_blobs:
                raise RecoveryError("deletion_fence_violation", "restore source contains deleted blob")
            relative = cas_relative_path(record.sha256)
            _copy_verified(
                source_root / relative,
                _contained(target_root, target_root / relative),
                record.sha256,
                record.length,
                read_only=True,
            )
            relative_files.append(relative)
        fence_raw = canonical_json_bytes(_deletion_fence_payload(directives, tombstones))
        _write_exclusive(target_root / "deletion_fence.json", fence_raw, read_only=True)
        relative_files.append("deletion_fence.json")
        _sqlite_integrity(target_root / "workspace.sqlite3")
        for digest in deleted_blobs:
            if (target_root / cas_relative_path(digest)).exists():
                raise RecoveryError("deletion_fence_violation", "deleted blob reappeared during restore")
        restored_root_sha256 = _tree_digest(target_root, relative_files)
        read_only_seal_sha256 = _seal_restored_tree(target_root, relative_files)
        return RestoreVerification(
            restored_root_sha256=restored_root_sha256,
            deletion_fence_sha256=_digest(fence_raw),
            read_only_seal_sha256=read_only_seal_sha256,
            sqlite_integrity="passed",
            evidence_count=len(inventory),
            verified_at=_now(),
        )
    except Exception:
        _remove_tree(
            target_root,
            owned_parent=owned_parent,
            ignore_errors=True,
        )
        raise


def _restore_test_record(verification: RestoreVerification) -> RestoreTestRecord:
    body = {
        "verification_id": f"restore-test-{uuid.uuid4().hex}",
        "verified_at": verification.verified_at,
        "sqlite_integrity": verification.sqlite_integrity,
        "evidence_count": verification.evidence_count,
        "restored_root_sha256": verification.restored_root_sha256,
        "deletion_fence_sha256": verification.deletion_fence_sha256,
        "read_only_seal_sha256": verification.read_only_seal_sha256,
        "status": "passed",
    }
    return RestoreTestRecord(**body, receipt_sha256=_digest(canonical_json_bytes(body)))


def create_bound_backup(
    *,
    store: WorkspaceStore,
    cas: EvidenceCAS,
    backup_id: str,
    authority_repo_root: Path | str,
    closure_id: str,
    fault_hook: Any | None = None,
) -> BackupSet:
    """Create a bound backup solely from persisted Store/CAS authority."""

    if not isinstance(store, WorkspaceStore):
        raise RecoveryError("workspace_store_required", "backup requires the owning WorkspaceStore")
    if cas.root != store.paths.root:
        raise RecoveryError("workspace_root_mismatch", "CAS and WorkspaceStore roots differ")
    if not isinstance(closure_id, str) or not closure_id:
        raise RecoveryError("persisted_closure_absent", "backup requires a persisted closure ID")
    if not BACKUP_ID_RE.fullmatch(backup_id):
        raise RecoveryError("invalid_backup_id", "backup ID is not portable")
    store.paths.revalidate_physical(require_root=True, require_database=True)
    root = store.paths.backups
    recovery_root = store.paths.recovery
    store.paths.revalidate_physical(require_root=True, require_database=True)
    final = _contained(root, root / backup_id)
    if final.exists():
        raise RecoveryError("backup_exists", "backup set already exists")
    stage = _contained(root, root / f".stage-{backup_id}-{uuid.uuid4().hex}")
    restore_test_root = _contained(
        recovery_root,
        recovery_root / f".restore-test-{backup_id}-{uuid.uuid4().hex}",
    )
    stage.mkdir(mode=0o700)
    try:
        db_target = stage / "workspace.sqlite3"
        backup_report = store.export_verified_backup(db_target)
        if backup_report.target.resolve() != db_target.resolve():
            raise RecoveryError(
                "workspace_store_changed",
                "WorkspaceStore backup report names another target",
            )
        _sqlite_integrity(db_target)
        sqlite_sha256, sqlite_length = _sha256_file(db_target)
        if (sqlite_sha256, sqlite_length) != (
            backup_report.backup_sha256,
            backup_report.byte_length,
        ):
            raise RecoveryError(
                "workspace_store_changed",
                "WorkspaceStore backup report differs from exported bytes",
            )
        if fault_hook is not None:
            fault_hook("after_sqlite_snapshot", stage, backup_report)
        canonical = _canonical_binding_from_database(db_target)
        verify_live_canonical_binding(canonical, authority_repo_root)
        persisted = _load_persisted_backup_evidence(
            db_target,
            closure_id=closure_id,
            cas=cas,
        )
        if canonical_json_bytes(persisted.closure.canonical_pre_state) != canonical_json_bytes(
            canonical.authority_payload()
        ):
            raise RecoveryError(
                "backup_closure_invalid",
                "closure canonical pre-state is not the copied WorkspaceStore authority binding",
            )
        closure = persisted.closure
        inventory = tuple(persisted.blobs[digest] for digest in closure.blob_sha256s)
        deletion_directives = persisted.deletion_directives
        tombstones = persisted.tombstones
        store_binding = _store_binding(store, backup_report, db_target)
        for record in inventory:
            source = cas.path_for_digest(record.sha256)
            target = _contained(stage, stage / record.logical_path)
            _copy_verified(source, target, record.sha256, record.length, read_only=True)
        verify_live_canonical_binding(canonical, authority_repo_root)
        restore_verification = _execute_restore_copy(
            source_root=stage,
            target_root=restore_test_root,
            owned_parent=recovery_root,
            sqlite_sha256=sqlite_sha256,
            sqlite_length=sqlite_length,
            inventory=inventory,
            directives=deletion_directives,
            tombstones=tombstones,
        )
        restore_test = _restore_test_record(restore_verification)
        _remove_tree(restore_test_root, owned_parent=recovery_root)
        evidence_root = _digest(
            canonical_json_bytes([item.to_payload() for item in inventory])
        )
        created_at = _now()
        provisional = BackupManifest(
            backup_id=backup_id,
            created_at=created_at,
            store=store_binding,
            canonical=canonical,
            closure=closure,
            sqlite_relative_path="workspace.sqlite3",
            sqlite_sha256=sqlite_sha256,
            sqlite_length=sqlite_length,
            evidence_inventory=inventory,
            evidence_root_sha256=evidence_root,
            evidence_metadata_sha256=persisted.metadata_sha256,
            deletion_directives=tuple(deletion_directives),
            tombstones=tuple(tombstones),
            integrity_result="passed",
            restore_test=restore_test,
            complete=True,
            manifest_sha256="0" * 64,
        )
        manifest = BackupManifest(
            **{
                **provisional.__dict__,
                "manifest_sha256": _digest(canonical_json_bytes(provisional.body_payload())),
            }
        )
        _write_exclusive(stage / "manifest.json", canonical_json_bytes(manifest.to_payload()))
        # Published backups reject mutation and unbound additions.  Deletion
        # remains an owning-root lifecycle operation so disposable roots and
        # explicit retention cleanup do not require a hidden ACL bypass.
        _protect_closed_tree(stage, deny_delete=False)
        if fault_hook is not None:
            fault_hook("before_publish", stage, manifest)
        verify_backup_set(stage)
        if final.exists():
            raise RecoveryError("backup_exists", "backup publish target appeared concurrently")
        os.rename(stage, final)
        _fsync_directory(root)
        result = verify_backup_set(final)
        if fault_hook is not None:
            fault_hook("after_publish", final, manifest)
        return result
    except Exception:
        _remove_tree(stage, owned_parent=root, ignore_errors=True)
        _remove_tree(
            restore_test_root,
            owned_parent=recovery_root,
            ignore_errors=True,
        )
        raise


def _expect_keys(value: Mapping[str, Any], keys: set[str], label: str) -> None:
    if set(value) != keys:
        raise RecoveryError("backup_manifest_invalid", f"{label} fields are not closed")


def _closure_from_payload(payload: Mapping[str, Any]) -> ClosureManifest:
    _expect_keys(
        payload,
        {
            "closure_id",
            "root",
            "members",
            "omissions",
            "conflicts",
            "canonical_pre_state",
            "canonical_effect",
            "manifest_sha256",
        },
        "closure",
    )
    root_payload = payload["root"]
    if not isinstance(root_payload, Mapping):
        raise RecoveryError("backup_manifest_invalid", "closure root must be an object")
    _expect_keys(root_payload, {"relation", "target_kind", "target_id", "target_revision"}, "closure root")
    root = ClosureReference(**root_payload)
    member_values = payload["members"]
    if not isinstance(member_values, list):
        raise RecoveryError("backup_manifest_invalid", "closure members must be an array")
    members: list[ClosureMember] = []
    for value in member_values:
        if not isinstance(value, Mapping):
            raise RecoveryError("backup_manifest_invalid", "closure member must be an object")
        _expect_keys(
            value,
            {"kind", "member_id", "revision", "payload_sha256", "references", "available"},
            "closure member",
        )
        references_value = value["references"]
        if not isinstance(references_value, list):
            raise RecoveryError("backup_manifest_invalid", "closure references must be an array")
        references: list[ClosureReference] = []
        for reference in references_value:
            if not isinstance(reference, Mapping):
                raise RecoveryError("backup_manifest_invalid", "closure reference must be an object")
            _expect_keys(
                reference,
                {"relation", "target_kind", "target_id", "target_revision"},
                "closure reference",
            )
            references.append(ClosureReference(**reference))
        members.append(
            ClosureMember(
                kind=value["kind"],
                member_id=value["member_id"],
                revision=value["revision"],
                payload_sha256=value["payload_sha256"],
                references=tuple(references),
                available=value["available"],
            )
        )
    canonical = payload["canonical_pre_state"]
    if not isinstance(canonical, Mapping):
        raise RecoveryError("backup_manifest_invalid", "closure canonical pre-state must be an object")
    return ClosureManifest(
        closure_id=payload["closure_id"],
        root=root,
        members=tuple(members),
        omissions=tuple(payload["omissions"]),
        conflicts=tuple(payload["conflicts"]),
        canonical_pre_state=canonical,
        manifest_sha256=payload["manifest_sha256"],
        canonical_effect=payload["canonical_effect"],
    )


def _blob_from_payload(payload: Mapping[str, Any]) -> BlobRecord:
    _expect_keys(
        payload,
        {
            "sha256",
            "length",
            "media_type",
            "encoding",
            "logical_path",
            "integrity_state",
            "availability_state",
            "quarantine_state",
            "quarantine_reason",
            "first_verified_at",
            "last_verified_at",
            "mathematical_grade",
        },
        "Blob",
    )
    if payload["mathematical_grade"] is not None:
        raise RecoveryError("backup_manifest_invalid", "Blob cannot carry mathematical grade")
    return BlobRecord(**{key: value for key, value in payload.items() if key != "mathematical_grade"})


def _manifest_from_payload(payload: Mapping[str, Any]) -> BackupManifest:
    _expect_keys(
        payload,
        {
            "backup_id",
            "created_at",
            "store",
            "canonical",
            "closure",
            "sqlite_relative_path",
            "sqlite_sha256",
            "sqlite_length",
            "evidence_inventory",
            "evidence_root_sha256",
            "evidence_metadata_sha256",
            "deletion_directives",
            "tombstones",
            "integrity_result",
            "restore_test",
            "complete",
            "canonical_effect",
            "manifest_sha256",
        },
        "backup manifest",
    )
    store_payload = payload["store"]
    canonical_payload = payload["canonical"]
    closure_payload = payload["closure"]
    restore_payload = payload["restore_test"]
    for value, label in (
        (store_payload, "store"),
        (canonical_payload, "canonical"),
        (closure_payload, "closure"),
        (restore_payload, "restore test"),
    ):
        if not isinstance(value, Mapping):
            raise RecoveryError("backup_manifest_invalid", f"{label} must be an object")
    _expect_keys(
        store_payload,
        {
            "project_id",
            "root_identity",
            "application_version",
            "schema_version",
            "operating_mode",
            "root_digest_version",
            "migration_digest",
            "migration_history",
            "migration_history_sha256",
            "schema_object_digest",
            "canonical_authority_digest",
            "current_writer_epoch",
            "writer_epoch_high_watermark",
            "writer_lifecycle",
            "project_commit_id",
            "project_root_digest",
            "transition_head",
            "integrity_report_sha256",
        },
        "store binding",
    )
    _expect_keys(
        canonical_payload,
        {
            "path",
            "sha256",
            "source_commit",
            "validation_contract_sha256",
            "authority_vector",
        },
        "canonical binding",
    )
    if not isinstance(canonical_payload["authority_vector"], Mapping):
        raise RecoveryError("backup_manifest_invalid", "canonical authority vector must be an object")
    _expect_keys(
        restore_payload,
        {
            "verification_id",
            "verified_at",
            "sqlite_integrity",
            "evidence_count",
            "restored_root_sha256",
            "deletion_fence_sha256",
            "read_only_seal_sha256",
            "status",
            "receipt_sha256",
        },
        "restore test",
    )
    migration_history_value = store_payload["migration_history"]
    if not isinstance(migration_history_value, list):
        raise RecoveryError("backup_manifest_invalid", "migration history must be an array")
    migrations: list[AppliedMigrationBinding] = []
    for value in migration_history_value:
        if not isinstance(value, Mapping):
            raise RecoveryError("backup_manifest_invalid", "migration history row must be an object")
        _expect_keys(value, {"version", "name", "digest_sha256", "applied_at"}, "migration row")
        migrations.append(AppliedMigrationBinding(**value))
    inventory_value = payload["evidence_inventory"]
    directives_value = payload["deletion_directives"]
    tombstones_value = payload["tombstones"]
    if not all(isinstance(value, list) for value in (inventory_value, directives_value, tombstones_value)):
        raise RecoveryError("backup_manifest_invalid", "manifest collections must be arrays")
    inventory = tuple(_blob_from_payload(item) for item in inventory_value)
    directives: list[DeletionDirective] = []
    for value in directives_value:
        if not isinstance(value, Mapping):
            raise RecoveryError("backup_manifest_invalid", "deletion directive must be an object")
        _expect_keys(
            value,
            {"directive_id", "authorization_sha256", "reason", "blob_sha256s", "evidence_references", "lifecycle"},
            "deletion directive",
        )
        directives.append(
            DeletionDirective(
                directive_id=value["directive_id"],
                authorization_sha256=value["authorization_sha256"],
                reason=value["reason"],
                blob_sha256s=tuple(value["blob_sha256s"]),
                evidence_references=tuple(tuple(item) for item in value["evidence_references"]),
                lifecycle=value["lifecycle"],
            )
        )
    tombstones: list[EvidenceTombstone] = []
    for value in tombstones_value:
        if not isinstance(value, Mapping):
            raise RecoveryError("backup_manifest_invalid", "tombstone must be an object")
        _expect_keys(
            value,
            {"tombstone_id", "evidence_id", "evidence_revision", "directive_id", "reason_sha256"},
            "tombstone",
        )
        tombstones.append(EvidenceTombstone(**value))
    restore_test = RestoreTestRecord(**restore_payload)
    return BackupManifest(
        backup_id=payload["backup_id"],
        created_at=payload["created_at"],
        store=StoreBinding(
            **{
                **store_payload,
                "migration_history": tuple(migrations),
            }
        ),
        canonical=CanonicalBinding(**canonical_payload),
        closure=_closure_from_payload(closure_payload),
        sqlite_relative_path=payload["sqlite_relative_path"],
        sqlite_sha256=payload["sqlite_sha256"],
        sqlite_length=payload["sqlite_length"],
        evidence_inventory=inventory,
        evidence_root_sha256=payload["evidence_root_sha256"],
        evidence_metadata_sha256=payload["evidence_metadata_sha256"],
        deletion_directives=tuple(directives),
        tombstones=tuple(tombstones),
        integrity_result=payload["integrity_result"],
        restore_test=restore_test,
        complete=payload["complete"],
        manifest_sha256=payload["manifest_sha256"],
        canonical_effect=payload["canonical_effect"],
    )


def verify_backup_set(backup_directory: Path | str) -> BackupSet:
    provided = Path(backup_directory)
    if provided.is_symlink():
        raise RecoveryError("backup_incomplete", "backup root may not be a symlink")
    root = provided.resolve()
    if not root.is_dir():
        raise RecoveryError("backup_incomplete", "backup directory is absent")
    manifest_path = _contained(root, root / "manifest.json")
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise RecoveryError("backup_incomplete", "backup manifest is absent")
    try:
        payload = loads_strict_json_bytes(manifest_path.read_bytes())
        if not isinstance(payload, Mapping):
            raise TypeError("top-level manifest must be an object")
        manifest = _manifest_from_payload(payload)
    except RecoveryError:
        raise
    except Exception as exc:
        raise RecoveryError("backup_manifest_invalid", f"manifest parse failed: {exc}") from exc
    owning_paths = _workspace_paths_for_backup(root, manifest.backup_id)
    if owning_paths.root_identity != manifest.store.root_identity:
        raise RecoveryError("backup_store_binding_invalid", "backup moved to another workspace root")
    _assert_plain_tree(root, code="backup_manifest_invalid")
    if (
        not manifest.complete
        or manifest.canonical_effect != "none"
        or manifest.integrity_result != "passed"
    ):
        raise RecoveryError("backup_incomplete", "backup is incomplete or not proof-neutral")
    if _digest(canonical_json_bytes(manifest.body_payload())) != manifest.manifest_sha256:
        raise RecoveryError("backup_manifest_corrupt", "backup manifest digest mismatch")
    if canonical_json_bytes(manifest.closure.canonical_pre_state) != canonical_json_bytes(
        manifest.canonical.authority_payload()
    ):
        raise RecoveryError(
            "backup_closure_invalid",
            "backup closure canonical pre-state differs from its canonical binding",
        )
    restore = manifest.restore_test
    if (
        restore.status != "passed"
        or restore.sqlite_integrity != "passed"
        or _digest(canonical_json_bytes(restore.body_payload())) != restore.receipt_sha256
    ):
        raise RecoveryError("backup_not_restore_tested", "backup lacks an actual restore-test receipt")
    if manifest.sqlite_relative_path != "workspace.sqlite3":
        raise RecoveryError("backup_manifest_invalid", "unexpected SQLite path")
    db_path = _contained(root, root / "workspace.sqlite3")
    if db_path.is_symlink() or not db_path.is_file():
        raise RecoveryError("backup_incomplete", "backup SQLite image is absent")
    db_digest, db_length = _sha256_file(db_path)
    if (db_digest, db_length) != (manifest.sqlite_sha256, manifest.sqlite_length):
        raise RecoveryError("backup_sqlite_corrupt", "backup SQLite bytes changed")
    _sqlite_integrity(db_path)
    _verify_sqlite_store_binding(db_path, manifest.store, manifest.canonical)
    inventory_payload = [item.to_payload() for item in manifest.evidence_inventory]
    if _digest(canonical_json_bytes(inventory_payload)) != manifest.evidence_root_sha256:
        raise RecoveryError("backup_evidence_inventory_corrupt", "Evidence inventory root mismatch")
    expected_fence_raw = canonical_json_bytes(
        _deletion_fence_payload(manifest.deletion_directives, manifest.tombstones)
    )
    expected_restore_entries = [
        {
            "path": "workspace.sqlite3",
            "sha256": manifest.sqlite_sha256,
            "length": manifest.sqlite_length,
        },
        {
            "path": "deletion_fence.json",
            "sha256": _digest(expected_fence_raw),
            "length": len(expected_fence_raw),
        },
        *(
            {
                "path": item.logical_path,
                "sha256": item.sha256,
                "length": item.length,
            }
            for item in manifest.evidence_inventory
        ),
    ]
    expected_restore_root = _digest(
        canonical_json_bytes(
            sorted(expected_restore_entries, key=lambda item: str(item["path"]))
        )
    )
    expected_read_only_seal = _digest(
        canonical_json_bytes(
            {
                "format": "research-workspace-read-only-v1",
                "lifecycle": RecoveryLifecycle.VERIFIED_READ_ONLY.value,
                "protected_files": sorted(
                    [
                        "workspace.sqlite3",
                        "deletion_fence.json",
                        *(item.logical_path for item in manifest.evidence_inventory),
                    ]
                ),
                "protected_root_sha256": expected_restore_root,
                "writable": False,
                "mission_auto_resume": False,
                "canonical_effect": "none",
            }
        )
    )
    if (
        restore.evidence_count != len(manifest.evidence_inventory)
        or restore.deletion_fence_sha256 != _digest(expected_fence_raw)
        or restore.restored_root_sha256 != expected_restore_root
        or restore.read_only_seal_sha256 != expected_read_only_seal
    ):
        raise RecoveryError(
            "backup_not_restore_tested",
            "restore-test receipt does not bind the exact backup closure",
        )
    blobs = {item.sha256: item for item in manifest.evidence_inventory}
    if len(blobs) != len(manifest.evidence_inventory):
        raise RecoveryError("backup_manifest_invalid", "duplicate Blob inventory")
    backup_cas = EvidenceCAS(WorkspacePaths.from_root(root))
    persisted = _load_persisted_backup_evidence(
        db_path,
        closure_id=manifest.closure.closure_id,
        cas=backup_cas,
    )
    if (
        persisted.closure != manifest.closure
        or tuple(persisted.blobs) != tuple(blobs)
        or persisted.deletion_directives != manifest.deletion_directives
        or persisted.tombstones != manifest.tombstones
        or persisted.metadata_sha256 != manifest.evidence_metadata_sha256
    ):
        raise RecoveryError(
            "backup_evidence_metadata_invalid",
            "backup manifest does not match persisted Evidence metadata",
        )
    try:
        verify_closure_manifest(
            manifest.closure,
            blobs=blobs,
            cas=backup_cas,
            deletion_directives=manifest.deletion_directives,
            tombstones=manifest.tombstones,
        )
    except EvidenceStoreError as exc:
        raise RecoveryError("backup_closure_invalid", str(exc)) from exc
    expected_files = {manifest_path.resolve(), db_path.resolve()}
    for record in manifest.evidence_inventory:
        blob_path = _contained(root, root / record.logical_path)
        try:
            backup_cas.verify_record(record)
        except EvidenceStoreError as exc:
            raise RecoveryError("backup_closure_invalid", str(exc)) from exc
        if stat.S_IMODE(blob_path.stat().st_mode) & stat.S_IWUSR:
            raise RecoveryError("backup_evidence_mutable", "backup CAS object is owner-writable")
        expected_files.add(blob_path.resolve())
    actual_files: set[Path] = set()
    for item in root.rglob("*"):
        if item.is_symlink():
            raise RecoveryError("backup_manifest_invalid", "backup closure contains a symlink")
        if item.is_file():
            actual_files.add(item.resolve())
    if actual_files != expected_files:
        unexpected = sorted(path.relative_to(root).as_posix() for path in actual_files - expected_files)
        missing = sorted(path.relative_to(root).as_posix() for path in expected_files - actual_files)
        raise RecoveryError(
            "backup_closure_unexpected",
            f"backup contains unbound or missing files; unexpected={unexpected}, missing={missing}",
        )
    _verify_closed_tree_protection(root, deny_delete=False)
    return BackupSet(path=root, manifest=manifest)


def prepare_side_by_side_restore(
    *,
    backup: BackupSet,
    authority_repo_root: Path | str,
    expected_transition_head: str | None = None,
    minimum_project_commit_id: int | None = None,
    observer: WorkspaceObserver = NOOP_WORKSPACE_OBSERVER,
    observation_environment: ObservationEnvironment = ObservationEnvironment.LOCAL,
) -> RestoredWorkspace:
    if not isinstance(backup, BackupSet):
        raise RecoveryError("verified_backup_required", "restore requires a verified BackupSet")
    verified = verify_backup_set(backup.path)
    if verified.manifest.manifest_sha256 != backup.manifest.manifest_sha256:
        raise RecoveryError("stale_backup", "BackupSet object is stale")
    verify_live_canonical_binding(verified.manifest.canonical, authority_repo_root)
    if (
        expected_transition_head is not None
        and verified.manifest.store.transition_head != expected_transition_head
    ):
        raise RecoveryError("stale_backup", "backup transition head differs")
    if (
        minimum_project_commit_id is not None
        and verified.manifest.store.project_commit_id < minimum_project_commit_id
    ):
        raise RecoveryError("stale_backup", "backup project commit predates recovery floor")
    owning_paths = _workspace_paths_for_backup(verified.path, verified.manifest.backup_id)
    if owning_paths.root_identity != verified.manifest.store.root_identity:
        raise RecoveryError("backup_store_binding_invalid", "backup source root identity changed")
    owning_paths.revalidate_physical(require_root=True)
    parent = owning_paths.recovery
    reconciliation = _derive_external_reconciliation(verified.path / "workspace.sqlite3")
    restored_root = _contained(
        parent,
        parent / f"restore-{verified.manifest.backup_id}-{uuid.uuid4().hex}",
    )
    verification = _execute_restore_copy(
        source_root=verified.path,
        target_root=restored_root,
        owned_parent=parent,
        sqlite_sha256=verified.manifest.sqlite_sha256,
        sqlite_length=verified.manifest.sqlite_length,
        inventory=verified.manifest.evidence_inventory,
        directives=verified.manifest.deletion_directives,
        tombstones=verified.manifest.tombstones,
    )
    restored = RestoredWorkspace(
        root=restored_root,
        backup=verified,
        lifecycle=RecoveryLifecycle.VERIFIED_READ_ONLY,
        reconciliation=reconciliation,
        verification=verification,
    )
    emit_event_safely(
        observer,
        kind=EventKind.RESTORE_CHANGED,
        occurred_at=_now(),
        environment=ObservationEnvironment(observation_environment),
        attributes={
            "project_id": verified.manifest.store.project_id,
            "backup_id": verified.manifest.backup_id,
            "project_commit": verified.manifest.store.project_commit_id,
            "root_digest": verified.manifest.store.project_root_digest,
            "status": "verified_read_only",
        },
    )
    return restored


def verify_restored_workspace(restored: RestoredWorkspace) -> None:
    verified_backup = verify_backup_set(restored.backup.path)
    if verified_backup.manifest.manifest_sha256 != restored.backup.manifest.manifest_sha256:
        raise RecoveryError("stale_takeover_plan", "source backup changed")
    manifest = verified_backup.manifest
    source_paths = _workspace_paths_for_backup(verified_backup.path, manifest.backup_id)
    source_paths.revalidate_physical(require_root=True)
    restored_root = restored.root.resolve(strict=True)
    if (
        restored_root.parent != source_paths.recovery.resolve(strict=True)
        or not restored_root.name.startswith(f"restore-{manifest.backup_id}-")
    ):
        raise RecoveryError("restore_path_invalid", "restore is outside WorkspacePaths.recovery")
    _assert_plain_tree(restored_root, code="restored_workspace_corrupt")
    protected_files = {"workspace.sqlite3", "deletion_fence.json"}
    protected_files.update(item.logical_path for item in manifest.evidence_inventory)
    expected_files = {*protected_files, "read_only_seal.json"}
    actual_files: set[str] = set()
    for path in restored.root.rglob("*"):
        if path.is_symlink():
            raise RecoveryError("restored_workspace_corrupt", "restored root contains a symlink")
        if path.is_file():
            actual_files.add(path.relative_to(restored.root).as_posix())
    if actual_files != expected_files:
        raise RecoveryError("restored_workspace_corrupt", "restored root closure changed")
    db_digest, db_length = _sha256_file(restored_root / "workspace.sqlite3")
    if (db_digest, db_length) != (manifest.sqlite_sha256, manifest.sqlite_length):
        raise RecoveryError("restored_workspace_corrupt", "restored SQLite bytes changed")
    _sqlite_integrity(restored_root / "workspace.sqlite3")
    fence_raw = canonical_json_bytes(
        _deletion_fence_payload(manifest.deletion_directives, manifest.tombstones)
    )
    if (restored_root / "deletion_fence.json").read_bytes() != fence_raw:
        raise RecoveryError("deletion_fence_violation", "deletion fence changed")
    restore_cas = EvidenceCAS(WorkspacePaths.from_root(restored_root))
    for record in manifest.evidence_inventory:
        try:
            restore_cas.verify_record(record)
        except EvidenceStoreError as exc:
            raise RecoveryError("restored_workspace_corrupt", str(exc)) from exc
        if stat.S_IMODE(restore_cas.path_for_digest(record.sha256).stat().st_mode) & stat.S_IWUSR:
            raise RecoveryError("restored_workspace_corrupt", "restored CAS object is mutable")
    actual_root_digest = _tree_digest(restored_root, protected_files)
    if actual_root_digest != restored.verification.restored_root_sha256:
        raise RecoveryError("restored_workspace_corrupt", "restored root digest changed")
    if _digest(fence_raw) != restored.verification.deletion_fence_sha256:
        raise RecoveryError("deletion_fence_violation", "deletion fence digest changed")
    _verify_read_only_seal(
        restored_root,
        protected_files,
        restored.verification.read_only_seal_sha256,
    )
    actual_reconciliation = _derive_external_reconciliation(
        restored_root / "workspace.sqlite3"
    )
    if actual_reconciliation != restored.reconciliation:
        raise RecoveryError(
            "external_reconciliation_stale",
            "persisted Attempt/reservation state differs from reconciliation",
        )


def _verify_persisted_writer_fence(
    restored: RestoredWorkspace,
    reference: WriterFenceProof,
) -> tuple[int | None, str | None]:
    database = restored.root / "workspace.sqlite3"
    connection = open_snapshot_connection(database)
    try:
        high_watermark = int(
            connection.execute("SELECT COALESCE(MAX(epoch), 0) FROM writer_epoch").fetchone()[0]
        )
        prior_epoch = high_watermark or None
        prior_owner: str | None = None
        if prior_epoch is not None:
            writer = connection.execute(
                "SELECT * FROM writer_epoch WHERE epoch = ?", (prior_epoch,)
            ).fetchone()
            if writer is None:
                raise RecoveryError("writer_epoch_ambiguous", "prior writer epoch is absent")
            prior_owner = str(writer["owner"])
            if str(writer["lifecycle"]) == "active":
                raise RecoveryError(
                    "old_writer_ambiguous",
                    "backup still records an active writer; it was not quiesced before backup",
                )
        row = connection.execute(
            "SELECT * FROM evidence_item_revision WHERE evidence_id = ? AND revision = ?",
            (reference.evidence_id, reference.evidence_revision),
        ).fetchone()
        head = connection.execute(
            "SELECT * FROM evidence_item_head WHERE evidence_id = ?",
            (reference.evidence_id,),
        ).fetchone()
        if (
            row is None
            or head is None
            or int(head["revision"]) < reference.evidence_revision
            or str(row["payload_digest"]) != reference.evidence_payload_sha256
            or str(row["subtype"]) != "writer_fence_proof"
            or str(row["canonical_effect"]) != "none"
            or (
                "availability_state" in row.keys()
                and str(row["availability_state"]) != "verified_available"
            )
        ):
            raise RecoveryError(
                "writer_fence_evidence_invalid",
                "writer fence does not resolve to one available persisted Evidence revision",
            )
        scope = _json_value(row["exact_scope_json"], "writer_fence.exact_scope")
        expected_keys = {
            "project_id",
            "root_identity",
            "prior_epoch",
            "prior_owner",
            "old_writer_cannot_write",
            "fence_method",
            "verification_reference",
        }
        metadata = connection.execute(
            "SELECT project_id, root_identity FROM workspace_metadata WHERE singleton = 1"
        ).fetchone()
        if (
            not isinstance(scope, Mapping)
            or set(scope) != expected_keys
            or scope["project_id"] != metadata["project_id"]
            or scope["root_identity"] != metadata["root_identity"]
            or scope["prior_epoch"] != prior_epoch
            or scope["prior_owner"] != prior_owner
            or scope["old_writer_cannot_write"] is not True
            or not isinstance(scope["fence_method"], str)
            or not scope["fence_method"]
            or not isinstance(scope["verification_reference"], str)
            or not scope["verification_reference"]
        ):
            raise RecoveryError(
                "writer_fence_evidence_invalid",
                "persisted writer-fence scope does not bind the prior writer",
            )
        if not connection.execute(
            "SELECT 1 FROM provenance_event WHERE evidence_id = ? AND evidence_revision = ?",
            (reference.evidence_id, reference.evidence_revision),
        ).fetchone() or not connection.execute(
            "SELECT 1 FROM independence_disclosure WHERE evidence_id = ? AND evidence_revision = ?",
            (reference.evidence_id, reference.evidence_revision),
        ).fetchone():
            raise RecoveryError(
                "writer_fence_evidence_invalid",
                "writer-fence Evidence lacks provenance or independence disclosure",
            )
        active_tombstone = connection.execute(
            "SELECT 1 FROM evidence_tombstone t JOIN deletion_directive d "
            "ON d.directive_id = t.directive_id WHERE t.evidence_id = ? "
            "AND t.evidence_revision = ? AND d.lifecycle = 'active'",
            (reference.evidence_id, reference.evidence_revision),
        ).fetchone()
        if active_tombstone:
            raise RecoveryError(
                "writer_fence_evidence_invalid",
                "writer-fence Evidence is security-tombstoned",
            )
    finally:
        connection.close()
    closure_keys = {member.key for member in restored.backup.manifest.closure.members}
    if ("evidence", reference.evidence_id, reference.evidence_revision) not in closure_keys:
        raise RecoveryError(
            "writer_fence_evidence_invalid",
            "writer-fence Evidence is outside the verified backup closure",
        )
    return prior_epoch, prior_owner


def prepare_takeover(
    restored: RestoredWorkspace,
    *,
    fence_proof: WriterFenceProof,
) -> TakeoverPlan:
    if restored.lifecycle is not RecoveryLifecycle.VERIFIED_READ_ONLY:
        raise RecoveryError("restore_not_verified_read_only", "takeover requires verified read-only restore")
    verify_restored_workspace(restored)
    classification = restored.backup.manifest.takeover_classification
    if classification in {
        "inspection_only_active_writer",
        "inspection_only_card11_observer",
    }:
        reason = (
            "Card-11 observer backups remain read-only inspection evidence and "
            "cannot become takeover generations"
            if classification == "inspection_only_card11_observer"
            else "active-writer online backup is read-only inspection evidence; "
            "takeover requires a quiesced generation with persisted fence Evidence"
        )
        raise RecoveryError(
            "backup_inspection_only",
            reason,
        )
    if restored.reconciliation.blocks_takeover:
        raise RecoveryError("external_effects_unresolved", "external effects remain unresolved")
    high_watermark = restored.backup.manifest.store.writer_epoch_high_watermark
    expected_epoch, prior_owner = _verify_persisted_writer_fence(restored, fence_proof)
    if expected_epoch != (high_watermark or None):
        raise RecoveryError("writer_epoch_ambiguous", "persisted fence names another epoch")
    target_paths = WorkspacePaths.from_root(restored.root)
    return TakeoverPlan(
        restored_root=restored.root,
        source_root_identity=restored.backup.manifest.store.root_identity,
        target_root_identity=target_paths.root_identity,
        backup_manifest_sha256=restored.backup.manifest.manifest_sha256,
        canonical=restored.backup.manifest.canonical,
        prior_epoch=expected_epoch,
        prior_owner=prior_owner,
        proposed_epoch=high_watermark + 1,
        lifecycle=RecoveryLifecycle.TAKEOVER_PENDING,
        fence_evidence_sha256=fence_proof.evidence_payload_sha256,
        fence_evidence_id=fence_proof.evidence_id,
        fence_evidence_revision=fence_proof.evidence_revision,
        restored_root_sha256=restored.verification.restored_root_sha256,
        read_only_seal_sha256=restored.verification.read_only_seal_sha256,
        reconciliation=restored.reconciliation,
        _issuer_token=_RECOVERY_ISSUER_TOKEN,
    )


def confirm_explicit_takeover(
    plan: TakeoverPlan,
    *,
    restored: RestoredWorkspace,
    command_id: str,
    actor: str,
    expected_manifest_sha256: str,
    authority_repo_root: Path | str,
) -> TakeoverPermit:
    """Revalidate a takeover plan, then stop at the deferred external fence."""

    plan.verify_issued()
    if plan.lifecycle is not RecoveryLifecycle.TAKEOVER_PENDING:
        raise RecoveryError("takeover_not_pending", "plan is not takeover_pending")
    if not command_id or not actor:
        raise RecoveryError("explicit_takeover_required", "command ID and actor are required")
    if (
        expected_manifest_sha256 != plan.backup_manifest_sha256
        or restored.backup.manifest.manifest_sha256 != plan.backup_manifest_sha256
        or restored.root != plan.restored_root
    ):
        raise RecoveryError("stale_takeover_plan", "takeover binding changed")
    if WorkspacePaths.from_root(plan.restored_root).root_identity != plan.target_root_identity:
        raise RecoveryError("stale_takeover_plan", "takeover target identity changed")
    verify_restored_workspace(restored)
    persisted_epoch, persisted_owner = _verify_persisted_writer_fence(
        restored,
        WriterFenceProof(
            evidence_id=plan.fence_evidence_id,
            evidence_revision=plan.fence_evidence_revision,
            evidence_payload_sha256=plan.fence_evidence_sha256,
        ),
    )
    if (
        persisted_epoch != plan.prior_epoch
        or persisted_owner != plan.prior_owner
        or restored.reconciliation != plan.reconciliation
        or restored.reconciliation.blocks_takeover
        or restored.verification.read_only_seal_sha256 != plan.read_only_seal_sha256
    ):
        raise RecoveryError("stale_takeover_plan", "takeover safety bindings changed")
    authority_root = Path(authority_repo_root).resolve(strict=True)
    verify_live_canonical_binding(plan.canonical, authority_root)
    raise RecoveryError(
        "takeover_external_fence_unavailable",
        "takeover activation requires a future independently verified external "
        "writer fence; Cards 1-10 remain planning-only",
    )


def _unseal_restored_for_takeover(paths: WorkspacePaths, permit: TakeoverPermit) -> None:
    """Consume physical read-only protection only for an exact takeover permit.

    The sole writer calls this package-private helper immediately before its
    first mutable SQLite connection.  It does not activate the writer; failure
    leaves the restored tree sealed.
    """

    permit.verify_issued()
    if not (
        permit.__class__.__name__ == "TakeoverPermit"
        and permit.__class__.__module__.endswith(".workspace_recovery")
        and permit.explicit
        and permit.requires_writer_transaction
        and not permit.mission_auto_resume
        and permit.canonical_effect == "none"
    ):
        raise RecoveryError("takeover_unseal_forbidden", "unseal requires an exact permit")
    plan = permit.plan
    paths.revalidate_physical(require_root=True, require_database=True)
    if (
        paths.root != Path(plan.restored_root).resolve(strict=True)
        or paths.root_identity != plan.target_root_identity
        or plan.lifecycle is not RecoveryLifecycle.TAKEOVER_PENDING
        or plan.reconciliation.blocks_takeover
    ):
        raise RecoveryError("takeover_unseal_forbidden", "permit target is stale or blocked")
    seal_path = paths.root / "read_only_seal.json"
    try:
        seal = loads_strict_json_object(seal_path.read_bytes())
    except Exception as exc:
        raise RecoveryError("takeover_unseal_forbidden", f"read-only seal is invalid: {exc}") from exc
    if set(seal) != {
        "format",
        "lifecycle",
        "protected_files",
        "protected_root_sha256",
        "writable",
        "mission_auto_resume",
        "canonical_effect",
    }:
        raise RecoveryError("takeover_unseal_forbidden", "read-only seal is not closed")
    protected = seal["protected_files"]
    if (
        seal["format"] != "research-workspace-read-only-v1"
        or seal["lifecycle"] != RecoveryLifecycle.VERIFIED_READ_ONLY.value
        or seal["writable"] is not False
        or seal["mission_auto_resume"] is not False
        or seal["canonical_effect"] != "none"
        or not isinstance(protected, list)
        or any(not isinstance(item, str) for item in protected)
        or len(set(protected)) != len(protected)
        or _digest(seal_path.read_bytes()) != plan.read_only_seal_sha256
        or seal["protected_root_sha256"] != plan.restored_root_sha256
        or _tree_digest(paths.root, protected) != plan.restored_root_sha256
    ):
        raise RecoveryError("takeover_unseal_forbidden", "read-only seal binding is stale")
    expected_files = {*protected, "read_only_seal.json"}
    actual_files = {
        item.relative_to(paths.root).as_posix()
        for item in paths.root.rglob("*")
        if item.is_file()
    }
    if actual_files != expected_files:
        raise RecoveryError("takeover_unseal_forbidden", "restored closure changed before unseal")
    _verify_read_only_seal(paths.root, protected, plan.read_only_seal_sha256)
    if _derive_external_reconciliation(paths.database) != plan.reconciliation:
        raise RecoveryError("takeover_unseal_forbidden", "external reconciliation changed")
    connection = open_snapshot_connection(paths.database)
    try:
        metadata = connection.execute(
            "SELECT root_identity, canonical_authority_digest FROM workspace_metadata "
            "WHERE singleton = 1"
        ).fetchone()
        if (
            metadata is None
            or str(metadata["root_identity"]) != plan.source_root_identity
            or str(metadata["canonical_authority_digest"])
            != _digest(canonical_json_bytes(plan.canonical.authority_payload()))
        ):
            raise RecoveryError("takeover_unseal_forbidden", "restored authority binding changed")
    finally:
        connection.close()
    marker_path = paths.root / TAKEOVER_UNSEAL_MARKER
    if marker_path.exists():
        raise RecoveryError("takeover_unseal_forbidden", "takeover unseal marker already exists")
    _remove_windows_write_deny(paths.root)
    _make_owner_writable(paths.root)
    try:
        seal_path.replace(marker_path)
        _make_owner_writable(paths.database)
        _fsync_directory(paths.root)
    except BaseException:
        try:
            if marker_path.exists() and not seal_path.exists():
                marker_path.replace(seal_path)
        finally:
            _force_owner_read_only_tree(paths.root)
        raise


def _load_takeover_unseal_marker(
    paths: WorkspacePaths,
    permit: TakeoverPermit,
) -> tuple[Path, Mapping[str, Any]]:
    marker_path = paths.root / TAKEOVER_UNSEAL_MARKER
    if marker_path.is_symlink() or not marker_path.is_file():
        raise RecoveryError("takeover_unseal_state_invalid", "takeover unseal marker is absent")
    try:
        raw = marker_path.read_bytes()
        marker = loads_strict_json_object(raw)
    except Exception as exc:
        raise RecoveryError(
            "takeover_unseal_state_invalid",
            f"takeover unseal marker is invalid: {exc}",
        ) from exc
    if (
        _digest(raw) != permit.plan.read_only_seal_sha256
        or set(marker)
        != {
            "format",
            "lifecycle",
            "protected_files",
            "protected_root_sha256",
            "writable",
            "mission_auto_resume",
            "canonical_effect",
        }
        or marker["format"] != "research-workspace-read-only-v1"
        or marker["lifecycle"] != RecoveryLifecycle.VERIFIED_READ_ONLY.value
        or marker["writable"] is not False
        or marker["mission_auto_resume"] is not False
        or marker["canonical_effect"] != "none"
        or marker["protected_root_sha256"] != permit.plan.restored_root_sha256
        or not isinstance(marker["protected_files"], list)
        or any(not isinstance(item, str) for item in marker["protected_files"])
        or len(set(marker["protected_files"])) != len(marker["protected_files"])
    ):
        raise RecoveryError(
            "takeover_unseal_state_invalid",
            "takeover unseal marker differs from the permit-bound read-only seal",
        )
    return marker_path, marker


def _reseal_restored_after_failed_takeover(
    paths: WorkspacePaths,
    permit: TakeoverPermit,
) -> None:
    """Restore the exact physical seal after a non-committed takeover attempt."""

    try:
        paths.revalidate_physical(require_root=True, require_database=True)
        if (
            paths.root != Path(permit.plan.restored_root).resolve(strict=True)
            or paths.root_identity != permit.plan.target_root_identity
        ):
            raise RecoveryError(
                "takeover_reseal_failed",
                "failed takeover target differs from its permit",
            )
        marker_path, marker = _load_takeover_unseal_marker(paths, permit)
        protected = tuple(marker["protected_files"])
        connection = open_snapshot_connection(paths.database)
        try:
            metadata = connection.execute(
                "SELECT root_identity, current_writer_epoch FROM workspace_metadata "
                "WHERE singleton = 1"
            ).fetchone()
            high_watermark = int(
                connection.execute(
                    "SELECT COALESCE(MAX(epoch), 0) FROM writer_epoch"
                ).fetchone()[0]
            )
        finally:
            connection.close()
        if (
            metadata is None
            or str(metadata["root_identity"]) != permit.plan.source_root_identity
            or metadata["current_writer_epoch"] is not None
            or high_watermark != (permit.plan.prior_epoch or 0)
            or _tree_digest(paths.root, protected) != permit.plan.restored_root_sha256
        ):
            raise RecoveryError(
                "takeover_reseal_failed",
                "failed takeover did not roll back to the permit-bound pre-state",
            )
        expected_files = {*protected, TAKEOVER_UNSEAL_MARKER}
        permitted_sidecars = {"workspace.sqlite3-wal", "workspace.sqlite3-shm"}
        actual_files = {
            item.relative_to(paths.root).as_posix()
            for item in paths.root.rglob("*")
            if item.is_file()
        }
        unexpected = actual_files - expected_files
        if unexpected - permitted_sidecars:
            raise RecoveryError(
                "takeover_reseal_failed",
                "failed takeover left files outside the sealed closure",
            )
        for relative in sorted(unexpected & permitted_sidecars):
            sidecar = paths.root / relative
            _make_owner_writable(sidecar)
            sidecar.unlink()
        seal_path = paths.root / "read_only_seal.json"
        if seal_path.exists():
            raise RecoveryError(
                "takeover_reseal_failed",
                "read-only seal unexpectedly exists beside the unseal marker",
            )
        marker_path.replace(seal_path)
        for relative in protected:
            _make_owner_read_only(_contained(paths.root, paths.root / relative))
        _make_owner_read_only(seal_path)
        for directory in sorted(
            (item for item in paths.root.rglob("*") if item.is_dir()),
            key=lambda item: len(item.parts),
            reverse=True,
        ):
            _make_owner_read_only(directory)
        _make_owner_read_only(paths.root)
        _apply_windows_write_deny(paths.root)
        _fsync_directory(paths.root)
        _verify_read_only_seal(
            paths.root,
            protected,
            permit.plan.read_only_seal_sha256,
        )
    except BaseException:
        _force_owner_read_only_tree(paths.root)
        raise


def _complete_takeover_unseal(paths: WorkspacePaths, permit: TakeoverPermit) -> None:
    """Consume the temporary unseal marker only after takeover committed."""

    paths.revalidate_physical(require_root=True, require_database=True)
    marker_path, _marker = _load_takeover_unseal_marker(paths, permit)
    connection = open_snapshot_connection(paths.database)
    try:
        metadata = connection.execute(
            "SELECT root_identity, current_writer_epoch FROM workspace_metadata "
            "WHERE singleton = 1"
        ).fetchone()
        writer = connection.execute(
            "SELECT owner, lifecycle FROM writer_epoch WHERE epoch = ?",
            (permit.plan.proposed_epoch,),
        ).fetchone()
    finally:
        connection.close()
    if (
        metadata is None
        or str(metadata["root_identity"]) != permit.plan.target_root_identity
        or int(metadata["current_writer_epoch"]) != permit.plan.proposed_epoch
        or writer is None
        or str(writer["owner"]) != permit.actor
        or str(writer["lifecycle"]) != "active"
    ):
        _force_owner_read_only_tree(paths.root)
        raise RecoveryError(
            "takeover_completion_invalid",
            "committed takeover does not match its permit",
        )
    _make_owner_writable(marker_path)
    marker_path.unlink()
    _fsync_directory(paths.root)




def prepare_offline_migration(
    *,
    backup: BackupSet,
    target_schema_version: int,
    lifecycle: RecoveryLifecycle | str,
) -> OfflineMigrationPlan:
    if not isinstance(backup, BackupSet):
        raise RecoveryError("verified_backup_required", "migration requires a verified BackupSet")
    verified = verify_backup_set(backup.path)
    if verified.manifest.manifest_sha256 != backup.manifest.manifest_sha256:
        raise RecoveryError("verified_backup_required", "BackupSet binding is stale")
    current_schema_version = verified.manifest.store.schema_version
    registered = load_migrations()
    registered_by_version = {item.version: item for item in registered}
    for applied in verified.manifest.store.migration_history:
        expected = registered_by_version.get(applied.version)
        if (
            expected is None
            or applied.name != expected.name
            or applied.digest_sha256 != expected.digest_sha256
        ):
            raise RecoveryError(
                "migration_history_unsupported",
                "backed-up applied migration history is not a registered prefix",
            )
    state = RecoveryLifecycle(lifecycle)
    if state not in {RecoveryLifecycle.OFFLINE, RecoveryLifecycle.QUIESCED}:
        raise RecoveryError("migration_requires_offline", "migration requires exclusive pre-start state")
    if target_schema_version <= current_schema_version:
        code = (
            "automatic_downgrade_forbidden"
            if target_schema_version < current_schema_version
            else "migration_not_required"
        )
        raise RecoveryError(code, "migration must advance to a newer schema")
    if target_schema_version > registered[-1].version:
        raise RecoveryError(
            "migration_target_unregistered",
            "migration target exceeds the registered migration head",
        )
    pending = tuple(
        (item.version, item.name, item.digest_sha256)
        for item in registered
        if current_schema_version < item.version <= target_schema_version
    )
    if tuple(item[0] for item in pending) != tuple(
        range(current_schema_version + 1, target_schema_version + 1)
    ):
        raise RecoveryError("migration_history_unsupported", "migration path is not contiguous")
    return OfflineMigrationPlan(
        current_schema_version=current_schema_version,
        target_schema_version=target_schema_version,
        verified_backup_manifest_sha256=verified.manifest.manifest_sha256,
        applied_history_sha256=verified.manifest.store.migration_history_sha256,
        pending_migrations=pending,
        lifecycle=state,
    )
