"""Sole SQLite writer boundary for the Mathematical Research workspace.

Higher-level Mission and worker code must use typed methods here;
this module intentionally exposes no public raw-SQL mutation hook.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import sqlite3
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from time import perf_counter
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Callable, Iterator, Mapping, Sequence

from .candidate_a1_triage import (
    CANDIDATE_A1_TRIAGE_ADMISSION_READY,
    CANDIDATE_A1_TRIAGE_EVIDENCE_ID_PREFIX,
    CANDIDATE_A1_TRIAGE_EVIDENCE_SUBTYPE,
    CANDIDATE_A1_TRIAGE_INVALIDATED,
    CandidateA1Ref,
    CandidateA1TriageRecord,
    candidate_a1_triage_evidence_id,
    candidate_a1_triage_from_evidence,
)
from .complete_claim_admission import (
    ADMISSION_CASE_EVIDENCE_SUBTYPE,
    ADMISSION_DECISION_AUTHORIZE,
    ADMISSION_DECISION_EVIDENCE_SUBTYPE,
    ADMISSION_DECISION_REJECT,
    ADMISSION_RESERVED_PREFIXES,
    ADMISSION_RESERVED_SUBTYPES,
    ADMISSION_REVIEW_EVIDENCE_SUBTYPE,
    ADMISSION_REVIEW_NO_MATERIAL_OBJECTION,
    AdmissionCaseRecord,
    AdmissionDecisionRecord,
    AdmissionEvidenceRef,
    AdmissionOwnerRevisionRef,
    AdmissionReviewRecord,
    admission_case_evidence_id,
    admission_case_from_evidence,
    admission_decision_evidence_id,
    admission_decision_from_evidence,
    admission_review_evidence_id,
    admission_review_from_evidence,
)
from .evidence_store import (
    BlobRecord,
    ClosureManifest,
    DeletionDirective,
    EvidenceCAS,
    EvidenceStoreError,
    EvidenceItemRevision,
    EvidenceOrphan,
    EvidenceOrphanDisposition,
    EvidenceTombstone,
    VerifiedEvidenceReadHandle,
    ResolutionRequirementScope,
    ResolutionRequirementSatisfactionScope,
    _issue_verified_evidence_read_handle,
    closure_manifest_from_payload,
    verify_closure_manifest,
)
from .json_support import (
    canonical_json_bytes,
    loads_strict_json,
    loads_strict_json_object,
)
from .observability import (
    NOOP_WORKSPACE_OBSERVER,
    EventKind,
    MetricKind,
    ObservationEnvironment,
    ObservationLevel,
    WorkspaceObserver,
    emit_event_safely,
    observe_metric_safely,
)
from .research_model import (
    CanonicalStateSnapshot,
    SourceClass,
    deep_freeze,
    deep_thaw,
)
from .mission_owner import (
    direct_mission_astra_successor,
    direct_mission_fence_successor,
    direct_mission_reauthorization_successor,
    successor_mission_contract,
)
from .workspace_paths import (
    PrincipalAttestation,
    WorkspacePaths,
    normalize_logical_path,
    stable_principal_owner_binding,
)
from .workspace_schema import (
    APPLICATION_VERSION,
    LEGACY_MISSION_RUNTIME_APPLICATION_VERSION,
    SCHEMA_VERSION,
    SchemaContractVerification,
    SchemaVerification,
    IdentityKind,
    RevisionRef,
    TypedWorkspaceId,
    WorkspaceSchemaError,
    _MigrationCapability,
    _OfflineMigrationExecution,
    _apply_migrations,
    _connect_workspace,
    _expected_schema_object_digest_for_version,
    _genesis_migration_capability,
    _has_sealed_compatible_busy_retry_profile,
    canonical_payload,
    connection_profile,
    is_direct_mission_generation,
    is_current_store_generation,
    load_migrations,
    migration_set_digest,
    open_snapshot_connection,
    schema_object_digest,
    verify_schema_contract,
    verify_schema,
)



if TYPE_CHECKING:
    from .workspace_recovery import TakeoverPermit


class WorkspaceStoreError(RuntimeError):
    """Base error for the workspace persistence boundary."""


class WorkspaceAlreadyInitializedError(WorkspaceStoreError):
    pass


class WorkspaceNotInitializedError(WorkspaceStoreError):
    pass


class WorkspaceIntegrityError(WorkspaceStoreError):
    pass


class RawCaptureArtifactUnavailableError(WorkspaceStoreError):
    """One committed artifact is intentionally unavailable for ordinary use."""

    def __init__(
        self,
        *,
        capture_id: str,
        artifact_ordinal: int,
        disposition: str,
    ) -> None:
        self.capture_id = capture_id
        self.artifact_ordinal = artifact_ordinal
        self.disposition = disposition
        super().__init__(
            f"capture-artifact:{capture_id}#{artifact_ordinal} is unavailable for "
            f"ordinary research use ({disposition}); continue with other retained "
            "material and report this exact artifact to the external coordinator"
        )


class StaleWriterError(WorkspaceStoreError):
    pass


class StaleCommandError(WorkspaceStoreError):
    pass


class MissionFenceStaleCommandError(StaleCommandError):
    """An unchanged fence rejection with one safe source-owned diagnostic."""

    CODES = frozenset({
        "mission_fence_owner_epoch_binding_stale",
        "mission_fence_owner_epoch_state_stale",
        "mission_fence_store_epoch_state_stale",
        "mission_fence_store_authorized_root_stale",
        "mission_fence_store_target_stale",
        "mission_fence_store_predecessor_absent",
        "mission_fence_store_payload_mission_stale",
    })

    def __init__(self, message: str, *, diagnostic_code: str) -> None:
        if diagnostic_code not in self.CODES:
            raise ValueError("unsupported Mission fence diagnostic code")
        super().__init__(message)
        self.diagnostic_code = diagnostic_code


MISSION_FENCE_DIAGNOSTIC_STAGES = frozenset(
    {"owner_open", "host_binding", "owner", "writer", "store"}
)


@contextmanager
def mission_fence_diagnostic_stage(stage: str | None) -> Iterator[None]:
    """Attach only the innermost known fence stage; never change the exception."""

    if stage is not None and stage not in MISSION_FENCE_DIAGNOSTIC_STAGES:
        raise ValueError("unsupported Mission fence diagnostic stage")
    try:
        yield
    except Exception as exc:
        prior_stage = getattr(exc, "_mission_fence_stage", None)
        if stage is not None and (
            not isinstance(prior_stage, str)
            or prior_stage not in MISSION_FENCE_DIAGNOSTIC_STAGES
        ):
            setattr(exc, "_mission_fence_stage", stage)
        raise


class CommandConflictError(WorkspaceStoreError):
    pass


_HISTORICAL_SCHEMA6_IMMUTABLE_SNAPSHOT_AUTHORITY = object()
_HISTORICAL_SCHEMA7_IMMUTABLE_SNAPSHOT_AUTHORITY = object()
_HISTORICAL_SCHEMA8_IMMUTABLE_SNAPSHOT_AUTHORITY = object()
_RECOVERY_BACKUP_INTEGRITY_SCOPE_TOKEN = object()
_RECOVERY_BACKUP_INTEGRITY_SCOPE_SECRET = os.urandom(32)
_WRITER_LEASE_ISSUER_TOKEN = object()
_WRITER_LEASE_ISSUER_SECRET = os.urandom(32)


def _recovery_scope_file_identity(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    length = 0
    try:
        with path.open("rb") as stream:
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                length += len(chunk)
    except OSError as exc:
        raise WorkspaceIntegrityError(
            "immutable backup scope file cannot be read"
        ) from exc
    return digest.hexdigest(), length


def _recovery_scope_tree_digest(
    *,
    database: Path,
    cas_root: Path,
    inventory: tuple[BlobRecord, ...],
) -> str:
    root = cas_root.resolve(strict=True)
    if database.resolve(strict=True) != (root / "workspace.sqlite3").resolve(
        strict=True
    ):
        raise WorkspaceIntegrityError(
            "immutable backup scope database and CAS do not share one root"
        )
    entries: list[dict[str, Any]] = []
    for relative in sorted(
        {"workspace.sqlite3", *(item.logical_path for item in inventory)}
    ):
        candidate = root / relative
        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(root)
        except (OSError, ValueError) as exc:
            raise WorkspaceIntegrityError(
                "immutable backup scope tree escapes its snapshot root"
            ) from exc
        sha256, length = _recovery_scope_file_identity(resolved)
        entries.append({"path": relative, "sha256": sha256, "length": length})
    return hashlib.sha256(canonical_json_bytes(entries)).hexdigest()


@dataclass(frozen=True, slots=True)
class _RecoveryBackupIntegrityScope:
    database: Path
    cas_root: Path
    source_root_identity: str
    portable_materialization: bool
    closure: ClosureManifest
    inventory: tuple[BlobRecord, ...]
    source_backup_manifest_sha256: str
    migration_result_sha256: str | None
    database_sha256: str
    database_length: int
    snapshot_tree_sha256: str
    migration_lease_path: str | None
    migration_lease_id: str | None
    rebackup_lease_path: str | None
    rebackup_lease_id: str | None
    _issuer_token: object = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._issuer_token is not _RECOVERY_BACKUP_INTEGRITY_SCOPE_TOKEN:
            raise ValueError(
                "recovery backup integrity scope must be issued by the Store seam"
            )
        object.__setattr__(self, "database", self.database.resolve(strict=True))
        object.__setattr__(self, "cas_root", self.cas_root.resolve(strict=True))
        if (
            type(self.closure) is not ClosureManifest
            or type(self.inventory) is not tuple
        ):
            raise ValueError("recovery backup integrity scope is malformed")
        inventory_digests = tuple(item.sha256 for item in self.inventory)
        if (
            any(type(item) is not BlobRecord for item in self.inventory)
            or inventory_digests != tuple(sorted(set(inventory_digests)))
            or not set(self.closure.blob_sha256s).issubset(inventory_digests)
            or re.fullmatch(r"[0-9a-f]{64}", self.source_backup_manifest_sha256) is None
            or (
                self.migration_result_sha256 is not None
                and re.fullmatch(r"[0-9a-f]{64}", self.migration_result_sha256) is None
            )
            or re.fullmatch(r"[0-9a-f]{64}", self.database_sha256) is None
            or re.fullmatch(r"[0-9a-f]{64}", self.source_root_identity) is None
            or type(self.portable_materialization) is not bool
            or type(self.database_length) is not int
            or self.database_length < 0
            or re.fullmatch(r"[0-9a-f]{64}", self.snapshot_tree_sha256) is None
        ):
            raise ValueError("recovery backup integrity scope binding is invalid")
        lease_fields = (
            self.migration_lease_path,
            self.migration_lease_id,
            self.rebackup_lease_path,
            self.rebackup_lease_id,
        )
        if self.migration_result_sha256 is None:
            if any(value is not None for value in lease_fields):
                raise ValueError("ordinary recovery scope cannot bind migration leases")
        elif any(not isinstance(value, str) or not value for value in lease_fields):
            raise ValueError("migrated recovery scope requires exact lease bindings")
        if not hmac.compare_digest(
            self._issuer_seal,
            _recovery_backup_integrity_scope_seal(
                database=self.database,
                cas_root=self.cas_root,
                source_root_identity=self.source_root_identity,
                portable_materialization=self.portable_materialization,
                closure=self.closure,
                inventory=self.inventory,
                source_backup_manifest_sha256=self.source_backup_manifest_sha256,
                migration_result_sha256=self.migration_result_sha256,
                database_sha256=self.database_sha256,
                database_length=self.database_length,
                snapshot_tree_sha256=self.snapshot_tree_sha256,
                migration_lease_path=self.migration_lease_path,
                migration_lease_id=self.migration_lease_id,
                rebackup_lease_path=self.rebackup_lease_path,
                rebackup_lease_id=self.rebackup_lease_id,
            ),
        ):
            raise ValueError("recovery backup integrity scope issuer binding is stale")

    def verify_issued(self) -> None:
        if (
            type(self) is not _RecoveryBackupIntegrityScope
            or self._issuer_token is not _RECOVERY_BACKUP_INTEGRITY_SCOPE_TOKEN
            or not hmac.compare_digest(
                self._issuer_seal,
                _recovery_backup_integrity_scope_seal(
                    database=self.database,
                    cas_root=self.cas_root,
                    source_root_identity=self.source_root_identity,
                    portable_materialization=self.portable_materialization,
                    closure=self.closure,
                    inventory=self.inventory,
                    source_backup_manifest_sha256=(self.source_backup_manifest_sha256),
                    migration_result_sha256=self.migration_result_sha256,
                    database_sha256=self.database_sha256,
                    database_length=self.database_length,
                    snapshot_tree_sha256=self.snapshot_tree_sha256,
                    migration_lease_path=self.migration_lease_path,
                    migration_lease_id=self.migration_lease_id,
                    rebackup_lease_path=self.rebackup_lease_path,
                    rebackup_lease_id=self.rebackup_lease_id,
                ),
            )
        ):
            raise ValueError("recovery backup integrity scope was not issued")


def _recovery_backup_integrity_scope_payload(
    *,
    database: Path,
    cas_root: Path,
    source_root_identity: str,
    portable_materialization: bool,
    closure: ClosureManifest,
    inventory: tuple[BlobRecord, ...],
    source_backup_manifest_sha256: str,
    migration_result_sha256: str | None,
    database_sha256: str,
    database_length: int,
    snapshot_tree_sha256: str,
    migration_lease_path: str | None,
    migration_lease_id: str | None,
    rebackup_lease_path: str | None,
    rebackup_lease_id: str | None,
) -> dict[str, Any]:
    return {
        "database": str(database),
        "cas_root": str(cas_root),
        "source_root_identity": source_root_identity,
        "portable_materialization": portable_materialization,
        "closure": closure.to_payload(),
        "inventory": [item.to_payload() for item in inventory],
        "source_backup_manifest_sha256": source_backup_manifest_sha256,
        "migration_result_sha256": migration_result_sha256,
        "database_sha256": database_sha256,
        "database_length": database_length,
        "snapshot_tree_sha256": snapshot_tree_sha256,
        "migration_lease_path": migration_lease_path,
        "migration_lease_id": migration_lease_id,
        "rebackup_lease_path": rebackup_lease_path,
        "rebackup_lease_id": rebackup_lease_id,
    }


def _recovery_backup_integrity_scope_seal(
    *,
    database: Path,
    cas_root: Path,
    source_root_identity: str,
    portable_materialization: bool,
    closure: ClosureManifest,
    inventory: tuple[BlobRecord, ...],
    source_backup_manifest_sha256: str,
    migration_result_sha256: str | None,
    database_sha256: str,
    database_length: int,
    snapshot_tree_sha256: str,
    migration_lease_path: str | None,
    migration_lease_id: str | None,
    rebackup_lease_path: str | None,
    rebackup_lease_id: str | None,
) -> str:
    return hmac.new(
        _RECOVERY_BACKUP_INTEGRITY_SCOPE_SECRET,
        canonical_json_bytes(
            {
                "domain": "workspace_store.recovery_backup_integrity_scope.v1",
                "scope": _recovery_backup_integrity_scope_payload(
                    database=database,
                    cas_root=cas_root,
                    source_root_identity=source_root_identity,
                    portable_materialization=portable_materialization,
                    closure=closure,
                    inventory=inventory,
                    source_backup_manifest_sha256=source_backup_manifest_sha256,
                    migration_result_sha256=migration_result_sha256,
                    database_sha256=database_sha256,
                    database_length=database_length,
                    snapshot_tree_sha256=snapshot_tree_sha256,
                    migration_lease_path=migration_lease_path,
                    migration_lease_id=migration_lease_id,
                    rebackup_lease_path=rebackup_lease_path,
                    rebackup_lease_id=rebackup_lease_id,
                ),
            }
        ),
        hashlib.sha256,
    ).hexdigest()


def _issue_recovery_backup_integrity_scope(
    *,
    verified_backup_authority: object,
) -> _RecoveryBackupIntegrityScope:
    from .workspace_recovery import _VerifiedBackupIntegrityAuthority

    if type(verified_backup_authority) is not _VerifiedBackupIntegrityAuthority:
        raise TypeError(
            "recovery backup integrity scope requires exact Recovery authority"
        )
    verified_backup_authority.verify_issued()
    database = verified_backup_authority.database.resolve(strict=True)
    cas_root = verified_backup_authority.cas_root.resolve(strict=True)
    seal = _recovery_backup_integrity_scope_seal(
        database=database,
        cas_root=cas_root,
        source_root_identity=verified_backup_authority.source_root_identity,
        portable_materialization=(
            verified_backup_authority.portable_materialization
        ),
        closure=verified_backup_authority.closure,
        inventory=verified_backup_authority.inventory,
        source_backup_manifest_sha256=(
            verified_backup_authority.source_backup_manifest_sha256
        ),
        migration_result_sha256=verified_backup_authority.migration_result_sha256,
        database_sha256=verified_backup_authority.database_sha256,
        database_length=verified_backup_authority.database_length,
        snapshot_tree_sha256=verified_backup_authority.snapshot_tree_sha256,
        migration_lease_path=verified_backup_authority.migration_lease_path,
        migration_lease_id=verified_backup_authority.migration_lease_id,
        rebackup_lease_path=verified_backup_authority.rebackup_lease_path,
        rebackup_lease_id=verified_backup_authority.rebackup_lease_id,
    )
    return _RecoveryBackupIntegrityScope(
        database=database,
        cas_root=cas_root,
        source_root_identity=verified_backup_authority.source_root_identity,
        portable_materialization=(
            verified_backup_authority.portable_materialization
        ),
        closure=verified_backup_authority.closure,
        inventory=verified_backup_authority.inventory,
        source_backup_manifest_sha256=(
            verified_backup_authority.source_backup_manifest_sha256
        ),
        migration_result_sha256=verified_backup_authority.migration_result_sha256,
        database_sha256=verified_backup_authority.database_sha256,
        database_length=verified_backup_authority.database_length,
        snapshot_tree_sha256=verified_backup_authority.snapshot_tree_sha256,
        migration_lease_path=verified_backup_authority.migration_lease_path,
        migration_lease_id=verified_backup_authority.migration_lease_id,
        rebackup_lease_path=verified_backup_authority.rebackup_lease_path,
        rebackup_lease_id=verified_backup_authority.rebackup_lease_id,
        _issuer_token=_RECOVERY_BACKUP_INTEGRITY_SCOPE_TOKEN,
        _issuer_seal=seal,
    )


def _verified_live_canonical_authority(
    snapshot: CanonicalStateSnapshot,
) -> Mapping[str, Any]:
    """Return the exact current v2 authority binding for Mission genesis."""

    from .canonical_snapshot import verify_snapshot_current

    if type(snapshot) is not CanonicalStateSnapshot:
        raise TypeError(
            "Mission runtime initialization requires an exact CanonicalStateSnapshot"
        )
    if snapshot.authority_vector.source_class is not SourceClass.LIVE_CANONICAL:
        raise WorkspaceIntegrityError(
            "Mission runtime initialization requires live canonical authority"
        )
    failure = verify_snapshot_current(snapshot)
    if failure is not None:
        raise WorkspaceIntegrityError(
            "Mission runtime canonical snapshot is not current: "
            f"{failure.code}: {failure.message}"
        )
    authority = snapshot.authority_vector.to_mapping()
    if set(authority) != {
            "binding_version",
            "source_class",
            "canonical_state_path",
            "canonical_state_sha256",
            "source_commit",
    } or authority["source_commit"] is None:
        raise WorkspaceIntegrityError(
            "Mission runtime canonical snapshot lacks exact v2 release authority"
        )
    return authority


def _validated_current_canonical_authority_json(
    authority_json: str,
) -> Mapping[str, Any]:
    """Reject legacy or receipt-expanded authority in every current Store."""

    from .canonical_snapshot import CANONICAL_STATE_REPO_PATH

    try:
        authority = loads_strict_json_object(authority_json)
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise WorkspaceIntegrityError(
            "current canonical authority binding is not strict JSON"
        ) from exc
    if (
        canonical_payload(authority).text != authority_json
        or set(authority)
        != {
            "binding_version",
            "source_class",
            "canonical_state_path",
            "canonical_state_sha256",
            "source_commit",
        }
        or authority.get("binding_version") != 2
        or authority.get("source_class") != "live_canonical"
        or authority.get("canonical_state_path") != CANONICAL_STATE_REPO_PATH
        or not isinstance(authority.get("canonical_state_sha256"), str)
        or re.fullmatch(r"[0-9a-f]{64}", authority["canonical_state_sha256"])
        is None
        or not isinstance(authority.get("source_commit"), str)
        or re.fullmatch(r"[0-9a-f]{40}", authority["source_commit"]) is None
    ):
        raise WorkspaceIntegrityError(
            "current canonical authority must be the exact five-key v2 release binding"
        )
    return deep_freeze(authority)


class RevisionCommandFamily(str, Enum):
    """Closed semantic owners allowed to submit one exact writer command.

    The store deliberately knows only coarse persistence ownership.  The
    validating domain remains responsible for producing the research decision;
    the store only prevents a generic lease holder from selecting another
    domain's identity or auxiliary tables.
    """

    MISSION = "mission_controller"
    CAPTURE = "capture"
    CONTEXT = "context"
    SESSION = "session"
    CANDIDATE = "candidate"
    BRANCH = "branch"
    STRATEGY = "strategy"
    HOST = "host"
    EVIDENCE = "evidence"


class AuxiliaryTable(str, Enum):
    EXECUTIVE_EPOCH_EVENT = "executive_epoch_event"
    CONTINUATION_CHECKPOINT = "continuation_checkpoint"
    BLOB = "blob"
    RAW_CAPTURE = "raw_capture"
    RAW_CAPTURE_ARTIFACT = "raw_capture_artifact"
    EVIDENCE_CAPTURE_SOURCE = "evidence_capture_source"
    CAPTURE_SCOPE_ANNOTATION_REVISION = "capture_scope_annotation_revision"
    CAPTURE_SCOPE_ANNOTATION_HEAD = "capture_scope_annotation_head"
    EVIDENCE_ITEM_REVISION = "evidence_item_revision"
    EVIDENCE_ITEM_HEAD = "evidence_item_head"
    EVIDENCE_BLOB = "evidence_blob"
    PROVENANCE_EVENT = "provenance_event"
    INDEPENDENCE_DISCLOSURE = "independence_disclosure"
    EVIDENCE_RELATION = "evidence_relation"
    CLOSURE_MANIFEST = "closure_manifest"
    DELETION_DIRECTIVE = "deletion_directive"
    EVIDENCE_TOMBSTONE = "evidence_tombstone"
    RESERVATION = "reservation"
    SESSION_ATTEMPT_ALLOCATION = "session_attempt_allocation"
    SESSION_SETTLEMENT = "session_settlement"
    ATTEMPT_REFERENCE = "attempt_reference"
    OUTBOX_INTENT = "outbox_intent"
    INBOX_RECEIPT = "inbox_receipt"
    SESSION_ATTEMPT_BINDING = "session_attempt_binding"
    PREPARED_ATTEMPT_RECEIPT = "prepared_attempt_receipt"
    SESSION_ATTEMPT_DISPOSITION_TRANSITION = "session_attempt_disposition_transition"
    ATTEMPT_EVIDENCE_BINDING = "attempt_evidence_binding"
    ALERT_EVENT = "alert_event"
    ALERT_SCOPE = "alert_scope"
    ALERT_DELIVERY_INTENT = "alert_delivery_intent"
    ALERT_ACKNOWLEDGEMENT = "alert_acknowledgement"
    HOLD = "hold"
    HOLD_RESOLUTION = "hold_resolution"
    ADMISSION_CASE = "admission_case"
    ADMISSION_REVIEW = "admission_review"
    ADMISSION_DECISION = "admission_decision"
    ADMISSION_CANONICAL_TRANSACTION = "admission_canonical_transaction"
    CARD11_ACTIVATION_BINDING = "card11_activation_binding"
    CARD11_CAMPAIGN_OBSERVATION = "card11_campaign_observation"
    WORKSPACE_ROOT_CONTRACT_TRANSITION = "workspace_root_contract_transition"


def _writer_lease_seal(*, project_id: str, epoch: int, owner: str) -> str:
    return hmac.new(
        _WRITER_LEASE_ISSUER_SECRET,
        canonical_json_bytes(
            {
                "project_id": project_id,
                "epoch": epoch,
                "owner": owner,
            }
        ),
        hashlib.sha256,
    ).hexdigest()


@dataclass(frozen=True, slots=True, init=False)
class WriterLease:
    """Process-local capability for one exact durable active writer epoch."""

    project_id: str
    epoch: int
    owner: str
    _issuer_seal: str = field(repr=False, compare=False)

    def __init__(
        self,
        *,
        project_id: str,
        epoch: int,
        owner: str,
        issuer_token: object,
        issuer_seal: str,
    ) -> None:
        if issuer_token is not _WRITER_LEASE_ISSUER_TOKEN:
            raise TypeError("WriterLease values are issued only by WorkspaceStore")
        object.__setattr__(self, "project_id", project_id)
        object.__setattr__(self, "epoch", epoch)
        object.__setattr__(self, "owner", owner)
        object.__setattr__(self, "_issuer_seal", issuer_seal)
        self.verify_issued()

    def verify_issued(self) -> None:
        if (
            type(self) is not WriterLease
            or not isinstance(self.project_id, str)
            or not self.project_id
            or isinstance(self.epoch, bool)
            or not isinstance(self.epoch, int)
            or self.epoch < 1
            or not isinstance(self.owner, str)
            or not self.owner
            or not hmac.compare_digest(
                self._issuer_seal,
                _writer_lease_seal(
                    project_id=self.project_id,
                    epoch=self.epoch,
                    owner=self.owner,
                ),
            )
        ):
            raise StaleWriterError(
                "writer lease was not issued by the current Store process"
            )


def _issue_writer_lease(*, project_id: str, epoch: int, owner: str) -> WriterLease:
    return WriterLease(
        project_id=project_id,
        epoch=epoch,
        owner=owner,
        issuer_token=_WRITER_LEASE_ISSUER_TOKEN,
        issuer_seal=_writer_lease_seal(
            project_id=project_id,
            epoch=epoch,
            owner=owner,
        ),
    )


@dataclass(frozen=True, slots=True)
class RevisionWrite:
    object_id: TypedWorkspaceId
    payload: Mapping[str, Any]
    expected_revision: int | None = None
    created_session_id: str | None = None
    created_evidence_id: str | None = None
    authorization: Mapping[str, Any] = field(default_factory=dict)
    terminal_history: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "payload", deep_freeze(self.payload))
        object.__setattr__(self, "authorization", deep_freeze(self.authorization))
        object.__setattr__(self, "terminal_history", deep_freeze(self.terminal_history))
        if self.expected_revision is not None and (
            not isinstance(self.expected_revision, int)
            or isinstance(self.expected_revision, bool)
            or self.expected_revision <= 0
        ):
            raise ValueError("expected_revision must be positive or None")


@dataclass(frozen=True, slots=True)
class AuxiliaryWrite:
    """One allowlisted append-only row; it never carries caller SQL."""

    table: AuxiliaryTable
    values: Mapping[str, Any]

    def __post_init__(self) -> None:
        object.__setattr__(self, "table", AuxiliaryTable(self.table))
        if not isinstance(self.values, Mapping):
            raise TypeError("auxiliary values must be a mapping")
        object.__setattr__(self, "values", deep_freeze(self.values))


@dataclass(frozen=True, slots=True)
class EvidenceHeadAdvance:
    evidence_id: str
    target_revision: int
    target_payload_digest: str
    expected_revision: int | None = None
    expected_payload_digest: str | None = None

    def __post_init__(self) -> None:
        _require_text(self.evidence_id, "evidence_id")
        if self.target_revision <= 0:
            raise ValueError("target_revision must be positive")
        for name, value in (
            ("target_payload_digest", self.target_payload_digest),
            ("expected_payload_digest", self.expected_payload_digest),
        ):
            if value is not None and (
                len(value) != 64
                or any(character not in "0123456789abcdef" for character in value)
            ):
                raise ValueError(f"{name} must be a lowercase SHA-256 digest")
        if (self.expected_revision is None) != (self.expected_payload_digest is None):
            raise ValueError(
                "expected Evidence revision and digest must be supplied together"
            )
        expected_target = (
            1 if self.expected_revision is None else self.expected_revision + 1
        )
        if self.target_revision != expected_target:
            raise ValueError("Evidence head advancement must be contiguous")


_SUCCESSOR_LOCAL_PROJECT_COMMIT_SENTINEL = 0
_SUCCESSOR_LOCAL_ROOT_DIGEST_SENTINEL = "0" * 64
_RAW_CAPTURE_CANONICAL_AUTHORITY_SENTINEL = "0" * 64
_EVIDENCE_MEANING_COMMAND_KIND = "commit_evidence_meaning_revision"
_CANDIDATE_A1_TRIAGE_COMMAND_KIND = "commit_candidate_a1_triage_revision"
_ADMISSION_CASE_COMMAND_KIND = "commit_complete_claim_admission_case"
_ADMISSION_REVIEW_COMMAND_KIND = "commit_complete_claim_admission_review"
_ADMISSION_DECISION_COMMAND_KIND = "commit_complete_claim_admission_decision"
_ADMISSION_COMMAND_KINDS = frozenset(
    {
        _ADMISSION_CASE_COMMAND_KIND,
        _ADMISSION_REVIEW_COMMAND_KIND,
        _ADMISSION_DECISION_COMMAND_KIND,
    }
)
_EVIDENCE_REVISION_COMMAND_KINDS = frozenset(
    {
        _EVIDENCE_MEANING_COMMAND_KIND,
        _CANDIDATE_A1_TRIAGE_COMMAND_KIND,
        *_ADMISSION_COMMAND_KINDS,
    }
)
_SUCCESSOR_STORAGE_COMMAND_KINDS = frozenset(
    {
        "authorize_executive_epoch",
        "bind_executive_epoch",
        "checkpoint_executive_epoch",
        "fail_executive_epoch_before_checkpoint",
        "commit_raw_capture",
        *_EVIDENCE_REVISION_COMMAND_KINDS,
        "commit_capture_scope_annotation_revision",
        "commit_context_revision",
        "commit_formal_session_revision",
        "initialize_direct_mission_genesis",
        "migrate_mission_model_policy",
        "reauthorize_mission_revision",
        "fence_mission_revision",
        "commit_candidate_revision",
        "commit_branch_revision",
        "commit_strategy_revision",
    }
)
DIRECT_MISSION_GENESIS_SCHEMA_VERSION = (
    "mathematical_research.direct_mission_genesis.v1"
)
_DIRECT_MISSION_GENESIS_KEYS = {
    "schema_version",
    "kind",
    "project_id",
    "authority",
    "mission",
    "opening_branch",
    "strategy",
}
_DIRECT_MISSION_GENESIS_AUTHORITY_KEYS = {
    "project_id",
    "coordination_epoch",
    "authorization_id",
    "expires_at",
}
_DIRECT_MISSION_GENESIS_MISSION_KEYS = {
    "mission_id",
    "revision",
    "project_id",
    "coordination_epoch",
    "authorization_id",
    "control_revision",
    "lifecycle",
    "fence_reason",
    "fenced_at",
    "autonomous",
    "effective",
    "strategy_ids",
    "purpose",
    "execution_policy",
}


def _direct_genesis_owner_references(value: Any) -> tuple[Mapping[str, Any], ...]:
    references: list[Mapping[str, Any]] = []

    def visit(item: Any) -> None:
        if isinstance(item, Mapping):
            if set(item) == {
                "kind",
                "identity",
                "revision",
                "payload_sha256",
            }:
                references.append(item)
                return
            for child in item.values():
                visit(child)
        elif isinstance(item, Sequence) and not isinstance(
            item, (str, bytes, bytearray)
        ):
            for child in item:
                visit(child)

    visit(value)
    return tuple(references)


def _validated_direct_mission_genesis_seed(
    seed: Mapping[str, Any],
    *,
    project_id: str,
    mission_id: str,
) -> Mapping[str, Any]:
    """Validate one closed direct-owner genesis without constructing an aggregate."""

    from .mission_frontier import BranchRevision, StrategyRevision

    if not isinstance(seed, Mapping):
        raise TypeError("direct Mission genesis seed must be a mapping")
    document = deep_thaw(seed)
    if set(document) != _DIRECT_MISSION_GENESIS_KEYS:
        raise ValueError("direct Mission genesis seed has the wrong closed shape")
    if (
        document["schema_version"] != DIRECT_MISSION_GENESIS_SCHEMA_VERSION
        or document["kind"] != "direct_mission_genesis"
    ):
        raise ValueError("direct Mission genesis seed schema or kind is unsupported")
    project_id = _require_text(project_id, "project_id")
    mission_id = _require_text(mission_id, "mission_id")
    if document["project_id"] != project_id:
        raise ValueError("direct Mission genesis seed belongs to another project")

    authority = document["authority"]
    if not isinstance(authority, Mapping) or set(authority) != (
        _DIRECT_MISSION_GENESIS_AUTHORITY_KEYS
    ):
        raise ValueError("direct Mission genesis authority has the wrong closed shape")
    for authority_field in (
        "project_id",
        "coordination_epoch",
        "authorization_id",
    ):
        _require_text(
            authority[authority_field],
            f"authority.{authority_field}",
        )
    expires_at = authority["expires_at"]
    if expires_at is not None:
        expires_at = _require_text(expires_at, "authority.expires_at")
        try:
            parsed_expiry = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(
                "direct Mission genesis authority expiry is not ISO-8601"
            ) from exc
        if parsed_expiry.tzinfo is None:
            raise ValueError(
                "direct Mission genesis authority expiry must include a timezone"
            )

    mission = document["mission"]
    if not isinstance(mission, Mapping) or set(mission) != (
        _DIRECT_MISSION_GENESIS_MISSION_KEYS
    ):
        raise ValueError("direct Mission genesis Mission has the wrong closed shape")
    contract = successor_mission_contract(
        {
            "purpose": mission["purpose"],
            "execution_policy": mission["execution_policy"],
        }
    )
    if canonical_json_bytes(contract) != canonical_json_bytes(
        {
            "purpose": mission["purpose"],
            "execution_policy": mission["execution_policy"],
        }
    ):
        raise ValueError("direct Mission genesis policy is not canonical")
    direct_mission_fence_successor(
        mission,
        fenced_at="2000-01-01T00:00:00Z",
    )

    branch = document["opening_branch"]
    strategy = document["strategy"]
    branch_payload = canonical_payload(branch)
    strategy_payload = canonical_payload(strategy)
    branch_record = BranchRevision(branch, branch_payload.sha256)
    strategy_record = StrategyRevision(strategy, strategy_payload.sha256)
    normalized_branch = branch_record.document
    normalized_strategy = strategy_record.document
    strategy_id = _require_text(
        normalized_strategy["strategy_id"], "strategy.strategy_id"
    )
    branch_id = _require_text(normalized_branch["branch_id"], "branch.branch_id")
    coordination_epoch = _require_text(
        mission["coordination_epoch"], "mission.coordination_epoch"
    )
    authorization_id = _require_text(
        mission["authorization_id"], "mission.authorization_id"
    )
    if (
        mission["mission_id"] != mission_id
        or mission["project_id"] != project_id
        or mission["revision"] != 1
        or mission["lifecycle"] != "active"
        or mission["effective"] is not True
        or mission["autonomous"] is not True
        or tuple(mission["strategy_ids"]) != (strategy_id,)
        or authority["project_id"] != project_id
        or authority["coordination_epoch"] != coordination_epoch
        or authority["authorization_id"] != authorization_id
        or normalized_branch["project_id"] != project_id
        or normalized_branch["mission_id"] != mission_id
        or normalized_strategy["project_id"] != project_id
        or normalized_strategy["mission_id"] != mission_id
        or normalized_strategy["mission_continuation"] != "continue"
        or not normalized_strategy["selected_bets"]
    ):
        raise ValueError(
            "direct Mission genesis project, Mission, Branch, Strategy, authority, "
            "or opening-continuation binding is invalid"
        )
    if _direct_genesis_owner_references(normalized_branch):
        raise ValueError(
            "direct Mission genesis opening Branch cannot cite absent owner revisions"
        )
    expected_branch_reference = {
        "kind": "branch",
        "identity": branch_id,
        "revision": 1,
        "payload_sha256": branch_payload.sha256,
    }
    strategy_references = _direct_genesis_owner_references(normalized_strategy)
    if not strategy_references or any(
        canonical_json_bytes(reference)
        != canonical_json_bytes(expected_branch_reference)
        for reference in strategy_references
    ):
        raise ValueError(
            "direct Mission genesis Strategy must cite only its exact revision-1 "
            "opening Branch"
        )
    return deep_freeze(
        {
            "schema_version": DIRECT_MISSION_GENESIS_SCHEMA_VERSION,
            "kind": "direct_mission_genesis",
            "project_id": project_id,
            "authority": deep_thaw(authority),
            "mission": {
                **deep_thaw(mission),
                **deep_thaw(contract),
            },
            "opening_branch": deep_thaw(normalized_branch),
            "strategy": deep_thaw(normalized_strategy),
        }
    )


_SUCCESSOR_DIRECT_OWNER_SPECS: Mapping[
    IdentityKind,
    tuple[RevisionCommandFamily, str, str],
] = MappingProxyType(
    {
        IdentityKind.MISSION: (
            RevisionCommandFamily.MISSION,
            "fence_mission_revision",
            "mission_id",
        ),
        IdentityKind.SESSION: (
            RevisionCommandFamily.SESSION,
            "commit_formal_session_revision",
            "session_id",
        ),
        IdentityKind.CANDIDATE: (
            RevisionCommandFamily.CANDIDATE,
            "commit_candidate_revision",
            "candidate_id",
        ),
        IdentityKind.BRANCH: (
            RevisionCommandFamily.BRANCH,
            "commit_branch_revision",
            "branch_id",
        ),
        IdentityKind.STRATEGY: (
            RevisionCommandFamily.STRATEGY,
            "commit_strategy_revision",
            "strategy_id",
        ),
    }
)


def _successor_projection_digest(
    writes: Sequence[RevisionWrite],
    auxiliary_writes: Sequence[AuxiliaryWrite],
    evidence_head_advances: Sequence[EvidenceHeadAdvance],
) -> str:
    return canonical_payload(
        {
            "writes": [
                {
                    "object": item.object_id.key,
                    "expected_revision": item.expected_revision,
                    "payload": item.payload,
                    "authorization": item.authorization,
                    "terminal_history": item.terminal_history,
                    "created_session_id": item.created_session_id,
                    "created_evidence_id": item.created_evidence_id,
                }
                for item in writes
            ],
            "auxiliary_writes": [
                {"table": item.table.value, "values": item.values}
                for item in auxiliary_writes
            ],
            "evidence_head_advances": [
                {
                    "evidence_id": item.evidence_id,
                    "target_revision": item.target_revision,
                    "target_payload_digest": item.target_payload_digest,
                    "expected_revision": item.expected_revision,
                    "expected_payload_digest": item.expected_payload_digest,
                }
                for item in evidence_head_advances
            ],
        }
    ).sha256


@dataclass(frozen=True, slots=True)
class _SuccessorStorageCommandSource:
    """Exact typed projection for one direct Mission target-local owner command."""

    family: RevisionCommandFamily
    command_kind: str
    request_digest: str
    projection_digest: str
    semantic_payload: Mapping[str, Any]
    executive_epoch_id: str | None
    target_head_key: str | None
    expected_target_revision: int | None
    expected_target_payload_digest: str | None
    dependency_heads: tuple[tuple[str, int, str], ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "family", RevisionCommandFamily(self.family))
        if self.family not in {
            RevisionCommandFamily.CAPTURE,
            RevisionCommandFamily.CONTEXT,
            RevisionCommandFamily.SESSION,
            RevisionCommandFamily.MISSION,
            RevisionCommandFamily.CANDIDATE,
            RevisionCommandFamily.BRANCH,
            RevisionCommandFamily.STRATEGY,
            RevisionCommandFamily.HOST,
            RevisionCommandFamily.EVIDENCE,
        }:
            raise ValueError("successor storage command has the wrong owner family")
        if self.command_kind not in _SUCCESSOR_STORAGE_COMMAND_KINDS:
            raise ValueError("successor storage command kind is not closed")
        if self.command_kind == "commit_raw_capture":
            if self.executive_epoch_id is not None:
                _require_text(self.executive_epoch_id, "executive_epoch_id")
        elif self.command_kind in {
            "initialize_direct_mission_genesis",
            "migrate_mission_model_policy",
            "reauthorize_mission_revision",
        }:
            if self.executive_epoch_id is not None:
                raise ValueError(
                    "operator-owned Mission command cannot belong to an Executive Epoch"
                )
        else:
            _require_text(self.executive_epoch_id, "executive_epoch_id")
        for label, digest in (
            ("request", self.request_digest),
            ("projection", self.projection_digest),
        ):
            if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
                raise ValueError(f"successor {label} digest must be lowercase SHA-256")
        object.__setattr__(self, "semantic_payload", deep_freeze(self.semantic_payload))
        if (self.expected_target_revision is None) != (
            self.expected_target_payload_digest is None
        ):
            raise ValueError(
                "successor target revision and digest must be supplied together"
            )
        if (
            self.expected_target_revision is not None
            and self.expected_target_revision < 1
        ):
            raise ValueError("successor expected target revision must be positive")
        if (
            self.expected_target_payload_digest is not None
            and re.fullmatch(r"[0-9a-f]{64}", self.expected_target_payload_digest)
            is None
        ):
            raise ValueError(
                "successor expected target digest must be lowercase SHA-256"
            )
        if self.target_head_key is None and (
            self.expected_target_revision is not None
            or self.expected_target_payload_digest is not None
        ):
            raise ValueError(
                "headless successor command cannot carry target expectations"
            )
        normalized: list[tuple[str, int, str]] = []
        for key, revision, digest in self.dependency_heads:
            _validate_successor_head_key(key)
            if revision < 1 or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
                raise ValueError("successor dependency head binding is invalid")
            normalized.append((key, revision, digest))
        if len({item[0] for item in normalized}) != len(normalized):
            raise ValueError(
                "successor dependency heads cannot contain duplicate owners"
            )
        if self.target_head_key is not None:
            _validate_successor_head_key(self.target_head_key)
            if self.target_head_key in {item[0] for item in normalized}:
                raise ValueError("successor target cannot repeat as a dependency")
        object.__setattr__(self, "dependency_heads", tuple(sorted(normalized)))

    def to_payload(self) -> Mapping[str, Any]:
        return {
            "family": self.family.value,
            "command_kind": self.command_kind,
            "request_digest": self.request_digest,
            "projection_digest": self.projection_digest,
            "semantic_payload": self.semantic_payload,
            "executive_epoch_id": self.executive_epoch_id,
            "target_head_key": self.target_head_key,
            "expected_target_revision": self.expected_target_revision,
            "expected_target_payload_digest": self.expected_target_payload_digest,
            "dependency_heads": [list(item) for item in self.dependency_heads],
        }


_REVISION_COMMAND_AUTHORITY_SEAL = object()
_REVISION_COMMAND_AUTHORITY_KEY = os.urandom(32)


@dataclass(frozen=True, slots=True)
class RevisionCommandAuthority:
    """Opaque internal-package capability for one exact persistence envelope.

    Construction is sealed to this module.  This is an internal Python package
    boundary, not a hostile-code sandbox: callers outside the validating domain
    must not import the underscored issuer.
    """

    family: RevisionCommandFamily
    source: object = field(repr=False, compare=False)
    source_kind: str
    source_digest: str
    envelope_digest: str
    required_head_digests: tuple[tuple[str, str], ...]
    mission_snapshot_before_digest: str | None
    mission_snapshot_before_json: str | None
    mission_snapshot_after_digest: str | None
    mission_snapshot_after_json: str | None
    bound_root_identity: str
    _seal: object = field(repr=False, compare=False)
    _issuance_tag: bytes | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        object.__setattr__(self, "family", RevisionCommandFamily(self.family))
        if self._seal is not _REVISION_COMMAND_AUTHORITY_SEAL:
            raise TypeError(
                "RevisionCommandAuthority is issued only by a validating domain path"
            )
        _require_text(self.source_kind, "authority source_kind")
        _require_text(self.bound_root_identity, "authority bound_root_identity")
        for label, value in (
            ("authority source_digest", self.source_digest),
            ("authority envelope_digest", self.envelope_digest),
        ):
            if len(value) != 64 or any(
                character not in "0123456789abcdef" for character in value
            ):
                raise ValueError(f"{label} must be a lowercase SHA-256 digest")
        normalized: list[tuple[str, str]] = []
        for object_key, digest in self.required_head_digests:
            TypedWorkspaceId.parse(object_key)
            if len(digest) != 64 or any(
                character not in "0123456789abcdef" for character in digest
            ):
                raise ValueError("required head digest must be lowercase SHA-256")
            normalized.append((object_key, digest))
        if len(normalized) != len(set(normalized)):
            raise ValueError("required head bindings cannot contain duplicates")
        object.__setattr__(self, "required_head_digests", tuple(sorted(normalized)))
        for label, digest, payload in (
            (
                "before",
                self.mission_snapshot_before_digest,
                self.mission_snapshot_before_json,
            ),
            (
                "after",
                self.mission_snapshot_after_digest,
                self.mission_snapshot_after_json,
            ),
        ):
            if (digest is None) != (payload is None):
                raise ValueError(
                    f"Mission snapshot {label} digest and JSON must be supplied together"
                )
            if digest is None:
                continue
            if len(digest) != 64 or any(
                character not in "0123456789abcdef" for character in digest
            ):
                raise ValueError(
                    f"Mission snapshot {label} digest must be lowercase SHA-256"
                )
            parsed = loads_strict_json_object(payload)
            canonical = canonical_payload(parsed)
            if canonical.text != payload or canonical.sha256 != digest:
                raise ValueError(
                    f"Mission snapshot {label} is not exact canonical JSON"
                )

    def verify_issued(self) -> None:
        if type(self) is not RevisionCommandAuthority:
            raise WorkspaceIntegrityError(
                "revision command authority subclasses have no authority"
            )
        source_kind, source_digest = _typed_command_source_binding(
            self.family,
            self.source,
        )
        if source_kind != self.source_kind or source_digest != self.source_digest:
            raise WorkspaceIntegrityError(
                "revision command authority typed source changed after issuance"
            )
        expected = _revision_command_authority_tag(self)
        if (
            self._seal is not _REVISION_COMMAND_AUTHORITY_SEAL
            or self._issuance_tag is None
            or not hmac.compare_digest(self._issuance_tag, expected)
        ):
            raise WorkspaceIntegrityError(
                "revision command authority issuance seal is absent or stale"
            )


def _revision_command_authority_tag(
    authority: RevisionCommandAuthority,
) -> bytes:
    return hmac.new(
        _REVISION_COMMAND_AUTHORITY_KEY,
        canonical_json_bytes(
            {
                "family": authority.family.value,
                "source_kind": authority.source_kind,
                "source_digest": authority.source_digest,
                "envelope_digest": authority.envelope_digest,
                "required_head_digests": [
                    list(item) for item in authority.required_head_digests
                ],
                "mission_snapshot_before_digest": (
                    authority.mission_snapshot_before_digest
                ),
                "mission_snapshot_before_json": authority.mission_snapshot_before_json,
                "mission_snapshot_after_digest": (
                    authority.mission_snapshot_after_digest
                ),
                "mission_snapshot_after_json": authority.mission_snapshot_after_json,
                "bound_root_identity": authority.bound_root_identity,
            }
        ),
        hashlib.sha256,
    ).digest()


@dataclass(frozen=True, slots=True)
class StoredRevision:
    reference: RevisionRef
    payload: Mapping[str, Any]
    payload_digest: str
    predecessor_revision: int | None
    created_actor: str
    created_at: str


@dataclass(frozen=True, slots=True)
class CommandOutcome:
    command_id: str
    writer_epoch: int
    replayed: bool
    project_commit: int
    root_digest: str
    transition_digest: str
    changed_heads: tuple[RevisionRef, ...]
    result: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class AdmittedResultRebindResult:
    """Exact readback of one inactive canonical-authority rebind."""

    mission_id: str
    project_id: str
    workspace_root: str
    selected_release_sha: str
    admission_decision_id: str
    admission_decision_digest: str
    source_canonical_authority_digest: str
    target_canonical_authority_digest: str
    predecessor_checkpoint_ref: str
    project_commit: int
    root_digest: str
    transition_digest: str
    idempotent: bool
    successor_admitted: bool = False

    def to_mapping(self) -> Mapping[str, Any]:
        return MappingProxyType(
            {
                "schema_version": (
                    "mathematical_research.admitted_result_rebind_result.v1"
                ),
                "mission_id": self.mission_id,
                "project_id": self.project_id,
                "workspace_root": self.workspace_root,
                "selected_release_sha": self.selected_release_sha,
                "admission_decision_ref": {
                    "id": self.admission_decision_id,
                    "digest_sha256": self.admission_decision_digest,
                },
                "source_canonical_authority_digest": (
                    self.source_canonical_authority_digest
                ),
                "target_canonical_authority_digest": (
                    self.target_canonical_authority_digest
                ),
                "predecessor_checkpoint_ref": self.predecessor_checkpoint_ref,
                "successor_admitted": self.successor_admitted,
                "project_commit": self.project_commit,
                "idempotent": self.idempotent,
            }
        )




@dataclass(frozen=True, slots=True)
class WorkspaceIntegrityReport:
    project_id: str
    schema_version: int
    current_writer_epoch: int | None
    current_project_commit: int
    current_root_digest: str
    transition_head_digest: str | None
    revision_count: int
    command_count: int
    journal_count: int


@dataclass(frozen=True, slots=True)
class WorkspaceBackupReport:
    target: Path
    project_id: str
    root_identity: str
    canonical_authority_digest: str
    current_writer_epoch: int | None
    writer_epoch_high_watermark: int
    project_commit: int
    root_digest: str
    transition_head_digest: str | None
    schema_version: int
    operating_mode: str
    root_digest_version: int
    migration_digest: str
    schema_object_digest: str
    backup_sha256: str
    byte_length: int
    created_at: str




@dataclass(frozen=True, slots=True)
class CandidateA1StoreBinding:
    """Store-issued exact Candidate-to-incumbent-A1 persistence binding."""

    project_id: str
    root_identity: str
    project_commit: int
    root_digest: str
    canonical_authority_digest: str
    candidate_id: str
    candidate_revision: int
    candidate_digest: str
    package_digest: str
    intake_id: str
    evidence_id: str
    evidence_revision: int
    evidence_payload_digest: str
    artifact_digest: str
    closure_id: str
    closure_digest: str
    alert_id: str
    hold_id: str
    scope: tuple[str, ...]
    hold_lifecycle: str
    triage_disposition: str | None
    triage_evidence_id: str | None
    triage_evidence_revision: int | None
    triage_evidence_payload_digest: str | None
    triage_record: Mapping[str, Any] | None
    triage_source: Mapping[str, Any] | None
    admission_decision_id: str | None
    admission_decision_digest: str | None
    admitted_result: Mapping[str, Any] | None
    admission_rejection: Mapping[str, Any] | None
    admission_project_commit: int | None
    admission_transition_digest: str | None
    resolution_id: str | None
    resolution_authorization: Mapping[str, Any] | None
    resolution: Mapping[str, Any] | None
    resolution_digest: str | None
    canonical_effect: str = "none"
    mathematical_effect: str = "none"
    _issuance_tag: bytes | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        object.__setattr__(self, "scope", tuple(self.scope))
        if self.resolution_authorization is not None:
            object.__setattr__(
                self,
                "resolution_authorization",
                deep_freeze(self.resolution_authorization),
            )
        if self.resolution is not None:
            object.__setattr__(self, "resolution", deep_freeze(self.resolution))
        if self.triage_record is not None:
            object.__setattr__(
                self,
                "triage_record",
                deep_freeze(self.triage_record),
            )
        if self.triage_source is not None:
            object.__setattr__(
                self,
                "triage_source",
                deep_freeze(self.triage_source),
            )
        if self.admitted_result is not None:
            object.__setattr__(
                self,
                "admitted_result",
                deep_freeze(self.admitted_result),
            )
        if self.admission_rejection is not None:
            object.__setattr__(
                self,
                "admission_rejection",
                deep_freeze(self.admission_rejection),
            )
        for label, value in (
            ("root digest", self.root_digest),
            ("canonical authority", self.canonical_authority_digest),
            ("Candidate", self.candidate_digest),
            ("package", self.package_digest),
            ("Evidence payload", self.evidence_payload_digest),
            ("artifact", self.artifact_digest),
            ("closure", self.closure_digest),
        ):
            if (
                not isinstance(value, str)
                or re.fullmatch(r"[0-9a-f]{64}", value) is None
            ):
                raise ValueError(f"{label} digest must be lowercase SHA-256")
        if self.artifact_digest != self.candidate_digest:
            raise ValueError("A1 artifact must be the exact Candidate document bytes")
        if self.candidate_revision < 1 or self.evidence_revision < 1:
            raise ValueError("Candidate and Evidence revisions must be positive")
        if self.hold_lifecycle not in {"open", "resolved"}:
            raise ValueError("Candidate A1 lifecycle must be open or resolved")
        has_resolution = self.resolution_id is not None
        admission_decision_values = (
            self.admission_decision_id,
            self.admission_decision_digest,
        )
        admitted_result_values = (
            self.admitted_result,
            self.admission_project_commit,
            self.admission_transition_digest,
        )
        has_admission = self.admission_decision_id is not None
        has_admitted_result = self.admitted_result is not None
        has_admission_rejection = self.admission_rejection is not None
        if any(
            (value is None) != (not has_admission)
            for value in admission_decision_values
        ):
            raise ValueError("Candidate A1 Admission Decision fields are not exact")
        if any(
            (value is None) != (not has_admitted_result)
            for value in admitted_result_values
        ):
            raise ValueError("Candidate A1 admitted-result fields are not exact")
        if has_admission != (has_admitted_result or has_admission_rejection) or (
            has_admitted_result and has_admission_rejection
        ):
            raise ValueError("Candidate A1 Admission terminal kind is not exact")
        triage_values = (
            self.triage_disposition,
            self.triage_evidence_id,
            self.triage_evidence_revision,
            self.triage_evidence_payload_digest,
            self.triage_record,
            self.triage_source,
        )
        has_triage = self.triage_disposition is not None
        if any((value is None) != (not has_triage) for value in triage_values):
            raise ValueError("Candidate A1 triage fields are not exact")
        if has_resolution and (has_triage or has_admission):
            raise ValueError(
                "Candidate A1 cannot combine retired resolution with current Admission"
            )
        triage_invalidated = self.triage_disposition == CANDIDATE_A1_TRIAGE_INVALIDATED
        if (self.hold_lifecycle == "resolved") != (
            has_resolution or triage_invalidated or has_admission
        ) or any(
            (value is None) != (not has_resolution)
            for value in (
                self.resolution_authorization,
                self.resolution,
                self.resolution_digest,
            )
        ):
            raise ValueError("Candidate A1 resolution fields are not exact")
        if has_triage:
            if self.triage_disposition not in {
                CANDIDATE_A1_TRIAGE_INVALIDATED,
                CANDIDATE_A1_TRIAGE_ADMISSION_READY,
            }:
                raise ValueError("Candidate A1 triage disposition is not closed")
            if self.triage_evidence_revision != 1:
                raise ValueError("Candidate A1 triage revision must be exactly 1")
            if (
                not isinstance(self.triage_evidence_payload_digest, str)
                or re.fullmatch(r"[0-9a-f]{64}", self.triage_evidence_payload_digest)
                is None
            ):
                raise ValueError("Candidate A1 triage digest is invalid")
            expected_id = candidate_a1_triage_evidence_id(
                candidate_id=self.candidate_id,
                candidate_revision=self.candidate_revision,
                candidate_digest_sha256=self.candidate_digest,
            )
            if self.triage_evidence_id != expected_id:
                raise ValueError("Candidate A1 triage Evidence identity is stale")
            record = self.triage_record
            assert record is not None
            evidence = EvidenceItemRevision(
                evidence_id=str(record["evidence_id"]),
                revision=int(record["revision"]),
                subtype=str(record["subtype"]),
                subject=record["subject"],
                exact_scope=str(record["exact_scope"]),
                rigor=str(record["rigor"]),
                limitations=tuple(str(item) for item in record["limitations"]),
                non_inferences=tuple(str(item) for item in record["non_inferences"]),
                security_classification=str(record["security_classification"]),
                retention=str(record["retention"]),
                blob_roles=tuple(
                    (str(item[0]), str(item[1])) for item in record["blob_roles"]
                ),
                availability_state=str(record["availability_state"]),
                canonical_effect=str(record["canonical_effect"]),
            )
            triage = candidate_a1_triage_from_evidence(evidence)
            if (
                triage.disposition != self.triage_disposition
                or triage.payload_digest != self.triage_evidence_payload_digest
            ):
                raise ValueError("Candidate A1 triage readback is stale")
        if has_admitted_result:
            admitted = self.admitted_result
            assert admitted is not None
            decision_ref = admitted.get("admission_decision_ref")
            candidate_ref = admitted.get("candidate_ref")
            if (
                self.triage_disposition != CANDIDATE_A1_TRIAGE_ADMISSION_READY
                or set(admitted)
                != {
                    "target",
                    "disposition",
                    "theorem_or_counterexample_claim",
                    "candidate_ref",
                    "admission_decision_ref",
                }
                or admitted.get("target") != "riemann_hypothesis"
                or admitted.get("disposition") not in {"proved", "disproved"}
                or not isinstance(candidate_ref, Mapping)
                or set(candidate_ref)
                != {
                    "mission_id",
                    "candidate_id",
                    "revision",
                    "digest_sha256",
                }
                or not isinstance(candidate_ref.get("mission_id"), str)
                or not candidate_ref["mission_id"]
                or candidate_ref.get("candidate_id") != self.candidate_id
                or candidate_ref.get("revision") != self.candidate_revision
                or candidate_ref.get("digest_sha256") != self.candidate_digest
                or not isinstance(decision_ref, Mapping)
                or decision_ref
                != {
                    "decision_id": self.admission_decision_id,
                    "digest_sha256": self.admission_decision_digest,
                }
                or not isinstance(self.admission_decision_digest, str)
                or re.fullmatch(
                    r"[0-9a-f]{64}", self.admission_decision_digest
                )
                is None
                or not isinstance(self.admission_project_commit, int)
                or isinstance(self.admission_project_commit, bool)
                or self.admission_project_commit < 1
                or not isinstance(self.admission_transition_digest, str)
                or re.fullmatch(
                    r"[0-9a-f]{64}", self.admission_transition_digest
                )
                is None
            ):
                raise ValueError("Candidate A1 Admission terminal binding is stale")
        if has_admission_rejection:
            rejection = self.admission_rejection
            assert rejection is not None
            candidate_ref = rejection.get("candidate_ref")
            decision_ref = rejection.get("admission_decision_ref")
            objections = rejection.get("objections")
            cited_basis = rejection.get("cited_basis")
            try:
                normalized_cited_basis = tuple(
                    AdmissionOwnerRevisionRef.from_payload(item)
                    for item in cited_basis
                )
            except (TypeError, ValueError):
                normalized_cited_basis = ()
            if (
                self.triage_disposition != CANDIDATE_A1_TRIAGE_ADMISSION_READY
                or set(rejection)
                != {
                    "disposition",
                    "candidate_ref",
                    "admission_decision_ref",
                    "objections",
                    "cited_basis",
                }
                or rejection.get("disposition") != "independently_invalidated"
                or not isinstance(candidate_ref, Mapping)
                or set(candidate_ref)
                != {
                    "mission_id",
                    "candidate_id",
                    "revision",
                    "digest_sha256",
                }
                or not isinstance(candidate_ref.get("mission_id"), str)
                or not candidate_ref["mission_id"]
                or candidate_ref.get("candidate_id") != self.candidate_id
                or candidate_ref.get("revision") != self.candidate_revision
                or candidate_ref.get("digest_sha256") != self.candidate_digest
                or decision_ref
                != {
                    "decision_id": self.admission_decision_id,
                    "digest_sha256": self.admission_decision_digest,
                }
                or not isinstance(objections, (list, tuple))
                or not objections
                or any(
                    not isinstance(item, Mapping)
                    or set(item)
                    != {"exact_objection", "affected_scope", "materiality_basis"}
                    or any(
                        not isinstance(item[key], str) or not item[key].strip()
                        for key in (
                            "exact_objection",
                            "affected_scope",
                            "materiality_basis",
                        )
                    )
                    for item in objections
                )
                or not isinstance(cited_basis, (list, tuple))
                or not cited_basis
                or len(normalized_cited_basis) != len(cited_basis)
                or normalized_cited_basis != tuple(sorted(normalized_cited_basis))
                or len(normalized_cited_basis) != len(set(normalized_cited_basis))
                or not isinstance(self.admission_decision_digest, str)
                or re.fullmatch(r"[0-9a-f]{64}", self.admission_decision_digest)
                is None
            ):
                raise ValueError("Candidate A1 Admission rejection binding is stale")
        if has_resolution:
            if set(self.resolution_authorization or {}) != {
                "command_request_digest",
                "principal_id",
                "review_context_id",
                "resolution_authorization_digest",
            }:
                raise ValueError("Candidate A1 resolution authorization is incomplete")
            for key in (
                "command_request_digest",
                "resolution_authorization_digest",
            ):
                value = self.resolution_authorization[key]
                if (
                    not isinstance(value, str)
                    or re.fullmatch(r"[0-9a-f]{64}", value) is None
                ):
                    raise ValueError(
                        "Candidate A1 resolution authorization digest is invalid"
                    )
            for key in ("principal_id", "review_context_id"):
                _require_text(
                    self.resolution_authorization[key],
                    f"Candidate A1 resolution {key}",
                )
            expected = _digest(
                canonical_json_bytes(
                    {
                        "resolution_id": self.resolution_id,
                        "authorization": deep_thaw(self.resolution_authorization),
                        "resolution": deep_thaw(self.resolution),
                    }
                )
            )
            if self.resolution_digest != expected:
                raise ValueError("Candidate A1 resolution digest is stale")
        if self.canonical_effect != "none" or self.mathematical_effect != "none":
            raise ValueError("Candidate A1 binding remains proof-neutral")

    def to_mapping(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "root_identity": self.root_identity,
            "project_commit": self.project_commit,
            "root_digest": self.root_digest,
            "canonical_authority_digest": self.canonical_authority_digest,
            "candidate_id": self.candidate_id,
            "candidate_revision": self.candidate_revision,
            "candidate_digest": self.candidate_digest,
            "package_digest": self.package_digest,
            "intake_id": self.intake_id,
            "evidence_id": self.evidence_id,
            "evidence_revision": self.evidence_revision,
            "evidence_payload_digest": self.evidence_payload_digest,
            "artifact_digest": self.artifact_digest,
            "closure_id": self.closure_id,
            "closure_digest": self.closure_digest,
            "alert_id": self.alert_id,
            "hold_id": self.hold_id,
            "scope": list(self.scope),
            "hold_lifecycle": self.hold_lifecycle,
            "triage_disposition": self.triage_disposition,
            "triage_evidence_id": self.triage_evidence_id,
            "triage_evidence_revision": self.triage_evidence_revision,
            "triage_evidence_payload_digest": self.triage_evidence_payload_digest,
            "triage_record": deep_thaw(self.triage_record),
            "triage_source": deep_thaw(self.triage_source),
            "admission_decision_id": self.admission_decision_id,
            "admission_decision_digest": self.admission_decision_digest,
            "admitted_result": deep_thaw(self.admitted_result),
            "admission_rejection": deep_thaw(self.admission_rejection),
            "admission_project_commit": self.admission_project_commit,
            "admission_transition_digest": self.admission_transition_digest,
            "resolution_id": self.resolution_id,
            "resolution_authorization": deep_thaw(self.resolution_authorization),
            "resolution": deep_thaw(self.resolution),
            "resolution_digest": self.resolution_digest,
            "canonical_effect": self.canonical_effect,
            "mathematical_effect": self.mathematical_effect,
        }

    @property
    def digest_sha256(self) -> str:
        return _digest(canonical_json_bytes(self.to_mapping()))

    def verify_issued(self) -> None:
        if type(self) is not CandidateA1StoreBinding:
            raise WorkspaceIntegrityError(
                "Candidate A1 binding subclasses are not store-issued"
            )
        expected = _candidate_a1_store_binding_tag(self)
        if self._issuance_tag is None or not hmac.compare_digest(
            self._issuance_tag, expected
        ):
            raise WorkspaceIntegrityError(
                "Candidate A1 binding was not issued by this store process"
            )






_CANDIDATE_A1_STORE_BINDING_KEY = os.urandom(32)




def _candidate_a1_store_binding_tag(value: CandidateA1StoreBinding) -> bytes:
    return hmac.new(
        _CANDIDATE_A1_STORE_BINDING_KEY,
        canonical_json_bytes(value.to_mapping()),
        hashlib.sha256,
    ).digest()


def _issue_candidate_a1_store_binding(
    **values: Any,
) -> CandidateA1StoreBinding:
    binding = CandidateA1StoreBinding(**values)
    object.__setattr__(
        binding,
        "_issuance_tag",
        _candidate_a1_store_binding_tag(binding),
    )
    binding.verify_issued()
    return binding








@dataclass(frozen=True, slots=True)
class VerifiedEvidenceClosureBundle:
    """Immutable, store-derived closure plus its exact committed Blob records."""

    project_id: str
    root_identity: str
    project_commit: int
    project_root_digest: str
    manifest: ClosureManifest
    blobs: tuple[BlobRecord, ...]
    canonical_effect: str = "none"
    _issuance_tag: bytes | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if self.project_commit < 0 or self.canonical_effect != "none":
            raise ValueError(
                "verified closure bundles are proof-neutral committed snapshots"
            )
        if tuple(record.sha256 for record in self.blobs) != tuple(
            sorted(self.manifest.blob_sha256s)
        ):
            raise ValueError("verified closure bundle Blob inventory is not exact")

    @property
    def blob_records(self) -> Mapping[str, BlobRecord]:
        return MappingProxyType({record.sha256: record for record in self.blobs})

    def verify_issued(self) -> None:
        if type(self) is not VerifiedEvidenceClosureBundle:
            raise WorkspaceIntegrityError(
                "verified Evidence closure bundle subclasses have no authority"
            )
        expected = _verified_evidence_bundle_tag(self)
        if self._issuance_tag is None or not hmac.compare_digest(
            self._issuance_tag, expected
        ):
            raise WorkspaceIntegrityError(
                "verified Evidence closure bundle was not issued by this store process"
            )


_VERIFIED_EVIDENCE_BUNDLE_KEY = os.urandom(32)


@dataclass(frozen=True, slots=True)
class VerifiedEvidenceRevision:
    """One Store/CAS-verified Evidence revision and its exact immutable bytes."""

    project_id: str
    root_identity: str
    project_commit: int
    project_root_digest: str
    canonical_authority_digest: str
    evidence: EvidenceItemRevision
    payload_digest: str
    is_current_head: bool
    closure: VerifiedEvidenceClosureBundle | None
    blob_bytes: tuple[tuple[str, str, bytes], ...]
    provenance: tuple[Mapping[str, Any], ...]
    independence_disclosures: tuple[Mapping[str, Any], ...]
    canonical_effect: str = "none"
    _issuance_tag: bytes | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if (
            self.project_commit < 0
            or self.canonical_effect != "none"
            or type(self.evidence) is not EvidenceItemRevision
            or self.evidence.availability_state != "verified_available"
        ):
            raise ValueError(
                "verified Evidence revisions are proof-neutral available snapshots"
            )
        for digest in (
            self.project_root_digest,
            self.canonical_authority_digest,
            self.payload_digest,
        ):
            if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
                raise ValueError("verified Evidence revision digest is invalid")
        if canonical_payload(self.evidence.to_payload()).sha256 != self.payload_digest:
            raise ValueError("verified Evidence revision payload digest is stale")
        expected_roles = tuple(self.evidence.blob_roles)
        actual_roles = tuple((role, digest) for role, digest, _raw in self.blob_bytes)
        if actual_roles != expected_roles:
            raise ValueError("verified Evidence revision Blob order is not exact")
        for _role, digest, raw in self.blob_bytes:
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("verified Evidence revision Blob bytes are stale")
        object.__setattr__(
            self,
            "provenance",
            tuple(deep_freeze(item) for item in self.provenance),
        )
        object.__setattr__(
            self,
            "independence_disclosures",
            tuple(deep_freeze(item) for item in self.independence_disclosures),
        )

    def verify_issued(self) -> None:
        if type(self) is not VerifiedEvidenceRevision:
            raise WorkspaceIntegrityError(
                "verified Evidence revision subclasses have no authority"
            )
        expected = _verified_evidence_revision_tag(self)
        if self._issuance_tag is None or not hmac.compare_digest(
            self._issuance_tag, expected
        ):
            raise WorkspaceIntegrityError(
                "verified Evidence revision was not issued by this Store process"
            )


_VERIFIED_EVIDENCE_REVISION_KEY = os.urandom(32)


def _verified_evidence_revision_tag(value: VerifiedEvidenceRevision) -> bytes:
    return hmac.new(
        _VERIFIED_EVIDENCE_REVISION_KEY,
        canonical_json_bytes(
            {
                "project_id": value.project_id,
                "root_identity": value.root_identity,
                "project_commit": value.project_commit,
                "project_root_digest": value.project_root_digest,
                "canonical_authority_digest": value.canonical_authority_digest,
                "evidence": value.evidence.to_payload(),
                "payload_digest": value.payload_digest,
                "is_current_head": value.is_current_head,
                "closure_digest": (
                    value.closure.manifest.manifest_sha256
                    if value.closure is not None
                    else None
                ),
                "blob_bytes": [
                    {
                        "role": role,
                        "sha256": digest,
                        "byte_length": len(raw),
                    }
                    for role, digest, raw in value.blob_bytes
                ],
                "provenance": list(value.provenance),
                "independence_disclosures": list(value.independence_disclosures),
                "canonical_effect": value.canonical_effect,
            }
        ),
        hashlib.sha256,
    ).digest()


def _issue_verified_evidence_revision(
    **values: Any,
) -> VerifiedEvidenceRevision:
    revision = VerifiedEvidenceRevision(**values)
    object.__setattr__(
        revision,
        "_issuance_tag",
        _verified_evidence_revision_tag(revision),
    )
    revision.verify_issued()
    return revision


def _verified_evidence_bundle_tag(bundle: VerifiedEvidenceClosureBundle) -> bytes:
    return hmac.new(
        _VERIFIED_EVIDENCE_BUNDLE_KEY,
        canonical_json_bytes(
            {
                "project_id": bundle.project_id,
                "root_identity": bundle.root_identity,
                "project_commit": bundle.project_commit,
                "project_root_digest": bundle.project_root_digest,
                "manifest": bundle.manifest.to_payload(),
                "blobs": [record.to_payload() for record in bundle.blobs],
                "canonical_effect": bundle.canonical_effect,
            }
        ),
        hashlib.sha256,
    ).digest()


def _issue_verified_evidence_bundle(
    **values: Any,
) -> VerifiedEvidenceClosureBundle:
    bundle = VerifiedEvidenceClosureBundle(**values)
    object.__setattr__(bundle, "_issuance_tag", _verified_evidence_bundle_tag(bundle))
    bundle.verify_issued()
    return bundle


_REVISION_TABLES: Mapping[IdentityKind, tuple[str, str]] = MappingProxyType(
    {
        IdentityKind.MISSION: ("mission_revision", "mission_head"),
        IdentityKind.BRANCH: ("branch_revision", "branch_head"),
        IdentityKind.STRATEGY: ("strategy_revision", "strategy_head"),
        IdentityKind.CONTEXT: ("context_revision", "context_head"),
        IdentityKind.SESSION: ("session_revision", "session_head"),
        IdentityKind.CANDIDATE: ("candidate_revision", "candidate_head"),
    }
)


_FAMILY_COMMAND_KINDS: Mapping[RevisionCommandFamily, frozenset[str]] = (
    MappingProxyType(
        {
            RevisionCommandFamily.MISSION: frozenset(
                {
                    "fence_mission_revision",
                    "initialize_direct_mission_genesis",
                    "migrate_mission_model_policy",
                    "reauthorize_mission_revision",
                }
            ),
            RevisionCommandFamily.CAPTURE: frozenset(
                {
                    "commit_raw_capture",
                    "commit_capture_scope_annotation_revision",
                }
            ),
            RevisionCommandFamily.CONTEXT: frozenset({"commit_context_revision"}),
            RevisionCommandFamily.SESSION: frozenset(
                {"commit_formal_session_revision"}
            ),
            RevisionCommandFamily.CANDIDATE: frozenset({"commit_candidate_revision"}),
            RevisionCommandFamily.BRANCH: frozenset({"commit_branch_revision"}),
            RevisionCommandFamily.STRATEGY: frozenset({"commit_strategy_revision"}),
            RevisionCommandFamily.HOST: frozenset(
                {
                    "authorize_executive_epoch",
                    "bind_executive_epoch",
                    "checkpoint_executive_epoch",
                    "fail_executive_epoch_before_checkpoint",
                }
            ),
            RevisionCommandFamily.EVIDENCE: _EVIDENCE_REVISION_COMMAND_KINDS,
        }
    )
)


_FAMILY_IDENTITY_KINDS: Mapping[RevisionCommandFamily, frozenset[IdentityKind]] = (
    MappingProxyType(
        {
            RevisionCommandFamily.MISSION: frozenset(
                {
                    IdentityKind.MISSION,
                    IdentityKind.BRANCH,
                    IdentityKind.STRATEGY,
                }
            ),
            RevisionCommandFamily.CAPTURE: frozenset(),
            RevisionCommandFamily.CONTEXT: frozenset({IdentityKind.CONTEXT}),
            RevisionCommandFamily.SESSION: frozenset({IdentityKind.SESSION}),
            RevisionCommandFamily.CANDIDATE: frozenset({IdentityKind.CANDIDATE}),
            RevisionCommandFamily.BRANCH: frozenset({IdentityKind.BRANCH}),
            RevisionCommandFamily.STRATEGY: frozenset({IdentityKind.STRATEGY}),
            RevisionCommandFamily.HOST: frozenset(),
            RevisionCommandFamily.EVIDENCE: frozenset(),
        }
    )
)


_EVIDENCE_AUXILIARY_TABLES = frozenset(
    {
        AuxiliaryTable.EVIDENCE_ITEM_REVISION,
        AuxiliaryTable.EVIDENCE_CAPTURE_SOURCE,
    }
)
_CANDIDATE_A1_AUXILIARY_TABLES = frozenset(
    {
        AuxiliaryTable.BLOB,
        AuxiliaryTable.EVIDENCE_ITEM_REVISION,
        AuxiliaryTable.EVIDENCE_BLOB,
        AuxiliaryTable.PROVENANCE_EVENT,
        AuxiliaryTable.INDEPENDENCE_DISCLOSURE,
        AuxiliaryTable.CLOSURE_MANIFEST,
        AuxiliaryTable.ALERT_EVENT,
        AuxiliaryTable.ALERT_SCOPE,
        AuxiliaryTable.ALERT_DELIVERY_INTENT,
        AuxiliaryTable.HOLD,
    }
)
_FAMILY_AUXILIARY_TABLES: Mapping[RevisionCommandFamily, frozenset[AuxiliaryTable]] = (
    MappingProxyType(
        {
            RevisionCommandFamily.MISSION: frozenset(),
            RevisionCommandFamily.CAPTURE: frozenset(
                {
                    AuxiliaryTable.BLOB,
                    AuxiliaryTable.RAW_CAPTURE,
                    AuxiliaryTable.RAW_CAPTURE_ARTIFACT,
                    AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_REVISION,
                    AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_HEAD,
                }
            ),
            RevisionCommandFamily.CONTEXT: frozenset(),
            RevisionCommandFamily.SESSION: frozenset(),
            RevisionCommandFamily.CANDIDATE: _CANDIDATE_A1_AUXILIARY_TABLES,
            RevisionCommandFamily.BRANCH: frozenset(),
            RevisionCommandFamily.STRATEGY: frozenset(),
            RevisionCommandFamily.HOST: frozenset(
                {
                    AuxiliaryTable.EXECUTIVE_EPOCH_EVENT,
                    AuxiliaryTable.CONTINUATION_CHECKPOINT,
                }
            ),
            RevisionCommandFamily.EVIDENCE: _EVIDENCE_AUXILIARY_TABLES,
        }
    )
)
@dataclass(frozen=True, slots=True)
class _AuxiliarySpec:
    columns: tuple[str, ...]
    required: frozenset[str]
    json_columns: frozenset[str]
    primary_key: tuple[str, ...]
    constants: Mapping[str, Any] = field(default_factory=dict)
    auto_created_at: bool = False
    auto_project_commit: bool = False
    logical_path_columns: frozenset[str] = frozenset()
    stored_row_digest: bool = False


def _spec(
    columns: str,
    required: str,
    primary_key: str,
    *,
    json_columns: str = "",
    constants: Mapping[str, Any] | None = None,
    auto_created_at: bool = False,
    auto_project_commit: bool = False,
    logical_path_columns: str = "",
    stored_row_digest: bool = False,
) -> _AuxiliarySpec:
    return _AuxiliarySpec(
        columns=tuple(columns.split()),
        required=frozenset(required.split()),
        json_columns=frozenset(json_columns.split()),
        primary_key=tuple(primary_key.split()),
        constants=MappingProxyType(dict(constants or {})),
        auto_created_at=auto_created_at,
        auto_project_commit=auto_project_commit,
        logical_path_columns=frozenset(logical_path_columns.split()),
        stored_row_digest=stored_row_digest,
    )


_ROOT4_AUXILIARY_SPECS: Mapping[AuxiliaryTable, _AuxiliarySpec] = MappingProxyType(
    {
        AuxiliaryTable.BLOB: _spec(
            "sha256 byte_length media_type encoding integrity_state availability_state logical_cas_path first_verified_at last_verified_at quarantine_state",
            "sha256 byte_length media_type integrity_state availability_state logical_cas_path quarantine_state",
            "sha256",
            logical_path_columns="logical_cas_path",
        ),
        AuxiliaryTable.EVIDENCE_ITEM_REVISION: _spec(
            "evidence_id revision subtype subject_json exact_scope_json rigor limitations_json non_inferences_json security_json retention_json availability_state canonical_effect payload_digest created_at",
            "evidence_id revision subtype subject_json exact_scope_json rigor limitations_json non_inferences_json security_json retention_json availability_state payload_digest",
            "evidence_id revision",
            json_columns="subject_json exact_scope_json limitations_json non_inferences_json security_json retention_json",
            constants={"canonical_effect": "none"},
            auto_created_at=True,
        ),
        AuxiliaryTable.EVIDENCE_ITEM_HEAD: _spec(
            "evidence_id revision payload_digest project_commit_no",
            "evidence_id revision payload_digest",
            "evidence_id",
            auto_project_commit=True,
        ),
        AuxiliaryTable.EVIDENCE_BLOB: _spec(
            "evidence_id evidence_revision ordinal role blob_sha256",
            "evidence_id evidence_revision ordinal role blob_sha256",
            "evidence_id evidence_revision ordinal",
        ),
        AuxiliaryTable.PROVENANCE_EVENT: _spec(
            "provenance_id evidence_id evidence_revision origin_json activity_json agent_json tool_json input_json transformation_json custody_json created_at",
            "provenance_id evidence_id evidence_revision origin_json activity_json agent_json tool_json input_json transformation_json custody_json",
            "provenance_id",
            json_columns="origin_json activity_json agent_json tool_json input_json transformation_json custody_json",
            auto_created_at=True,
        ),
        AuxiliaryTable.INDEPENDENCE_DISCLOSURE: _spec(
            "disclosure_id evidence_id evidence_revision model_json exposure_json method_json sources_json implementation_json environment_json correlation_json",
            "disclosure_id evidence_id evidence_revision model_json exposure_json method_json sources_json implementation_json environment_json correlation_json",
            "disclosure_id",
            json_columns="model_json exposure_json method_json sources_json implementation_json environment_json correlation_json",
        ),
        AuxiliaryTable.EVIDENCE_RELATION: _spec(
            "relation_id source_evidence_id source_revision target_evidence_id target_revision relation_kind scope_json",
            "relation_id source_evidence_id source_revision target_evidence_id target_revision relation_kind scope_json",
            "relation_id",
            json_columns="scope_json",
        ),
        AuxiliaryTable.CLOSURE_MANIFEST: _spec(
            "closure_id root_kind root_digest members_json contract_json created_at",
            "closure_id root_kind root_digest members_json contract_json",
            "closure_id",
            json_columns="members_json contract_json",
            auto_created_at=True,
        ),
        AuxiliaryTable.DELETION_DIRECTIVE: _spec(
            "directive_id authorization_json exact_scope_json lifecycle created_at",
            "directive_id authorization_json exact_scope_json lifecycle",
            "directive_id",
            json_columns="authorization_json exact_scope_json",
            auto_created_at=True,
        ),
        AuxiliaryTable.EVIDENCE_TOMBSTONE: _spec(
            "tombstone_id evidence_id evidence_revision directive_id reason_json created_at",
            "tombstone_id evidence_id evidence_revision directive_id reason_json",
            "tombstone_id",
            json_columns="reason_json",
            auto_created_at=True,
        ),
        AuxiliaryTable.RESERVATION: _spec(
            "reservation_id mission_id mission_revision session_id ceiling_json lifecycle command_id created_at",
            "reservation_id mission_id mission_revision ceiling_json lifecycle command_id",
            "reservation_id",
            json_columns="ceiling_json",
            auto_created_at=True,
        ),
        AuxiliaryTable.SESSION_ATTEMPT_ALLOCATION: _spec(
            "allocation_id allocation_contract_version intent_id session_id session_revision planned_session_digest attempt_policy_json attempt_policy_sha256 authorization_id authorization_sha256 reservation_vector_json reservation_vector_sha256 resource_envelope_json resource_envelope_sha256 resource_enforcement_json resource_enforcement_sha256 allocation_sha256 created_at",
            "allocation_id allocation_contract_version intent_id session_id session_revision planned_session_digest attempt_policy_json attempt_policy_sha256 authorization_id authorization_sha256 reservation_vector_json reservation_vector_sha256 resource_envelope_json resource_envelope_sha256 resource_enforcement_json resource_enforcement_sha256 allocation_sha256",
            "allocation_id",
            json_columns="attempt_policy_json reservation_vector_json resource_envelope_json resource_enforcement_json",
            auto_created_at=True,
            stored_row_digest=True,
        ),
        AuxiliaryTable.SESSION_SETTLEMENT: _spec(
            "settlement_id settlement_contract_version session_id session_revision attempt_references_json attempt_chain_sha256 final_attempt_id allocation_id disposition_head_id disposition_head_sha256 charge_basis_json charge_basis_sha256 release_conversion_json release_conversion_sha256 evidence_binding_id command_id created_at",
            "settlement_id settlement_contract_version session_id session_revision attempt_references_json charge_basis_json release_conversion_json command_id",
            "settlement_id",
            json_columns="attempt_references_json charge_basis_json release_conversion_json",
            auto_created_at=True,
        ),
        AuxiliaryTable.ATTEMPT_REFERENCE: _spec(
            "attempt_id reference_contract_version session_id session_revision execution_intent_id intent_sha256 allocation_id allocation_sha256 attempt_chain_id attempt_sequence previous_attempt_id fence_id fence_sha256 intent_binding_digest journal_record_sha256 staged_inventory_sha256 prepared_receipt_sha256 journal_schema_version attempt_owner result_digest observed_lifecycle settlement_state unknown_effect created_at",
            "attempt_id reference_contract_version session_id session_revision intent_sha256 attempt_owner",
            "attempt_id",
        ),
        AuxiliaryTable.OUTBOX_INTENT: _spec(
            "intent_id session_id session_revision envelope_digest envelope_json lifecycle created_at",
            "intent_id session_id session_revision envelope_digest envelope_json",
            "intent_id",
            json_columns="envelope_json",
            auto_created_at=True,
        ),
        AuxiliaryTable.INBOX_RECEIPT: _spec(
            "receipt_id receipt_contract_version attempt_id execution_intent_id attempt_chain_id attempt_sequence observation_sequence predecessor_receipt_id predecessor_receipt_sha256 envelope_digest envelope_json termination_observation_sha256 lifecycle created_at",
            "receipt_id receipt_contract_version attempt_id envelope_digest envelope_json lifecycle",
            "receipt_id",
            json_columns="envelope_json",
            auto_created_at=True,
        ),
        AuxiliaryTable.SESSION_ATTEMPT_BINDING: _spec(
            "binding_id binding_contract_version intent_id intent_digest allocation_id project_id mission_id session_id session_revision attempt_id attempt_chain_id attempt_sequence previous_attempt_id retry_authorization_disposition_id retry_authorization_action workstation_journal_schema_version workstation_attempt_state fence_id fence_digest intent_binding_digest journal_record_sha256 staged_inventory_sha256 prepared_receipt_sha256 coordination_id coordination_digest authorization_id authorization_digest created_at",
            "binding_id binding_contract_version intent_id intent_digest allocation_id project_id mission_id session_id session_revision attempt_id attempt_chain_id attempt_sequence workstation_journal_schema_version workstation_attempt_state fence_id fence_digest intent_binding_digest journal_record_sha256 staged_inventory_sha256 prepared_receipt_sha256 coordination_id coordination_digest authorization_id authorization_digest",
            "binding_id",
            auto_created_at=True,
        ),
        AuxiliaryTable.PREPARED_ATTEMPT_RECEIPT: _spec(
            "attempt_id binding_id receipt_contract_version receipt_json receipt_sha256 created_at",
            "attempt_id binding_id receipt_contract_version receipt_json receipt_sha256",
            "attempt_id",
            json_columns="receipt_json",
            auto_created_at=True,
            stored_row_digest=True,
        ),
        AuxiliaryTable.SESSION_ATTEMPT_DISPOSITION_TRANSITION: _spec(
            "disposition_id disposition_contract_version session_id session_revision attempt_id transition_sequence predecessor_disposition_id predecessor_disposition_sha256 result_receipt_id result_digest termination_observation_sha256 action normalized_reason disposition_sha256 created_at",
            "disposition_id disposition_contract_version session_id session_revision attempt_id transition_sequence result_receipt_id result_digest termination_observation_sha256 action normalized_reason disposition_sha256",
            "disposition_id",
            auto_created_at=True,
            stored_row_digest=True,
        ),
        AuxiliaryTable.ATTEMPT_EVIDENCE_BINDING: _spec(
            "binding_id binding_contract_version attempt_id result_receipt_id result_digest evidence_id evidence_revision evidence_payload_digest closure_id closure_digest created_at",
            "binding_id binding_contract_version attempt_id result_receipt_id result_digest evidence_id evidence_revision evidence_payload_digest closure_id closure_digest",
            "binding_id",
            auto_created_at=True,
        ),
        AuxiliaryTable.ALERT_EVENT: _spec(
            "alert_id severity summary_json proof_neutral created_at",
            "alert_id severity summary_json",
            "alert_id",
            json_columns="summary_json",
            constants={"proof_neutral": 1},
            auto_created_at=True,
        ),
        AuxiliaryTable.ALERT_SCOPE: _spec(
            "alert_id ordinal scope_kind scope_id scope_revision",
            "alert_id ordinal scope_kind scope_id",
            "alert_id ordinal",
        ),
        AuxiliaryTable.ALERT_DELIVERY_INTENT: _spec(
            "delivery_intent_id alert_id transport_kind lifecycle created_at",
            "delivery_intent_id alert_id transport_kind",
            "delivery_intent_id",
            constants={"lifecycle": "inactive"},
            auto_created_at=True,
        ),
        AuxiliaryTable.ALERT_ACKNOWLEDGEMENT: _spec(
            "acknowledgement_id alert_id principal_id command_request_digest created_at",
            "acknowledgement_id alert_id principal_id command_request_digest",
            "acknowledgement_id",
            auto_created_at=True,
        ),
        AuxiliaryTable.HOLD: _spec(
            "hold_id alert_id exact_scope_json lifecycle created_at",
            "hold_id alert_id exact_scope_json lifecycle",
            "hold_id",
            json_columns="exact_scope_json",
            auto_created_at=True,
        ),
        AuxiliaryTable.HOLD_RESOLUTION: _spec(
            "resolution_id hold_id authorization_json resolution_json created_at",
            "resolution_id hold_id authorization_json resolution_json",
            "resolution_id",
            json_columns="authorization_json resolution_json",
            auto_created_at=True,
        ),
        AuxiliaryTable.ADMISSION_CASE: _spec(
            "case_id candidate_id candidate_revision candidate_digest document_json document_digest source_json source_digest producing_session_id producing_session_revision producing_attempt_id result_digest finished_at output_evidence_id output_evidence_revision output_evidence_digest output_closure_id output_closure_digest canonical_pre_digest canonical_post_digest canonical_effect created_at",
            "case_id candidate_id candidate_revision candidate_digest document_json document_digest source_json source_digest producing_session_id producing_session_revision producing_attempt_id result_digest finished_at output_evidence_id output_evidence_revision output_evidence_digest output_closure_id output_closure_digest canonical_pre_digest canonical_post_digest",
            "case_id",
            json_columns="document_json source_json",
            constants={"canonical_effect": "none"},
            auto_created_at=True,
        ),
        AuxiliaryTable.ADMISSION_REVIEW: _spec(
            "review_id case_id candidate_id candidate_revision candidate_digest review_role disposition document_json document_digest source_json source_digest producing_session_id producing_session_revision producing_attempt_id result_digest finished_at output_evidence_id output_evidence_revision output_evidence_digest output_closure_id output_closure_digest canonical_effect created_at",
            "review_id case_id candidate_id candidate_revision candidate_digest review_role disposition document_json document_digest source_json source_digest producing_session_id producing_session_revision producing_attempt_id result_digest finished_at output_evidence_id output_evidence_revision output_evidence_digest output_closure_id output_closure_digest",
            "review_id",
            json_columns="document_json source_json",
            constants={"canonical_effect": "none"},
            auto_created_at=True,
        ),
        AuxiliaryTable.ADMISSION_DECISION: _spec(
            "decision_id case_id candidate_id candidate_revision candidate_digest disposition document_json document_digest source_json source_digest producing_session_id producing_session_revision producing_attempt_id result_digest finished_at output_evidence_id output_evidence_revision output_evidence_digest output_closure_id output_closure_digest open_a1_binding_digest canonical_effect created_at",
            "decision_id case_id candidate_id candidate_revision candidate_digest disposition document_json document_digest source_json source_digest producing_session_id producing_session_revision producing_attempt_id result_digest finished_at output_evidence_id output_evidence_revision output_evidence_digest output_closure_id output_closure_digest",
            "decision_id",
            json_columns="document_json source_json",
            constants={"canonical_effect": "none"},
            auto_created_at=True,
        ),
        AuxiliaryTable.ADMISSION_CANONICAL_TRANSACTION: _spec(
            "transaction_id decision_id decision_digest case_id candidate_id candidate_revision candidate_digest mission_id mission_close_transition_digest intent_json intent_digest successor_json successor_digest canonical_pre_digest canonical_post_digest lifecycle receipt_json receipt_digest workspace_rebind_json workspace_rebind_digest canonical_effect created_at updated_at",
            "transaction_id decision_id decision_digest case_id candidate_id candidate_revision candidate_digest mission_id mission_close_transition_digest intent_json intent_digest successor_json successor_digest canonical_pre_digest canonical_post_digest lifecycle canonical_effect",
            "transaction_id",
            json_columns="intent_json successor_json receipt_json workspace_rebind_json",
            auto_created_at=True,
        ),
        AuxiliaryTable.CARD11_ACTIVATION_BINDING: _spec(
            "operation_id project_commit_no activation_plan_digest observation_digest closure_id closure_digest import_manifest_digest source_blob_sha256 canonical_effect coordination_effect mathematical_effect created_at",
            "operation_id activation_plan_digest observation_digest closure_id closure_digest import_manifest_digest source_blob_sha256",
            "operation_id",
            constants={
                "canonical_effect": "none",
                "coordination_effect": "none",
                "mathematical_effect": "none",
            },
            auto_created_at=True,
            auto_project_commit=True,
        ),
        AuxiliaryTable.CARD11_CAMPAIGN_OBSERVATION: _spec(
            "operation_id compatibility_version source_path source_commit campaign_sha256 campaign_schema_version campaign_status protocol_path protocol_sha256 canonical_authority_digest project_ref observation_json observation_digest closure_id source_blob_sha256 canonical_effect coordination_effect mathematical_effect created_at",
            "operation_id compatibility_version source_path source_commit campaign_sha256 campaign_schema_version campaign_status protocol_path protocol_sha256 canonical_authority_digest project_ref observation_json observation_digest closure_id source_blob_sha256",
            "operation_id",
            json_columns="observation_json",
            constants={
                "compatibility_version": 2,
                "campaign_schema_version": 4,
                "canonical_effect": "none",
                "coordination_effect": "none",
                "mathematical_effect": "none",
            },
            auto_created_at=True,
            logical_path_columns="source_path protocol_path",
        ),
        AuxiliaryTable.WORKSPACE_ROOT_CONTRACT_TRANSITION: _spec(
            "transition_id command_id writer_epoch migration_execution_id migration_attempt_id plan_sha256 verified_backup_manifest_sha256 source_project_commit source_root_digest source_transition_head_digest canonical_authority_digest source_schema_version target_schema_version source_root_digest_version target_root_digest_version target_migration_set_digest target_schema_object_digest canonical_effect created_at",
            "transition_id command_id writer_epoch migration_execution_id migration_attempt_id plan_sha256 verified_backup_manifest_sha256 source_project_commit source_root_digest canonical_authority_digest source_schema_version target_schema_version source_root_digest_version target_root_digest_version target_migration_set_digest target_schema_object_digest canonical_effect created_at",
            "transition_id",
            stored_row_digest=True,
        ),
    }
)

_ROOT3_EXCLUDED_AUXILIARY_TABLES = frozenset(
    {
        AuxiliaryTable.SESSION_ATTEMPT_ALLOCATION,
        AuxiliaryTable.PREPARED_ATTEMPT_RECEIPT,
        AuxiliaryTable.SESSION_ATTEMPT_DISPOSITION_TRANSITION,
        AuxiliaryTable.WORKSPACE_ROOT_CONTRACT_TRANSITION,
    }
)
_root3_auxiliary_specs = {
    table: spec
    for table, spec in _ROOT4_AUXILIARY_SPECS.items()
    if table not in _ROOT3_EXCLUDED_AUXILIARY_TABLES
}
_root3_auxiliary_specs.update(
    {
        AuxiliaryTable.SESSION_SETTLEMENT: _spec(
            "settlement_id session_id session_revision attempt_references_json charge_basis_json release_conversion_json evidence_binding_id command_id created_at",
            "settlement_id session_id session_revision attempt_references_json charge_basis_json release_conversion_json command_id",
            "settlement_id",
            json_columns="attempt_references_json charge_basis_json release_conversion_json",
            auto_created_at=True,
        ),
        AuxiliaryTable.ATTEMPT_REFERENCE: _spec(
            "attempt_id session_id session_revision intent_digest result_digest observed_lifecycle settlement_state unknown_effect",
            "attempt_id session_id session_revision intent_digest observed_lifecycle settlement_state unknown_effect",
            "attempt_id",
        ),
        AuxiliaryTable.INBOX_RECEIPT: _spec(
            "receipt_id attempt_id envelope_digest envelope_json lifecycle created_at",
            "receipt_id attempt_id envelope_digest envelope_json",
            "receipt_id",
            json_columns="envelope_json",
            auto_created_at=True,
        ),
        AuxiliaryTable.SESSION_ATTEMPT_BINDING: _spec(
            "binding_id intent_id intent_digest project_id mission_id session_id session_revision attempt_id attempt_chain_id attempt_sequence workstation_journal_schema_version workstation_attempt_state fence_id fence_digest coordination_id coordination_digest authorization_id authorization_digest prepared_record_digest created_at",
            "binding_id intent_id intent_digest project_id mission_id session_id session_revision attempt_id attempt_chain_id attempt_sequence workstation_journal_schema_version workstation_attempt_state fence_id fence_digest coordination_id coordination_digest authorization_id authorization_digest prepared_record_digest",
            "binding_id",
            auto_created_at=True,
        ),
        AuxiliaryTable.ATTEMPT_EVIDENCE_BINDING: _spec(
            "binding_id attempt_id result_receipt_id result_digest evidence_id evidence_revision evidence_payload_digest closure_id closure_digest created_at",
            "binding_id attempt_id result_receipt_id result_digest evidence_id evidence_revision evidence_payload_digest closure_id closure_digest",
            "binding_id",
            auto_created_at=True,
        ),
    }
)
_ROOT3_AUXILIARY_SPECS: Mapping[AuxiliaryTable, _AuxiliarySpec] = MappingProxyType(
    _root3_auxiliary_specs
)
del _root3_auxiliary_specs


_AUXILIARY_SPECS: Mapping[AuxiliaryTable, _AuxiliarySpec] = MappingProxyType(
    {
        **_ROOT4_AUXILIARY_SPECS,
        AuxiliaryTable.BLOB: _spec(
            "sha256 byte_length media_type encoding integrity_state availability_state logical_cas_path first_verified_at last_verified_at quarantine_state quarantine_reason",
            "sha256 byte_length media_type integrity_state availability_state logical_cas_path quarantine_state",
            "sha256",
            logical_path_columns="logical_cas_path",
        ),
        AuxiliaryTable.EXECUTIVE_EPOCH_EVENT: _spec(
            "executive_epoch_id event_ordinal mission_id project_commit_no event_kind event_json event_digest predecessor_event_ordinal predecessor_event_digest created_actor created_at",
            "executive_epoch_id event_ordinal mission_id event_kind event_json event_digest created_actor",
            "executive_epoch_id event_ordinal",
            json_columns="event_json",
            auto_created_at=True,
            auto_project_commit=True,
            stored_row_digest=True,
        ),
        AuxiliaryTable.CONTINUATION_CHECKPOINT: _spec(
            "checkpoint_id mission_id executive_epoch_id project_commit_no document_json payload_digest created_actor created_at",
            "checkpoint_id mission_id executive_epoch_id document_json payload_digest created_actor",
            "checkpoint_id",
            json_columns="document_json",
            auto_created_at=True,
            auto_project_commit=True,
            stored_row_digest=True,
        ),
        AuxiliaryTable.RAW_CAPTURE: _spec(
            "capture_id project_id mission_id executive_epoch_id capture_kind observation_id assignment_id provenance_json completion_json created_at",
            "capture_id project_id mission_id capture_kind observation_id assignment_id provenance_json",
            "capture_id",
            json_columns="provenance_json completion_json",
            auto_created_at=True,
            stored_row_digest=True,
        ),
        AuxiliaryTable.RAW_CAPTURE_ARTIFACT: _spec(
            "capture_id ordinal role logical_name blob_sha256",
            "capture_id ordinal role logical_name blob_sha256",
            "capture_id ordinal",
        ),
        AuxiliaryTable.EVIDENCE_CAPTURE_SOURCE: _spec(
            "evidence_id evidence_revision source_ordinal capture_id artifact_ordinal exact_scope_json",
            "evidence_id evidence_revision source_ordinal capture_id artifact_ordinal exact_scope_json",
            "evidence_id evidence_revision source_ordinal",
            json_columns="exact_scope_json",
        ),
        AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_REVISION: _spec(
            "annotation_id revision capture_id annotation_kind exact_scope_json lifecycle predecessor_revision created_actor created_epoch_id created_at payload_digest",
            "annotation_id revision capture_id exact_scope_json lifecycle created_actor created_epoch_id payload_digest",
            "annotation_id revision",
            json_columns="exact_scope_json",
            constants={"annotation_kind": "reviewed-no-current-semantic-delta"},
            auto_created_at=True,
            stored_row_digest=True,
        ),
        AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_HEAD: _spec(
            "annotation_id revision payload_digest project_commit_no",
            "annotation_id revision payload_digest",
            "annotation_id",
            auto_project_commit=True,
        ),
    }
)

_ROOT5_DIRECT_AUXILIARY_TABLES = frozenset(
    {
        AuxiliaryTable.EXECUTIVE_EPOCH_EVENT,
        AuxiliaryTable.CONTINUATION_CHECKPOINT,
        AuxiliaryTable.BLOB,
        AuxiliaryTable.RAW_CAPTURE,
        AuxiliaryTable.RAW_CAPTURE_ARTIFACT,
        AuxiliaryTable.EVIDENCE_CAPTURE_SOURCE,
        AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_REVISION,
        AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_HEAD,
        AuxiliaryTable.EVIDENCE_ITEM_REVISION,
        AuxiliaryTable.EVIDENCE_ITEM_HEAD,
        AuxiliaryTable.EVIDENCE_BLOB,
        AuxiliaryTable.PROVENANCE_EVENT,
        AuxiliaryTable.INDEPENDENCE_DISCLOSURE,
        AuxiliaryTable.EVIDENCE_RELATION,
        AuxiliaryTable.CLOSURE_MANIFEST,
        AuxiliaryTable.DELETION_DIRECTIVE,
        AuxiliaryTable.EVIDENCE_TOMBSTONE,
        AuxiliaryTable.ALERT_EVENT,
        AuxiliaryTable.ALERT_SCOPE,
        AuxiliaryTable.ALERT_DELIVERY_INTENT,
        AuxiliaryTable.HOLD,
    }
)
_ROOT5_AUXILIARY_SPECS: Mapping[AuxiliaryTable, _AuxiliarySpec] = MappingProxyType(
    {
        table: spec
        for table, spec in _AUXILIARY_SPECS.items()
        if table in _ROOT5_DIRECT_AUXILIARY_TABLES
    }
)
_ROOT5_AUXILIARY_CUTOVER_COMMAND_KIND = "upgrade_dot6_successor"
_ROOT5_CUTOVER_AUTHORIZATION_KEYS = frozenset(
    {
        "authority_kind",
        "contract",
        "source_contract",
        "target_contract",
        "backup_manifest_sha256",
        "source_release",
        "target_release",
        "source_digest",
        "target_digest",
        "source_canonical_authority_digest",
        "target_canonical_authority_digest",
        "retired_heads",
    }
)


@dataclass(frozen=True, slots=True)
class _PreparedAuxiliary:
    table: AuxiliaryTable
    values: Mapping[str, Any]
    row_digest: str




_ATTEMPT_INGRESS_REPLAY_TABLES = frozenset(
    {
        AuxiliaryTable.OUTBOX_INTENT,
        AuxiliaryTable.ATTEMPT_REFERENCE,
        AuxiliaryTable.INBOX_RECEIPT,
    }
)


def _prepare_auxiliary_write(
    write: AuxiliaryWrite,
    *,
    paths: WorkspacePaths,
    created_at: str,
    project_commit_no: int,
) -> _PreparedAuxiliary:
    if write.table is AuxiliaryTable.EVIDENCE_ITEM_HEAD:
        raise ValueError(
            "Evidence heads advance only through typed EvidenceHeadAdvance expectations"
        )
    spec = _AUXILIARY_SPECS[write.table]
    supplied = set(write.values)
    unknown = sorted(supplied - set(spec.columns))
    if unknown:
        raise ValueError(
            f"{write.table.value} auxiliary row has unknown columns: {', '.join(unknown)}"
        )
    missing = sorted(
        column for column in spec.required if write.values.get(column) is None
    )
    if missing:
        raise ValueError(
            f"{write.table.value} auxiliary row is missing columns: {', '.join(missing)}"
        )

    values: dict[str, Any] = {
        column: write.values.get(column) for column in spec.columns
    }
    for column, expected in spec.constants.items():
        supplied_value = values.get(column)
        if supplied_value is not None and supplied_value != expected:
            raise ValueError(f"{write.table.value}.{column} must remain {expected!r}")
        values[column] = expected
    if spec.auto_created_at and values.get("created_at") is None:
        values["created_at"] = created_at
    if (
        write.table is AuxiliaryTable.ADMISSION_CANONICAL_TRANSACTION
        and values.get("updated_at") is None
    ):
        values["updated_at"] = created_at
    if spec.auto_project_commit:
        supplied_commit = values.get("project_commit_no")
        if supplied_commit is not None and supplied_commit != project_commit_no:
            raise ValueError(
                f"{write.table.value}.project_commit_no must equal the committing project revision"
            )
        values["project_commit_no"] = project_commit_no

    for column in spec.json_columns:
        value = values[column]
        if value is None:
            continue
        values[column] = canonical_json_bytes(value).decode("utf-8")
    for column in spec.logical_path_columns:
        logical = normalize_logical_path(str(values[column]))
        paths.resolve_logical(logical)
        values[column] = logical
    if write.table is AuxiliaryTable.BLOB:
        digest = str(values["sha256"]).casefold()
        expected_path = f"cas/sha256/{digest[:2]}/{digest[2:]}"
        if values["logical_cas_path"] != expected_path:
            raise ValueError("blob logical_cas_path must be derived from its SHA-256")

    for column, value in values.items():
        if isinstance(value, bool):
            values[column] = int(value)
            value = values[column]
        if value is not None and (
            column == "sha256"
            or column.endswith("_digest")
            or column.endswith("_sha256")
        ):
            digest = str(value).casefold()
            if len(digest) != 64 or any(
                character not in "0123456789abcdef" for character in digest
            ):
                raise ValueError(
                    f"{write.table.value}.{column} must be a SHA-256 hex digest"
                )
            values[column] = digest
        if value is not None and not isinstance(value, (str, int)):
            raise TypeError(
                f"{write.table.value}.{column} must be a scalar or a declared JSON column"
            )
    for column in spec.primary_key:
        if values[column] in {None, ""}:
            raise ValueError(f"{write.table.value}.{column} must identify the row")

    row_payload = {
        "table": write.table.value,
        "values": {column: values[column] for column in spec.columns},
    }
    return _PreparedAuxiliary(
        table=write.table,
        values=MappingProxyType(values),
        row_digest=_digest(canonical_json_bytes(row_payload)),
    )


_EXECUTIVE_EPOCH_EVENT_KINDS = frozenset(
    {"authorized", "bound", "checkpointed", "failed_before_checkpoint"}
)
_LEGAL_EXECUTIVE_EPOCH_EVENT_PREFIXES = frozenset(
    {
        ("authorized",),
        ("authorized", "bound"),
        ("authorized", "failed_before_checkpoint"),
        ("authorized", "bound", "checkpointed"),
        ("authorized", "bound", "failed_before_checkpoint"),
    }
)
_EXECUTIVE_EPOCH_EVENT_COMMON_KEYS = frozenset(
    {
        "schema_version",
        "kind",
        "executive_epoch_id",
        "mission_id",
    }
)
_EXECUTIVE_EPOCH_EVENT_COMMAND_KEYS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "authorized": frozenset({"mission_root", "predecessor_checkpoint"}),
        "bound": frozenset({"goal_thread_id", "workspace_root"}),
        "checkpointed": frozenset({"checkpoint_ref"}),
        "failed_before_checkpoint": frozenset({"reconciliation"}),
    }
)


def _validate_checkpoint_reference(
    value: Any,
    *,
    label: str,
    nullable: bool = False,
) -> Mapping[str, Any] | None:
    if value is None and nullable:
        return None
    if not isinstance(value, Mapping) or set(value) != {
        "checkpoint_id",
        "payload_sha256",
    }:
        raise ValueError(f"{label} has the wrong closed shape")
    checkpoint_id = _require_text(value["checkpoint_id"], f"{label}.checkpoint_id")
    payload_sha256 = value["payload_sha256"]
    if (
        not isinstance(payload_sha256, str)
        or re.fullmatch(r"[0-9a-f]{64}", payload_sha256) is None
    ):
        raise ValueError(f"{label}.payload_sha256 must be lowercase SHA-256")
    return MappingProxyType(
        {"checkpoint_id": checkpoint_id, "payload_sha256": payload_sha256}
    )


def _validate_executive_epoch_event_document(
    event: Mapping[str, Any],
    *,
    event_kind: str,
    executive_epoch_id: str,
    mission_id: str,
) -> Mapping[str, Any]:
    """Validate Store-owned lifecycle identity fields and exact vocabulary."""

    if event_kind not in _EXECUTIVE_EPOCH_EVENT_KINDS:
        raise ValueError("event_kind is not a closed Executive Epoch event kind")
    if not isinstance(event, Mapping) or set(event) != (
        _EXECUTIVE_EPOCH_EVENT_COMMON_KEYS
        | _EXECUTIVE_EPOCH_EVENT_COMMAND_KEYS[event_kind]
    ):
        raise ValueError(
            f"{event_kind} Executive Epoch event has the wrong closed shape"
        )
    material = deep_thaw(event)
    if (
        material["schema_version"] != 1
        or material["kind"] != event_kind
        or material["executive_epoch_id"] != executive_epoch_id
        or material["mission_id"] != mission_id
    ):
        raise ValueError(
            "Executive Epoch event identity, kind, or schema fields are invalid"
        )
    if event_kind == "authorized":
        if not isinstance(material["mission_root"], Mapping):
            raise TypeError("authorized mission_root must be an exact owner reference")
        _validate_checkpoint_reference(
            material["predecessor_checkpoint"],
            label="authorized predecessor_checkpoint",
            nullable=True,
        )
    elif event_kind == "bound":
        _require_text(material["goal_thread_id"], "bound goal_thread_id")
        _require_text(material["workspace_root"], "bound workspace_root")
    elif event_kind == "checkpointed":
        _validate_checkpoint_reference(
            material["checkpoint_ref"],
            label="checkpoint event reference",
        )
    else:
        reconciliation = material["reconciliation"]
        if (
            not isinstance(reconciliation, Mapping)
            or set(reconciliation) != {"stage", "failure_reason"}
            or reconciliation["stage"] not in {"authorization_only", "goal_runtime"}
        ):
            raise ValueError(
                "failed Executive Epoch requires an exact factual stage and reason"
            )
        _require_text(
            reconciliation["failure_reason"],
            "failed Executive Epoch failure_reason",
        )
    return deep_freeze(material)


def _prepare_executive_epoch_event_auxiliary(
    *,
    executive_epoch_id: str,
    event_ordinal: int,
    mission_id: str,
    event_kind: str,
    event: Mapping[str, Any],
    predecessor_event_ordinal: int | None,
    predecessor_event_digest: str | None,
    created_actor: str,
) -> AuxiliaryWrite:
    """Prepare one physical Executive Epoch event without choosing lifecycle policy."""

    executive_epoch_id = _require_text(executive_epoch_id, "executive_epoch_id")
    mission_id = _require_text(mission_id, "mission_id")
    created_actor = _require_text(created_actor, "created_actor")
    if (
        isinstance(event_ordinal, bool)
        or not isinstance(event_ordinal, int)
        or event_ordinal < 1
    ):
        raise ValueError("event_ordinal must be a positive integer")
    if event_kind not in _EXECUTIVE_EPOCH_EVENT_KINDS:
        raise ValueError("event_kind is not a closed Executive Epoch event kind")
    if not isinstance(event, Mapping):
        raise TypeError("event must be a JSON-object mapping")
    if event_ordinal == 1:
        if (
            predecessor_event_ordinal is not None
            or predecessor_event_digest is not None
        ):
            raise ValueError("the first Executive Epoch event has no predecessor")
    else:
        if (
            isinstance(predecessor_event_ordinal, bool)
            or predecessor_event_ordinal != event_ordinal - 1
            or not isinstance(predecessor_event_digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", predecessor_event_digest) is None
        ):
            raise ValueError(
                "a later Executive Epoch event requires its exact prior ordinal and digest"
            )
    event_payload = canonical_payload(event)
    return AuxiliaryWrite(
        AuxiliaryTable.EXECUTIVE_EPOCH_EVENT,
        {
            "executive_epoch_id": executive_epoch_id,
            "event_ordinal": event_ordinal,
            "mission_id": mission_id,
            "event_kind": event_kind,
            "event_json": event,
            "event_digest": event_payload.sha256,
            "predecessor_event_ordinal": predecessor_event_ordinal,
            "predecessor_event_digest": predecessor_event_digest,
            "created_actor": created_actor,
        },
    )


def _prepare_continuation_checkpoint_auxiliary(
    *,
    checkpoint_id: str,
    mission_id: str,
    executive_epoch_id: str,
    document: Mapping[str, Any],
    created_actor: str,
) -> AuxiliaryWrite:
    """Prepare one immutable checkpoint row without interpreting its document."""

    checkpoint_id = _require_text(checkpoint_id, "checkpoint_id")
    mission_id = _require_text(mission_id, "mission_id")
    executive_epoch_id = _require_text(executive_epoch_id, "executive_epoch_id")
    created_actor = _require_text(created_actor, "created_actor")
    if not isinstance(document, Mapping):
        raise TypeError("checkpoint document must be a JSON-object mapping")
    payload = canonical_payload(document)
    return AuxiliaryWrite(
        AuxiliaryTable.CONTINUATION_CHECKPOINT,
        {
            "checkpoint_id": checkpoint_id,
            "mission_id": mission_id,
            "executive_epoch_id": executive_epoch_id,
            "document_json": document,
            "payload_digest": payload.sha256,
            "created_actor": created_actor,
        },
    )


def _read_executive_epoch_events_from_connection(
    connection: sqlite3.Connection,
    *,
    executive_epoch_id: str,
    mission_id: str | None = None,
) -> tuple[Mapping[str, Any], ...]:
    """Read and validate one exact contiguous physical Executive Epoch chain."""

    executive_epoch_id = _require_text(executive_epoch_id, "executive_epoch_id")
    expected_mission_id = (
        _require_text(mission_id, "mission_id") if mission_id is not None else None
    )
    spec = _AUXILIARY_SPECS[AuxiliaryTable.EXECUTIVE_EPOCH_EVENT]
    result: list[Mapping[str, Any]] = []
    predecessor_digest: str | None = None
    chain_mission_id: str | None = None
    for expected_ordinal, row in enumerate(
        connection.execute(
            "SELECT * FROM executive_epoch_event WHERE executive_epoch_id = ? "
            "ORDER BY event_ordinal LIMIT 4",
            (executive_epoch_id,),
        ),
        start=1,
    ):
        values = {column: row[column] for column in spec.columns}
        try:
            event = loads_strict_json_object(str(row["event_json"]))
            _validate_executive_epoch_event_document(
                event,
                event_kind=str(row["event_kind"]),
                executive_epoch_id=executive_epoch_id,
                mission_id=str(row["mission_id"]),
            )
        except (TypeError, ValueError, UnicodeDecodeError) as exc:
            raise WorkspaceIntegrityError(
                "Executive Epoch event is not strict JSON or has invalid universal facts"
            ) from exc
        event_payload = canonical_payload(event)
        row_mission_id = str(row["mission_id"])
        ordinal = int(row["event_ordinal"])
        declared_predecessor_ordinal = (
            int(row["predecessor_event_ordinal"])
            if row["predecessor_event_ordinal"] is not None
            else None
        )
        declared_predecessor_digest = (
            str(row["predecessor_event_digest"])
            if row["predecessor_event_digest"] is not None
            else None
        )
        if (
            str(row["executive_epoch_id"]) != executive_epoch_id
            or ordinal != expected_ordinal
            or str(row["event_kind"]) not in _EXECUTIVE_EPOCH_EVENT_KINDS
            or event_payload.text != str(row["event_json"])
            or event_payload.sha256 != str(row["event_digest"])
            or str(row["row_digest"])
            != _row_digest(AuxiliaryTable.EXECUTIVE_EPOCH_EVENT.value, values)
            or declared_predecessor_ordinal
            != (None if expected_ordinal == 1 else expected_ordinal - 1)
            or declared_predecessor_digest != predecessor_digest
        ):
            raise WorkspaceIntegrityError(
                "Executive Epoch event chain or digest is invalid"
            )
        if chain_mission_id is None:
            chain_mission_id = row_mission_id
        if row_mission_id != chain_mission_id or (
            expected_mission_id is not None and row_mission_id != expected_mission_id
        ):
            raise WorkspaceIntegrityError(
                "Executive Epoch event chain crosses its Mission boundary"
            )
        result.append(
            MappingProxyType(
                {
                    "executive_epoch_id": executive_epoch_id,
                    "event_ordinal": ordinal,
                    "mission_id": row_mission_id,
                    "project_commit_no": int(row["project_commit_no"]),
                    "event_kind": str(row["event_kind"]),
                    "event": event,
                    "event_digest": str(row["event_digest"]),
                    "predecessor_event_ordinal": declared_predecessor_ordinal,
                    "predecessor_event_digest": declared_predecessor_digest,
                    "created_actor": str(row["created_actor"]),
                    "created_at": str(row["created_at"]),
                    "row_digest": str(row["row_digest"]),
                }
            )
        )
        predecessor_digest = str(row["event_digest"])
    event_kinds = tuple(str(item["event_kind"]) for item in result)
    if not event_kinds:
        return ()
    if event_kinds not in _LEGAL_EXECUTIVE_EPOCH_EVENT_PREFIXES:
        raise WorkspaceIntegrityError(
            "Executive Epoch event chain is not a legal factual lifecycle prefix"
        )
    for item in result:
        if (
            connection.execute(
                "SELECT 1 FROM project_commit WHERE commit_no = ?",
                (item["project_commit_no"],),
            ).fetchone()
            is None
        ):
            raise WorkspaceIntegrityError(
                "Executive Epoch event has no exact project commit"
            )
    return tuple(result)


def _read_continuation_checkpoint_from_connection(
    connection: sqlite3.Connection,
    *,
    checkpoint_id: str | None = None,
    executive_epoch_id: str | None = None,
    mission_id: str | None = None,
) -> Mapping[str, Any] | None:
    """Read and validate one immutable checkpoint selected by one exact identity."""

    if (checkpoint_id is None) == (executive_epoch_id is None):
        raise ValueError(
            "checkpoint read requires exactly one checkpoint or Executive Epoch identity"
        )
    selector_column = (
        "checkpoint_id" if checkpoint_id is not None else "executive_epoch_id"
    )
    selector = _require_text(
        checkpoint_id if checkpoint_id is not None else executive_epoch_id,
        selector_column,
    )
    expected_mission_id = (
        _require_text(mission_id, "mission_id") if mission_id is not None else None
    )
    row = connection.execute(
        f"SELECT * FROM continuation_checkpoint WHERE {selector_column} = ?",
        (selector,),
    ).fetchone()
    if row is None:
        return None
    spec = _AUXILIARY_SPECS[AuxiliaryTable.CONTINUATION_CHECKPOINT]
    values = {column: row[column] for column in spec.columns}
    try:
        document = loads_strict_json_object(str(row["document_json"]))
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise WorkspaceIntegrityError(
            "continuation checkpoint is not strict JSON"
        ) from exc
    payload = canonical_payload(document)
    row_mission_id = str(row["mission_id"])
    if (
        payload.text != str(row["document_json"])
        or payload.sha256 != str(row["payload_digest"])
        or str(row["row_digest"])
        != _row_digest(AuxiliaryTable.CONTINUATION_CHECKPOINT.value, values)
        or connection.execute(
            "SELECT 1 FROM project_commit WHERE commit_no = ?",
            (int(row["project_commit_no"]),),
        ).fetchone()
        is None
        or (expected_mission_id is not None and row_mission_id != expected_mission_id)
    ):
        raise WorkspaceIntegrityError(
            "continuation checkpoint payload or row digest is invalid"
        )
    return MappingProxyType(
        {
            "checkpoint_id": str(row["checkpoint_id"]),
            "mission_id": row_mission_id,
            "executive_epoch_id": str(row["executive_epoch_id"]),
            "project_commit_no": int(row["project_commit_no"]),
            "document": document,
            "payload_digest": str(row["payload_digest"]),
            "created_actor": str(row["created_actor"]),
            "created_at": str(row["created_at"]),
            "row_digest": str(row["row_digest"]),
        }
    )


def _exact_owner_ref_from_connection(
    connection: sqlite3.Connection,
    value: Any,
    *,
    expected_kind: IdentityKind,
    expected_identity: str | None = None,
    mission_id: str | None = None,
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != {
        "kind",
        "identity",
        "revision",
        "payload_sha256",
    }:
        raise ValueError("owner revision reference has the wrong closed shape")
    identity = _require_text(value["identity"], "owner reference identity")
    revision = value["revision"]
    digest = value["payload_sha256"]
    if (
        value["kind"] != expected_kind.value
        or (expected_identity is not None and identity != expected_identity)
        or isinstance(revision, bool)
        or not isinstance(revision, int)
        or revision < 1
        or not isinstance(digest, str)
        or re.fullmatch(r"[0-9a-f]{64}", digest) is None
    ):
        raise ValueError(
            "owner revision reference identity, revision, or digest is invalid"
        )
    revision_table, _head_table = _REVISION_TABLES[expected_kind]
    row = connection.execute(
        f"SELECT * FROM {revision_table} "
        "WHERE object_id = ? AND revision = ?",
        (identity, revision),
    ).fetchone()
    if row is None or str(row["payload_digest"]) != digest:
        raise StaleCommandError(
            f"owner revision is absent or stale: {expected_kind.value}:{identity}@{revision}"
        )
    _validate_typed_revision_row(TypedWorkspaceId(expected_kind, identity), row)
    if mission_id is not None:
        payload = loads_strict_json_object(str(row["payload_json"]))
        if expected_kind is IdentityKind.MISSION:
            owner_mission_id = payload.get("mission_id")
        else:
            owner_mission_id = payload.get("mission_id")
        if owner_mission_id != mission_id:
            raise StaleCommandError(
                f"{expected_kind.value.title()} owner revision belongs to another Mission"
            )
    return deep_freeze(
        {
            "kind": expected_kind.value,
            "identity": identity,
            "revision": revision,
            "payload_sha256": digest,
        }
    )


def _require_current_owner_ref(
    connection: sqlite3.Connection,
    reference: Mapping[str, Any],
    *,
    expected_kind: IdentityKind,
) -> None:
    actual = _successor_head_from_connection(
        connection,
        TypedWorkspaceId(expected_kind, str(reference["identity"])).key,
    )
    if actual != (int(reference["revision"]), str(reference["payload_sha256"])):
        raise StaleCommandError(
            f"authorized {expected_kind.value.title()} root is no longer current"
        )


def _current_mission_is_exact_fence_successor(
    connection: sqlite3.Connection,
    authorized_root: Mapping[str, Any],
) -> bool:
    """Return whether the current Mission is only the fence of its authorized root."""

    mission_id = str(authorized_root["identity"])
    authorized_revision = int(authorized_root["revision"])
    head = _typed_head_from_connection(
        connection, TypedWorkspaceId(IdentityKind.MISSION, mission_id)
    )
    if (
        head is None
        or int(head["revision"]) != authorized_revision + 1
        or int(head["predecessor_revision"]) != authorized_revision
    ):
        return False
    predecessor = connection.execute(
        "SELECT * FROM mission_revision "
        "WHERE object_id = ? AND revision = ?",
        (mission_id, authorized_revision),
    ).fetchone()
    if predecessor is None or str(predecessor["payload_digest"]) != str(
        authorized_root["payload_sha256"]
    ):
        return False
    _validate_typed_revision_row(
        TypedWorkspaceId(IdentityKind.MISSION, mission_id), predecessor
    )
    before = loads_strict_json_object(str(predecessor["payload_json"]))
    after = loads_strict_json_object(str(head["payload_json"]))
    expected = direct_mission_fence_successor(
        before,
        fenced_at=after.get("fenced_at"),
    )
    return canonical_payload(expected).sha256 == canonical_payload(after).sha256


def _latest_mission_checkpoint_from_connection(
    connection: sqlite3.Connection,
    mission_id: str,
) -> Mapping[str, Any] | None:
    row = connection.execute(
        "SELECT checkpoint_id FROM continuation_checkpoint WHERE mission_id = ? "
        "ORDER BY project_commit_no DESC, checkpoint_id DESC LIMIT 1",
        (mission_id,),
    ).fetchone()
    if row is None:
        return None
    return _read_continuation_checkpoint_from_connection(
        connection,
        checkpoint_id=str(row["checkpoint_id"]),
        mission_id=mission_id,
    )


def _mission_strategy_root_from_connection(
    connection: sqlite3.Connection,
    mission_id: str,
) -> Mapping[str, Any]:
    matches: list[Mapping[str, Any]] = []
    for row in connection.execute(
        "SELECT h.object_id, h.revision, h.payload_digest, r.payload_json "
        "FROM strategy_head h JOIN strategy_revision r "
        "ON r.object_id = h.object_id AND r.revision = h.revision "
        "ORDER BY h.object_id"
    ):
        payload = loads_strict_json_object(str(row["payload_json"]))
        if payload.get("mission_id") != mission_id:
            continue
        matches.append(
            deep_freeze(
                {
                    "kind": "strategy",
                    "identity": str(row["object_id"]),
                    "revision": int(row["revision"]),
                    "payload_sha256": str(row["payload_digest"]),
                }
            )
        )
    if not matches:
        raise StaleCommandError(
            f"Mission-wide Strategy head is absent for Mission {mission_id}"
        )
    if len(matches) != 1:
        raise WorkspaceIntegrityError(
            f"Mission {mission_id} has ambiguous current Strategy heads"
        )
    return matches[0]


def _active_executive_epoch_chains_from_connection(
    connection: sqlite3.Connection,
    mission_id: str,
) -> tuple[tuple[Mapping[str, Any], ...], ...]:
    result: list[tuple[Mapping[str, Any], ...]] = []
    for row in connection.execute(
        "SELECT DISTINCT executive_epoch_id FROM executive_epoch_event "
        "WHERE mission_id = ? ORDER BY executive_epoch_id",
        (mission_id,),
    ):
        chain = _read_executive_epoch_events_from_connection(
            connection,
            executive_epoch_id=str(row["executive_epoch_id"]),
            mission_id=mission_id,
        )
        if chain and str(chain[-1]["event_kind"]) in {"authorized", "bound"}:
            result.append(chain)
    return tuple(result)


def _authorized_mission_root(
    connection: sqlite3.Connection,
    chain: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any]:
    if not chain or chain[0]["event_kind"] != "authorized":
        raise WorkspaceIntegrityError("Executive Epoch lacks its authorization event")
    mission_id = str(chain[0]["mission_id"])
    event = chain[0]["event"]
    reference = _exact_owner_ref_from_connection(
        connection,
        event["mission_root"],
        expected_kind=IdentityKind.MISSION,
        expected_identity=mission_id,
        mission_id=mission_id,
    )
    return reference


def _checkpoint_reference_for_row(
    checkpoint: Mapping[str, Any] | None,
) -> Mapping[str, Any] | None:
    if checkpoint is None:
        return None
    return deep_freeze(
        {
            "checkpoint_id": str(checkpoint["checkpoint_id"]),
            "payload_sha256": str(checkpoint["payload_digest"]),
        }
    )


def _direct_checkpoint_exact_owner_refs(
    value: Any,
) -> tuple[object, ...]:
    """Extract only the direct exact-reference shape from one owner document."""

    from .mission_executive import OwnerRevisionRef

    found: dict[tuple[str, str, int], OwnerRevisionRef] = {}

    def visit(item: Any) -> None:
        if isinstance(item, Mapping):
            if set(item) == {
                "kind",
                "identity",
                "revision",
                "payload_sha256",
            }:
                reference = OwnerRevisionRef(
                    item["kind"],
                    item["identity"],
                    item["revision"],
                    item["payload_sha256"],
                )
                prior = found.get(reference.revision_identity)
                if prior is not None and prior != reference:
                    raise WorkspaceIntegrityError(
                        "direct owner document has conflicting exact references"
                    )
                found[reference.revision_identity] = reference
                return
            for nested in item.values():
                visit(nested)
        elif isinstance(item, (list, tuple)):
            for nested in item:
                visit(nested)

    visit(value)
    return tuple(sorted(found.values()))


def _resolve_direct_checkpoint_owner_from_connection(
    connection: sqlite3.Connection,
    reference: object,
    *,
    mission_id: str,
) -> object:
    """Resolve one checkpoint owner from the transaction's exact persisted cut."""

    from .mission_executive import OwnerRevisionRef, ResolvedOwnerRevision

    if type(reference) is not OwnerRevisionRef:
        raise TypeError("checkpoint Store resolver requires OwnerRevisionRef")
    direct_kind_by_name = {
        "mission": IdentityKind.MISSION,
        "strategy": IdentityKind.STRATEGY,
        "branch": IdentityKind.BRANCH,
        "context": IdentityKind.CONTEXT,
        "candidate": IdentityKind.CANDIDATE,
    }
    if reference.kind == "evidence":
        row = connection.execute(
            "SELECT * FROM evidence_item_revision "
            "WHERE evidence_id = ? AND revision = ?",
            (reference.identity, reference.revision),
        ).fetchone()
        if row is None:
            raise LookupError("Evidence owner revision is absent")
        spec = _AUXILIARY_SPECS[AuxiliaryTable.EVIDENCE_ITEM_REVISION]
        stored_values = {column: row[column] for column in spec.columns}
        if spec.stored_row_digest and str(row["row_digest"]) != _row_digest(
            AuxiliaryTable.EVIDENCE_ITEM_REVISION.value, stored_values
        ):
            raise WorkspaceIntegrityError(
                "checkpoint Evidence owner full-row digest is invalid"
            )
        values = {
            column: (
                loads_strict_json(str(row[column]))
                if column in spec.json_columns
                else row[column]
            )
            for column in spec.columns
        }
        roles = tuple(
            (
                int(item["ordinal"]),
                str(item["role"]),
                str(item["blob_sha256"]),
            )
            for item in connection.execute(
                "SELECT ordinal, role, blob_sha256 FROM evidence_blob "
                "WHERE evidence_id = ? AND evidence_revision = ? ORDER BY ordinal",
                (reference.identity, reference.revision),
            )
        )
        document = _evidence_revision_payload_from_values(values, roles)
        payload = canonical_payload(document)
        subject = document.get("subject")
        if (
            str(row["subtype"]) != "evidence_meaning"
            or payload.sha256 != str(row["payload_digest"])
            or payload.sha256 != reference.payload_sha256
            or not isinstance(subject, Mapping)
        ):
            raise WorkspaceIntegrityError(
                "checkpoint Evidence owner is not an exact Evidence-meaning revision"
            )
        owner_mission_id = subject.get("mission_id")
        outgoing = _direct_checkpoint_exact_owner_refs(
            (
                subject.get("interpreted_owner_inputs", ()),
                subject.get("dependencies", ()),
            )
        )
        head = _validated_evidence_head_from_connection(connection, reference.identity)
        is_current = head is not None and (
            int(head["revision"]),
            str(head["payload_digest"]),
        ) == (reference.revision, reference.payload_sha256)
    else:
        kind = direct_kind_by_name.get(reference.kind)
        if kind is None:
            raise LookupError(
                f"unsupported direct checkpoint owner kind {reference.kind!r}"
            )
        _exact_owner_ref_from_connection(
            connection,
            reference.to_mapping(),
            expected_kind=kind,
            expected_identity=(mission_id if kind is IdentityKind.MISSION else None),
            mission_id=mission_id,
        )
        revision_table, head_table = _REVISION_TABLES[kind]
        row = connection.execute(
            f"SELECT * FROM {revision_table} WHERE object_id = ? AND revision = ?",
            (reference.identity, reference.revision),
        ).fetchone()
        if row is None:  # pragma: no cover - exact-reference read already proved it
            raise LookupError("direct owner revision is absent")
        revision_values = {column: row[column] for column in _REVISION_DIGEST_COLUMNS}
        raw_document = str(row["payload_json"])
        document = loads_strict_json_object(raw_document)
        payload = canonical_payload(document)
        if (
            payload.text != raw_document
            or payload.sha256 != str(row["payload_digest"])
            or payload.sha256 != reference.payload_sha256
            or str(row["row_digest"]) != _row_digest(revision_table, revision_values)
        ):
            raise WorkspaceIntegrityError(
                f"checkpoint {reference.kind} owner row or payload digest is invalid"
            )
        owner_mission_id = document.get("mission_id")
        if kind is IdentityKind.MISSION:
            outgoing = ()
        elif kind in {IdentityKind.STRATEGY, IdentityKind.BRANCH}:
            outgoing = _direct_checkpoint_exact_owner_refs(document)
        elif kind is IdentityKind.CONTEXT:
            sources = document.get("owner_source_references", ())
            if not isinstance(sources, (list, tuple)):
                raise WorkspaceIntegrityError(
                    "checkpoint Context owner sources are not an ordered sequence"
                )
            outgoing = _direct_checkpoint_exact_owner_refs(
                tuple(
                    item.get("reference")
                    for item in sources
                    if isinstance(item, Mapping)
                )
            )
        else:
            from .candidate_revision import _candidate_v2_dependency_heads

            candidate_dependencies = _candidate_v2_dependency_heads(document)
            outgoing = tuple(
                OwnerRevisionRef(
                    item["kind"],
                    item["id"],
                    item["revision"],
                    item["digest_sha256"],
                )
                for item in candidate_dependencies
            )
        head = connection.execute(
            f"SELECT revision, payload_digest FROM {head_table} WHERE object_id = ?",
            (reference.identity,),
        ).fetchone()
        is_current = head is not None and (
            int(head["revision"]),
            str(head["payload_digest"]),
        ) == (reference.revision, reference.payload_sha256)
    if owner_mission_id != mission_id:
        raise WorkspaceIntegrityError(
            "checkpoint owner closure crosses its Mission boundary"
        )
    return ResolvedOwnerRevision(
        reference=reference,
        mission_id=mission_id,
        validated_document=document,
        outgoing_refs=outgoing,
        is_current_head=is_current,
    )


def _validate_direct_checkpoint_owner_cut(
    connection: sqlite3.Connection,
    *,
    document: Mapping[str, Any],
    mission_id: str,
) -> None:
    """Require the declared cut and pointers to equal current Store-backed facts."""

    from .json_delta import resolve_json_pointer
    from .mission_executive import (
        DirectCheckpointError,
        _owner_closure,
        owner_revision_ref_from_mapping,
    )

    mission_root = owner_revision_ref_from_mapping(document["mission_root"])
    strategy_root = owner_revision_ref_from_mapping(document["strategy_root"])
    try:
        closure, resolved = _owner_closure(
            (mission_root, strategy_root),
            lambda reference: _resolve_direct_checkpoint_owner_from_connection(
                connection,
                reference,
                mission_id=mission_id,
            ),
            mission_id=mission_id,
        )
    except DirectCheckpointError as exc:
        raise WorkspaceIntegrityError(
            "checkpoint owner closure is not the exact Store-backed graph"
        ) from exc
    root_keys = {
        mission_root.revision_identity,
        strategy_root.revision_identity,
    }
    expected_transitive = tuple(
        reference
        for reference in closure
        if reference.revision_identity not in root_keys
    )
    declared_transitive = tuple(
        sorted(
            owner_revision_ref_from_mapping(item)
            for item in document["transitive_owner_refs"]
        )
    )
    if declared_transitive != expected_transitive:
        raise WorkspaceIntegrityError(
            "checkpoint transitive owner refs are not the exact complete Store closure"
        )
    for pointer_kind in ("causal_pointers", "unresolved_pointers"):
        for index, pointer in enumerate(document[pointer_kind]):
            reference = owner_revision_ref_from_mapping(pointer["owner_ref"])
            resolved_owner = resolved.get(reference.revision_identity)
            if resolved_owner is None or resolved_owner.reference != reference:
                raise WorkspaceIntegrityError(
                    f"checkpoint {pointer_kind}[{index}] leaves the Store closure"
                )
            try:
                resolve_json_pointer(
                    resolved_owner.validated_document,
                    str(pointer["json_pointer"]),
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise WorkspaceIntegrityError(
                    f"checkpoint {pointer_kind}[{index}] does not resolve in its exact owner"
                ) from exc


def _validate_direct_checkpoint_projection(
    connection: sqlite3.Connection,
    *,
    chain: Sequence[Mapping[str, Any]],
    event: Mapping[str, Any],
    checkpoint_row: _PreparedAuxiliary,
    commit_no: int,
) -> None:
    mission_id = str(chain[0]["mission_id"])
    executive_epoch_id = str(chain[0]["executive_epoch_id"])
    document = loads_strict_json_object(str(checkpoint_row.values["document_json"]))
    checkpoint_id = _require_text(document.get("checkpoint_id"), "checkpoint_id")
    document_project_commit = document.get("project_commit")
    if (
        checkpoint_row.values["checkpoint_id"] != checkpoint_id
        or checkpoint_row.values["mission_id"] != mission_id
        or checkpoint_row.values["executive_epoch_id"] != executive_epoch_id
        or int(checkpoint_row.values["project_commit_no"]) != commit_no
        or checkpoint_row.values["payload_digest"] != canonical_payload(document).sha256
        or document.get("authoring_epoch_id") != executive_epoch_id
        or isinstance(document_project_commit, bool)
        or not isinstance(document_project_commit, int)
        or document_project_commit != commit_no
    ):
        raise WorkspaceIntegrityError(
            "continuation checkpoint row, document, epoch, or commit crosslink differs"
        )
    checkpoint_ref = _validate_checkpoint_reference(
        event["checkpoint_ref"],
        label="checkpoint event reference",
    )
    assert checkpoint_ref is not None
    if checkpoint_ref != {
        "checkpoint_id": checkpoint_id,
        "payload_sha256": str(checkpoint_row.values["payload_digest"]),
    }:
        raise WorkspaceIntegrityError(
            "checkpoint event reference differs from its immutable checkpoint row"
        )
    authorized_root = _authorized_mission_root(connection, chain)
    mission_root = _exact_owner_ref_from_connection(
        connection,
        document.get("mission_root"),
        expected_kind=IdentityKind.MISSION,
        expected_identity=mission_id,
        mission_id=mission_id,
    )
    if mission_root != authorized_root:
        raise StaleCommandError(
            "checkpoint Mission root differs from its active authorization"
        )
    _require_current_owner_ref(
        connection,
        mission_root,
        expected_kind=IdentityKind.MISSION,
    )
    strategy_root = _exact_owner_ref_from_connection(
        connection,
        document.get("strategy_root"),
        expected_kind=IdentityKind.STRATEGY,
        mission_id=mission_id,
    )
    if strategy_root != _mission_strategy_root_from_connection(connection, mission_id):
        raise StaleCommandError(
            "checkpoint Strategy root is not the unique current Mission Strategy"
        )
    _validate_direct_checkpoint_owner_cut(
        connection,
        document=document,
        mission_id=mission_id,
    )
    predecessor = _validate_checkpoint_reference(
        document.get("predecessor_checkpoint"),
        label="checkpoint predecessor",
        nullable=True,
    )
    if predecessor != chain[0]["event"]["predecessor_checkpoint"]:
        raise WorkspaceIntegrityError(
            "checkpoint predecessor differs from its authorization event"
        )
    locators = document.get("pending_capture_locators")
    if isinstance(locators, (str, bytes, bytearray)) or not isinstance(
        locators, (list, tuple)
    ):
        raise ValueError("pending capture locators must be an ordered sequence")
    seen: set[tuple[str, int]] = set()
    for locator in locators:
        if not isinstance(locator, Mapping) or set(locator) != {
            "capture_id",
            "artifact_ordinal",
        }:
            raise ValueError("pending capture locator has the wrong closed shape")
        capture_id = _require_text(locator["capture_id"], "pending capture_id")
        ordinal = locator["artifact_ordinal"]
        if (
            isinstance(ordinal, bool)
            or not isinstance(ordinal, int)
            or ordinal < 0
            or (capture_id, ordinal) in seen
        ):
            raise ValueError("pending capture locator identity is invalid or duplicate")
        seen.add((capture_id, ordinal))
        capture = connection.execute(
            "SELECT mission_id FROM raw_capture WHERE capture_id = ?",
            (capture_id,),
        ).fetchone()
        artifact = connection.execute(
            "SELECT 1 FROM raw_capture_artifact WHERE capture_id = ? AND ordinal = ?",
            (capture_id, ordinal),
        ).fetchone()
        if (
            capture is None
            or str(capture["mission_id"]) != mission_id
            or artifact is None
        ):
            raise StaleCommandError(
                "checkpoint pending capture artifact is absent or belongs to another Mission"
            )


def _require_reauthorization_fence_origin(
    connection: sqlite3.Connection,
    *,
    source: _SuccessorStorageCommandSource,
    authorized_root: Mapping[str, Any],
    fenced_mission: Mapping[str, Any],
    root_identity: str,
) -> None:
    """Bind the current revoked revision to the incident that actually fenced it.

    Several terminal Epochs can share one unchanged Mission root. Reconstruct
    the original writer envelope, whose typed source binds the exact Epoch,
    against its immutable journal digest; matching only the Mission root or
    fence payload cannot establish this provenance. No historical row changes.
    """
    mission_id = str(fenced_mission["mission_id"])
    journal = connection.execute(
        "SELECT j.*, p.canonical_authority_digest FROM mission_head h "
        "JOIN transition_journal j ON j.project_commit_no = h.project_commit_no "
        "JOIN project_commit p ON p.commit_no = j.project_commit_no "
        "WHERE h.object_id = ? AND h.revision = ?",
        (mission_id, source.expected_target_revision),
    ).fetchone()
    if journal is None or journal["command_kind"] != "fence_mission_revision":
        raise StaleCommandError("Mission reauthorization originating fence is absent")
    object_id = TypedWorkspaceId(IdentityKind.MISSION, mission_id)
    write = RevisionWrite(
        object_id=object_id,
        payload=fenced_mission,
        expected_revision=int(authorized_root["revision"]),
    )
    request = {
        "mission_id": mission_id,
        "semantic_payload_digest": canonical_payload(fenced_mission).sha256,
    }
    historical_source = _SuccessorStorageCommandSource(
        family=RevisionCommandFamily.MISSION,
        command_kind="fence_mission_revision",
        request_digest=canonical_payload(request).sha256,
        projection_digest=_successor_projection_digest((write,), (), ()),
        semantic_payload=fenced_mission,
        executive_epoch_id=str(source.semantic_payload["executive_epoch_id"]),
        target_head_key=object_id.key,
        expected_target_revision=int(authorized_root["revision"]),
        expected_target_payload_digest=str(authorized_root["payload_sha256"]),
        dependency_heads=(),
    )
    result = {
        "accepted": True,
        "stage": "fence_mission_revision",
        "canonical_effect": "none",
        "mathematical_effect": "none",
        "strategy_effect": "none",
    }
    common = {
        "project_id": str(journal["project_id"]),
        "root_identity": root_identity,
        "command_id": str(journal["command_id"]),
        "command_kind": "fence_mission_revision",
        "actor": str(journal["actor"]),
        "request": request,
        "expected_project_commit": _SUCCESSOR_LOCAL_PROJECT_COMMIT_SENTINEL,
        "expected_root_digest": _SUCCESSOR_LOCAL_ROOT_DIGEST_SENTINEL,
        "expected_canonical_authority_digest": str(journal["canonical_authority_digest"]),
    }
    authority = _issue_successor_command_authority(
        **common, source=historical_source, writes=(write,), result=result,
    )
    expected = _successor_bound_request_payload(
        **common,
        prepared=((write, canonical_payload(write.payload),
                   canonical_payload(write.authorization),
                   canonical_payload(write.terminal_history)),),
        frozen_auxiliary=(),
        evidence_head_advances=(),
        frozen_result=result,
        command_authority=authority,
        canonical_effect="none",
    )
    if expected.sha256 != str(journal["request_digest"]):
        raise StaleCommandError(
            "Mission reauthorization incident differs from the originating fence"
        )


def _validate_successor_epoch_transaction(
    connection: sqlite3.Connection,
    *,
    source: _SuccessorStorageCommandSource,
    prepared_auxiliary: Sequence[_PreparedAuxiliary],
    commit_no: int,
    root_identity: str,
) -> None:
    """Gate successor writes on one exact live Epoch inside the sole transaction."""

    if source.command_kind == "reauthorize_mission_revision":
        semantic = source.semantic_payload
        if set(semantic) != {
            "mission", "executive_epoch_id", "root_thread_id", "terminal_event_sha256"
        }:
            raise WorkspaceIntegrityError(
                "Mission reauthorization source has the wrong closed shape"
            )
        after = semantic["mission"]
        mission_id = _require_text(after.get("mission_id"), "mission_id")
        mission_key = TypedWorkspaceId(IdentityKind.MISSION, mission_id).key
        if (
            source.executive_epoch_id is not None
            or source.dependency_heads
            or prepared_auxiliary
            or source.target_head_key != mission_key
            or source.expected_target_revision is None
        ):
            raise WorkspaceIntegrityError(
                "Mission reauthorization must bind only its exact predecessor"
            )
        if _active_executive_epoch_chains_from_connection(connection, mission_id):
            raise StaleCommandError(
                "Mission reauthorization requires no authorized or bound Executive Epoch"
            )
        chain = _read_executive_epoch_events_from_connection(
            connection,
            executive_epoch_id=semantic["executive_epoch_id"],
            mission_id=mission_id,
        )
        if tuple(item["event_kind"] for item in chain) != (
            "authorized", "bound", "failed_before_checkpoint"
        ):
            raise StaleCommandError(
                "Mission reauthorization requires the exact failed bound Executive Epoch"
            )
        if (
            chain[1]["event"]["goal_thread_id"] != semantic["root_thread_id"]
            or chain[-1]["row_digest"] != semantic["terminal_event_sha256"]
        ):
            raise StaleCommandError(
                "Mission reauthorization incident root or terminal differs"
            )
        authorized_root = _authorized_mission_root(connection, chain)
        if not _current_mission_is_exact_fence_successor(connection, authorized_root):
            raise StaleCommandError(
                "Mission reauthorization requires the incident's exact fence successor"
            )
        if _successor_head_from_connection(connection, mission_key) != (
            source.expected_target_revision, source.expected_target_payload_digest
        ):
            raise StaleCommandError("Mission reauthorization predecessor is stale")
        predecessor = connection.execute(
            "SELECT payload_json FROM mission_revision "
            "WHERE object_id = ? AND revision = ?",
            (mission_id, source.expected_target_revision),
        ).fetchone()
        before = loads_strict_json_object(str(predecessor["payload_json"]))
        _require_reauthorization_fence_origin(
            connection,
            source=source,
            authorized_root=authorized_root,
            fenced_mission=before,
            root_identity=root_identity,
        )
        expected = direct_mission_reauthorization_successor(before)
        if canonical_payload(expected).sha256 != canonical_payload(after).sha256:
            raise WorkspaceIntegrityError(
                "Mission reauthorization payload is not the exact new grant"
            )
        return

    if source.command_kind == "migrate_mission_model_policy":
        after = source.semantic_payload
        mission_id = _require_text(after.get("mission_id"), "mission_id")
        mission_key = TypedWorkspaceId(IdentityKind.MISSION, mission_id).key
        if (
            source.executive_epoch_id is not None
            or source.dependency_heads
            or prepared_auxiliary
            or source.target_head_key != mission_key
            or source.expected_target_revision is None
        ):
            raise WorkspaceIntegrityError(
                "model migration must bind only one exact Mission predecessor"
            )
        if _active_executive_epoch_chains_from_connection(connection, mission_id):
            raise StaleCommandError(
                "model migration requires no authorized or bound Executive Epoch"
            )
        predecessor = connection.execute(
            "SELECT payload_json, payload_digest FROM mission_revision "
            "WHERE object_id = ? AND revision = ?",
            (mission_id, source.expected_target_revision),
        ).fetchone()
        if (
            predecessor is None
            or str(predecessor["payload_digest"])
            != source.expected_target_payload_digest
        ):
            raise StaleCommandError("model migration predecessor is absent or changed")
        if _successor_head_from_connection(connection, mission_key) != (
            source.expected_target_revision,
            source.expected_target_payload_digest,
        ):
            raise StaleCommandError("model migration Mission head is stale")
        before = loads_strict_json_object(str(predecessor["payload_json"]))
        expected = direct_mission_astra_successor(before)
        if canonical_payload(expected).sha256 != canonical_payload(after).sha256:
            raise WorkspaceIntegrityError(
                "model migration payload is not the exact authorized successor"
            )
        return

    if source.command_kind == "initialize_direct_mission_genesis":
        semantic = source.semantic_payload
        if set(semantic) != {
            "genesis_digest",
            "project_id",
            "mission_id",
            "authority",
            "heads",
        }:
            raise WorkspaceIntegrityError(
                "direct Mission genesis source has the wrong closed shape"
            )
        project_id = _require_text(semantic["project_id"], "project_id")
        mission_id = _require_text(semantic["mission_id"], "mission_id")
        genesis_digest = semantic["genesis_digest"]
        if (
            project_id
            != str(
                connection.execute(
                    "SELECT project_id FROM workspace_metadata WHERE singleton = 1"
                ).fetchone()["project_id"]
            )
            or not isinstance(genesis_digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", genesis_digest) is None
            or not isinstance(semantic["authority"], Mapping)
            or set(semantic["authority"])
            != _DIRECT_MISSION_GENESIS_AUTHORITY_KEYS
        ):
            raise WorkspaceIntegrityError(
                "direct Mission genesis identity or authority source is invalid"
            )
        metadata = connection.execute(
            "SELECT schema_version, root_digest_version, operating_mode, "
            "current_project_commit FROM workspace_metadata WHERE singleton = 1"
        ).fetchone()
        if (
            metadata is None
            or int(connection.execute("PRAGMA user_version").fetchone()[0])
            != int(metadata["schema_version"])
            or not is_direct_mission_generation(
                int(metadata["schema_version"]),
                int(metadata["root_digest_version"]),
                str(metadata["operating_mode"]),
            )
            or int(metadata["current_project_commit"]) != 0
            or commit_no != 1
        ):
            raise StaleCommandError(
                "direct Mission genesis requires an exact fresh direct Mission store"
            )
        current_head_count = sum(
            int(
                connection.execute(
                    f"SELECT COUNT(*) FROM {head_table}"
                ).fetchone()[0]
            )
            for _revision_table, head_table in _REVISION_TABLES.values()
        )
        if current_head_count != 0:
            raise StaleCommandError(
                "direct Mission genesis requires every current owner head to be absent"
            )
        if (
            connection.execute(
                "SELECT 1 FROM executive_epoch_event LIMIT 1"
            ).fetchone()
            is not None
            or connection.execute(
                "SELECT 1 FROM continuation_checkpoint LIMIT 1"
            ).fetchone()
            is not None
            or connection.execute(
                "SELECT 1 FROM mission_bundle_snapshot LIMIT 1"
            ).fetchone()
            is not None
        ):
            raise StaleCommandError(
                "direct Mission genesis requires no Epoch, checkpoint, or aggregate state"
            )
        heads = semantic["heads"]
        if not isinstance(heads, (list, tuple)) or len(heads) != 3:
            raise WorkspaceIntegrityError(
                "direct Mission genesis must bind exactly three revision-1 heads"
            )
        head_kinds: list[IdentityKind] = []
        for reference in heads:
            if not isinstance(reference, Mapping) or set(reference) != {
                "kind",
                "identity",
                "revision",
                "payload_sha256",
            }:
                raise WorkspaceIntegrityError(
                    "direct Mission genesis head has the wrong closed shape"
                )
            try:
                kind = IdentityKind(reference["kind"])
            except (TypeError, ValueError) as exc:
                raise WorkspaceIntegrityError(
                    "direct Mission genesis head kind is invalid"
                ) from exc
            if (
                kind
                not in {
                    IdentityKind.MISSION,
                    IdentityKind.BRANCH,
                    IdentityKind.STRATEGY,
                }
                or kind in head_kinds
                or reference["revision"] != 1
                or not isinstance(reference["payload_sha256"], str)
                or re.fullmatch(r"[0-9a-f]{64}", reference["payload_sha256"])
                is None
                or (
                    kind is IdentityKind.MISSION
                    and reference["identity"] != mission_id
                )
            ):
                raise WorkspaceIntegrityError(
                    "direct Mission genesis head identity or revision is invalid"
                )
            _require_text(reference["identity"], "genesis head identity")
            head_kinds.append(kind)
        if set(head_kinds) != {
            IdentityKind.MISSION,
            IdentityKind.BRANCH,
            IdentityKind.STRATEGY,
        }:
            raise WorkspaceIntegrityError(
                "direct Mission genesis head kinds are incomplete"
            )
        if (
            source.executive_epoch_id is not None
            or source.dependency_heads
            or prepared_auxiliary
        ):
            raise WorkspaceIntegrityError(
                "direct Mission genesis cannot bind an Epoch, prior owner, or auxiliary row"
            )
        return

    if source.command_kind == "commit_raw_capture":
        captures = tuple(
            item
            for item in prepared_auxiliary
            if item.table is AuxiliaryTable.RAW_CAPTURE
        )
        if len(captures) > 1:
            raise WorkspaceIntegrityError("raw capture projection is not singular")
        record = source.semantic_payload.get("record")
        if not isinstance(record, Mapping):
            raise WorkspaceIntegrityError("raw capture semantic record is absent")
        capture_epoch = record.get("executive_epoch_id")
        if capture_epoch != source.executive_epoch_id:
            raise WorkspaceIntegrityError(
                "raw capture Epoch differs from its successor command source"
            )
        if capture_epoch is None:
            return
        chain = _read_executive_epoch_events_from_connection(
            connection,
            executive_epoch_id=str(capture_epoch),
        )
        if not chain or str(chain[0]["mission_id"]) != str(record.get("mission_id")):
            raise StaleCommandError(
                "raw capture Executive Epoch is absent or belongs to another Mission"
            )
        return

    executive_epoch_id = _require_text(
        source.executive_epoch_id,
        "executive_epoch_id",
    )
    event_rows = tuple(
        item
        for item in prepared_auxiliary
        if item.table is AuxiliaryTable.EXECUTIVE_EPOCH_EVENT
    )
    if source.family is RevisionCommandFamily.HOST:
        if len(event_rows) != 1:
            raise WorkspaceIntegrityError("Host lifecycle projection lacks one event")
        event_row = event_rows[0]
        mission_id = str(event_row.values["mission_id"])
        event_kind = str(event_row.values["event_kind"])
        if (
            event_row.values["executive_epoch_id"] != executive_epoch_id
            or int(event_row.values["project_commit_no"]) != commit_no
        ):
            raise WorkspaceIntegrityError(
                "Host event identity or commit differs from its command"
            )
        event = _validate_executive_epoch_event_document(
            loads_strict_json_object(str(event_row.values["event_json"])),
            event_kind=event_kind,
            executive_epoch_id=executive_epoch_id,
            mission_id=mission_id,
        )
        chain = _read_executive_epoch_events_from_connection(
            connection,
            executive_epoch_id=executive_epoch_id,
            mission_id=mission_id,
        )
        if event_kind == "authorized":
            if chain:
                raise StaleCommandError(
                    "Executive Epoch authorization identity already exists"
                )
            if _active_executive_epoch_chains_from_connection(connection, mission_id):
                raise StaleCommandError(
                    "Mission already has a nonterminal Executive Epoch"
                )
            mission_root = _exact_owner_ref_from_connection(
                connection,
                event["mission_root"],
                expected_kind=IdentityKind.MISSION,
                expected_identity=mission_id,
                mission_id=mission_id,
            )
            _require_current_owner_ref(
                connection,
                mission_root,
                expected_kind=IdentityKind.MISSION,
            )
            predecessor = _validate_checkpoint_reference(
                event["predecessor_checkpoint"],
                label="authorized predecessor_checkpoint",
                nullable=True,
            )
            if predecessor != _checkpoint_reference_for_row(
                _latest_mission_checkpoint_from_connection(connection, mission_id)
            ):
                raise StaleCommandError(
                    "Executive Epoch authorization predecessor checkpoint is stale"
                )
            if (
                event_row.values["event_ordinal"] != 1
                or event_row.values["predecessor_event_ordinal"] is not None
                or event_row.values["predecessor_event_digest"] is not None
            ):
                raise WorkspaceIntegrityError(
                    "authorization event is not the first Epoch fact"
                )
            return
        expected_kinds = {
            "bound": ("authorized",),
            "checkpointed": ("authorized", "bound"),
            "failed_before_checkpoint": None,
        }
        chain_kinds = tuple(str(item["event_kind"]) for item in chain)
        if event_kind == "failed_before_checkpoint":
            valid_predecessor = chain_kinds in {
                ("authorized",),
                ("authorized", "bound"),
            }
        else:
            valid_predecessor = chain_kinds == expected_kinds[event_kind]
        if not valid_predecessor:
            raise StaleCommandError(
                f"{event_kind} event does not follow its exact legal predecessor"
            )
        predecessor = chain[-1]
        if (
            int(event_row.values["event_ordinal"]) != len(chain) + 1
            or int(event_row.values["predecessor_event_ordinal"])
            != int(predecessor["event_ordinal"])
            or str(event_row.values["predecessor_event_digest"])
            != str(predecessor["event_digest"])
        ):
            raise StaleCommandError("Executive Epoch event predecessor is stale")
        if event_kind == "bound":
            goal_thread_id = str(event["goal_thread_id"])
            for existing in connection.execute(
                "SELECT executive_epoch_id, event_json FROM executive_epoch_event "
                "WHERE mission_id = ? AND event_kind = 'bound' "
                "AND executive_epoch_id <> ?",
                (mission_id, executive_epoch_id),
            ):
                existing_event = loads_strict_json_object(str(existing["event_json"]))
                if existing_event.get("goal_thread_id") == goal_thread_id:
                    raise StaleCommandError(
                        "Goal thread is already bound to another Executive Epoch"
                    )
        authorized_root = _authorized_mission_root(connection, chain)
        if event_kind != "failed_before_checkpoint":
            _require_current_owner_ref(
                connection,
                authorized_root,
                expected_kind=IdentityKind.MISSION,
            )
        existing_checkpoint = _read_continuation_checkpoint_from_connection(
            connection,
            executive_epoch_id=executive_epoch_id,
        )
        if existing_checkpoint is not None:
            raise StaleCommandError("Executive Epoch already has a checkpoint")
        if event_kind == "checkpointed":
            checkpoints = tuple(
                item
                for item in prepared_auxiliary
                if item.table is AuxiliaryTable.CONTINUATION_CHECKPOINT
            )
            if len(checkpoints) != 1:
                raise WorkspaceIntegrityError(
                    "checkpoint command lacks one immutable checkpoint row"
                )
            _validate_direct_checkpoint_projection(
                connection,
                chain=chain,
                event=event,
                checkpoint_row=checkpoints[0],
                commit_no=commit_no,
            )
        return

    if source.command_kind == "fence_mission_revision":
        chain = _read_executive_epoch_events_from_connection(
            connection,
            executive_epoch_id=executive_epoch_id,
        )
        chain_kinds = tuple(str(item["event_kind"]) for item in chain)
        if chain_kinds not in {
            ("authorized", "bound"),
            ("authorized", "bound", "failed_before_checkpoint"),
        }:
            raise MissionFenceStaleCommandError(
                "Mission fence requires the exact bound or reconciled Executive Epoch",
                diagnostic_code="mission_fence_store_epoch_state_stale",
            )
        mission_id = str(chain[0]["mission_id"])
        authorized_root = _authorized_mission_root(connection, chain)
        try:
            _require_current_owner_ref(
                connection,
                authorized_root,
                expected_kind=IdentityKind.MISSION,
            )
        except StaleCommandError as exc:
            raise MissionFenceStaleCommandError(
                str(exc),
                diagnostic_code="mission_fence_store_authorized_root_stale",
            ) from exc
        mission_key = TypedWorkspaceId(IdentityKind.MISSION, mission_id).key
        if (
            source.target_head_key != mission_key
            or source.expected_target_revision != int(authorized_root["revision"])
            or source.expected_target_payload_digest
            != str(authorized_root["payload_sha256"])
        ):
            raise MissionFenceStaleCommandError(
                "Mission fence target differs from the authorized Mission root",
                diagnostic_code="mission_fence_store_target_stale",
            )
        predecessor = connection.execute(
            "SELECT payload_json FROM mission_revision "
            "WHERE object_id = ? AND revision = ?",
            (mission_id, int(authorized_root["revision"])),
        ).fetchone()
        if predecessor is None:
            raise MissionFenceStaleCommandError(
                "authorized Mission fence predecessor is absent",
                diagnostic_code="mission_fence_store_predecessor_absent",
            )
        before = loads_strict_json_object(str(predecessor["payload_json"]))
        after = source.semantic_payload
        if after.get("mission_id") != mission_id:
            raise MissionFenceStaleCommandError(
                "Mission fence payload belongs to another Mission",
                diagnostic_code="mission_fence_store_payload_mission_stale",
            )
        expected = direct_mission_fence_successor(
            before,
            fenced_at=after.get("fenced_at"),
        )
        if canonical_payload(expected).sha256 != canonical_payload(after).sha256:
            raise WorkspaceIntegrityError(
                "Mission fence payload is not the exact authorized-root successor"
            )
        return

    chain = _read_executive_epoch_events_from_connection(
        connection,
        executive_epoch_id=executive_epoch_id,
    )
    if tuple(str(item["event_kind"]) for item in chain) != (
        "authorized",
        "bound",
    ):
        raise StaleCommandError(
            "successor semantic command requires the exact current bound Executive Epoch"
        )
    mission_id = str(chain[0]["mission_id"])
    authorized_root = _authorized_mission_root(connection, chain)
    _require_current_owner_ref(
        connection,
        authorized_root,
        expected_kind=IdentityKind.MISSION,
    )
    declared_mission_id = source.semantic_payload.get("mission_id")
    semantic_record = source.semantic_payload.get("record")
    if declared_mission_id is None and isinstance(semantic_record, Mapping):
        declared_mission_id = semantic_record.get("mission_id")
        semantic_subject = semantic_record.get("subject")
        if declared_mission_id is None and isinstance(semantic_subject, Mapping):
            declared_mission_id = semantic_subject.get("mission_id")
    if declared_mission_id is not None and declared_mission_id != mission_id:
        raise StaleCommandError(
            "successor semantic payload belongs to another Mission than its Executive Epoch"
        )
    if source.command_kind == "commit_candidate_revision":
        provenance = source.semantic_payload.get("provenance")
        if (
            isinstance(provenance, Mapping)
            and provenance.get("kind") == "native_executive_epoch"
        ):
            from .mission_executive import (
                reissue_direct_executive_epoch_authority,
            )

            metadata = connection.execute(
                "SELECT project_id, root_identity, canonical_authority_digest "
                "FROM workspace_metadata WHERE singleton = 1"
            ).fetchone()
            if metadata is None:
                raise WorkspaceIntegrityError(
                    "Candidate native provenance has no workspace authority metadata"
                )
            try:
                active_authority = reissue_direct_executive_epoch_authority(
                    event_readbacks=chain,
                    project_id=str(metadata["project_id"]),
                    root_identity=str(metadata["root_identity"]),
                    canonical_authority_digest=str(
                        metadata["canonical_authority_digest"]
                    ),
                )
            except (TypeError, ValueError) as exc:
                raise WorkspaceIntegrityError(
                    "Candidate native provenance cannot derive one active bound authority"
                ) from exc
            if (
                provenance.get("executive_epoch_id")
                != active_authority.executive_epoch_id
                or provenance.get("executive_epoch_authority_sha256")
                != active_authority.authority_sha256
            ):
                raise StaleCommandError(
                    "Candidate native provenance differs from the active Store epoch binding"
                )
    if source.command_kind == "commit_capture_scope_annotation_revision":
        capture_id = source.semantic_payload.get("capture_id")
        capture = connection.execute(
            "SELECT mission_id FROM raw_capture WHERE capture_id = ?",
            (capture_id,),
        ).fetchone()
        if capture is None or str(capture["mission_id"]) != mission_id:
            raise StaleCommandError(
                "capture annotation source belongs to another Mission or is absent"
            )
    if source.command_kind in _EVIDENCE_REVISION_COMMAND_KINDS:
        for item in prepared_auxiliary:
            if item.table is not AuxiliaryTable.EVIDENCE_CAPTURE_SOURCE:
                continue
            capture = connection.execute(
                "SELECT mission_id FROM raw_capture WHERE capture_id = ?",
                (item.values["capture_id"],),
            ).fetchone()
            if capture is None or str(capture["mission_id"]) != mission_id:
                raise StaleCommandError(
                    "Evidence capture source belongs to another Mission or is absent"
                )
        for reference in source.semantic_payload.get("interpreted_inputs", ()):
            if reference["kind"] == "candidate":
                row = connection.execute(
                    "SELECT payload_json FROM candidate_revision "
                    "WHERE object_id = ? AND revision = ?",
                    (reference["identity"], reference["revision"]),
                ).fetchone()
                owner_mission_id = (
                    None
                    if row is None
                    else loads_strict_json_object(str(row["payload_json"])).get(
                        "mission_id"
                    )
                )
            else:
                row = connection.execute(
                    "SELECT subject_json FROM evidence_item_revision "
                    "WHERE evidence_id = ? AND revision = ?",
                    (reference["identity"], reference["revision"]),
                ).fetchone()
                owner_mission_id = (
                    None
                    if row is None
                    else loads_strict_json_object(str(row["subject_json"])).get(
                        "mission_id"
                    )
                )
            if owner_mission_id != mission_id:
                raise StaleCommandError(
                    "derived Evidence premise belongs to another Mission"
                )


def _validate_successor_lifecycle_storage(
    connection: sqlite3.Connection,
) -> None:
    """Validate direct lifecycle identity, active ownership, and checkpoint crosslinks."""

    active_by_mission: dict[str, str] = {}
    for row in connection.execute(
        "SELECT DISTINCT executive_epoch_id FROM executive_epoch_event "
        "ORDER BY executive_epoch_id"
    ):
        executive_epoch_id = str(row["executive_epoch_id"])
        chain = _read_executive_epoch_events_from_connection(
            connection,
            executive_epoch_id=executive_epoch_id,
        )
        if not chain:
            raise WorkspaceIntegrityError("Executive Epoch identity has no events")
        if any(
            int(current["project_commit_no"]) <= int(previous["project_commit_no"])
            for previous, current in zip(chain, chain[1:])
        ):
            raise WorkspaceIntegrityError(
                "Executive Epoch events do not advance through distinct project commits"
            )
        mission_id = str(chain[0]["mission_id"])
        authorized_root = _authorized_mission_root(connection, chain)
        authorization_commit = int(chain[0]["project_commit_no"])
        prior_row = connection.execute(
            "SELECT checkpoint_id FROM continuation_checkpoint "
            "WHERE mission_id = ? AND project_commit_no < ? "
            "ORDER BY project_commit_no DESC, checkpoint_id DESC LIMIT 1",
            (mission_id, authorization_commit),
        ).fetchone()
        prior_checkpoint = (
            None
            if prior_row is None
            else _read_continuation_checkpoint_from_connection(
                connection,
                checkpoint_id=str(prior_row["checkpoint_id"]),
                mission_id=mission_id,
            )
        )
        if chain[0]["event"]["predecessor_checkpoint"] != (
            _checkpoint_reference_for_row(prior_checkpoint)
        ):
            raise WorkspaceIntegrityError(
                "Executive Epoch authorization does not bind the latest prior checkpoint"
            )
        terminal_kind = str(chain[-1]["event_kind"])
        if terminal_kind in {"authorized", "bound"}:
            if mission_id in active_by_mission:
                raise WorkspaceIntegrityError(
                    "Mission has more than one nonterminal Executive Epoch"
                )
            active_by_mission[mission_id] = executive_epoch_id
            try:
                _require_current_owner_ref(
                    connection,
                    authorized_root,
                    expected_kind=IdentityKind.MISSION,
                )
            except StaleCommandError:
                if not _current_mission_is_exact_fence_successor(
                    connection,
                    authorized_root,
                ):
                    raise
        checkpoint = _read_continuation_checkpoint_from_connection(
            connection,
            executive_epoch_id=executive_epoch_id,
        )
        if terminal_kind == "checkpointed":
            if checkpoint is None:
                raise WorkspaceIntegrityError(
                    "checkpointed Executive Epoch has no immutable checkpoint"
                )
            document = checkpoint["document"]
            event = chain[-1]
            reference = _validate_checkpoint_reference(
                event["event"]["checkpoint_ref"],
                label="checkpoint event reference",
            )
            document_project_commit = document.get("project_commit")
            if (
                reference != _checkpoint_reference_for_row(checkpoint)
                or str(checkpoint["mission_id"]) != mission_id
                or str(checkpoint["executive_epoch_id"]) != executive_epoch_id
                or int(checkpoint["project_commit_no"])
                != int(event["project_commit_no"])
                or document.get("checkpoint_id") != checkpoint["checkpoint_id"]
                or document.get("authoring_epoch_id") != executive_epoch_id
                or isinstance(document_project_commit, bool)
                or not isinstance(document_project_commit, int)
                or document_project_commit != checkpoint["project_commit_no"]
                or document.get("predecessor_checkpoint")
                != chain[0]["event"]["predecessor_checkpoint"]
            ):
                raise WorkspaceIntegrityError(
                    "checkpoint row, document, event, or commit crosslink is invalid"
                )
            mission_root = _exact_owner_ref_from_connection(
                connection,
                document.get("mission_root"),
                expected_kind=IdentityKind.MISSION,
                expected_identity=mission_id,
                mission_id=mission_id,
            )
            if mission_root != authorized_root:
                raise WorkspaceIntegrityError(
                    "checkpoint Mission root differs from its authorization"
                )
            _exact_owner_ref_from_connection(
                connection,
                document.get("strategy_root"),
                expected_kind=IdentityKind.STRATEGY,
                mission_id=mission_id,
            )
            locators = document.get("pending_capture_locators")
            if isinstance(locators, (str, bytes, bytearray)) or not isinstance(
                locators, (list, tuple)
            ):
                raise WorkspaceIntegrityError(
                    "checkpoint pending capture locators are not an ordered sequence"
                )
            for locator in locators:
                if not isinstance(locator, Mapping):
                    raise WorkspaceIntegrityError(
                        "checkpoint pending capture locator is invalid"
                    )
                capture = connection.execute(
                    "SELECT mission_id FROM raw_capture WHERE capture_id = ?",
                    (locator.get("capture_id"),),
                ).fetchone()
                artifact = connection.execute(
                    "SELECT 1 FROM raw_capture_artifact "
                    "WHERE capture_id = ? AND ordinal = ?",
                    (locator.get("capture_id"), locator.get("artifact_ordinal")),
                ).fetchone()
                if (
                    capture is None
                    or str(capture["mission_id"]) != mission_id
                    or artifact is None
                ):
                    raise WorkspaceIntegrityError(
                        "checkpoint pending capture artifact crosslink is invalid"
                    )
        elif checkpoint is not None:
            raise WorkspaceIntegrityError(
                "non-checkpointed Executive Epoch owns a checkpoint row"
            )
    for row in connection.execute(
        "SELECT checkpoint_id FROM continuation_checkpoint ORDER BY checkpoint_id"
    ):
        checkpoint = _read_continuation_checkpoint_from_connection(
            connection,
            checkpoint_id=str(row["checkpoint_id"]),
        )
        if checkpoint is None:
            raise WorkspaceIntegrityError(
                "continuation checkpoint disappeared during integrity validation"
            )
        chain = _read_executive_epoch_events_from_connection(
            connection,
            executive_epoch_id=str(checkpoint["executive_epoch_id"]),
            mission_id=str(checkpoint["mission_id"]),
        )
        if not chain or str(chain[-1]["event_kind"]) != "checkpointed":
            raise WorkspaceIntegrityError(
                "continuation checkpoint has no terminal checkpoint event"
            )


def _successor_raw_capture_payload_from_connection(
    connection: sqlite3.Connection,
    *,
    capture_id: str,
) -> Mapping[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM raw_capture WHERE capture_id = ?",
        (capture_id,),
    ).fetchone()
    if row is None:
        return None
    spec = _AUXILIARY_SPECS[AuxiliaryTable.RAW_CAPTURE]
    if _row_digest(
        AuxiliaryTable.RAW_CAPTURE.value,
        {column: row[column] for column in spec.columns},
    ) != str(row["row_digest"]):
        raise WorkspaceIntegrityError("raw Capture exact row digest mismatch")
    return {
        "record": {
            "capture_id": str(row["capture_id"]),
            "project_id": str(row["project_id"]),
            "mission_id": str(row["mission_id"]),
            "executive_epoch_id": row["executive_epoch_id"],
            "capture_kind": str(row["capture_kind"]),
            "observation_id": str(row["observation_id"]),
            "assignment_id": str(row["assignment_id"]),
            "provenance": loads_strict_json_object(str(row["provenance_json"])),
            "completion": (
                loads_strict_json_object(str(row["completion_json"]))
                if row["completion_json"] is not None
                else None
            ),
        },
        "artifacts": [
            {
                "ordinal": int(item["ordinal"]),
                "role": str(item["role"]),
                "logical_name": str(item["logical_name"]),
                "blob_sha256": str(item["blob_sha256"]),
            }
            for item in connection.execute(
                "SELECT ordinal, role, logical_name, blob_sha256 "
                "FROM raw_capture_artifact WHERE capture_id = ? ORDER BY ordinal",
                (capture_id,),
            )
        ],
    }


def _validated_raw_capture_read_from_connection(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    capture_id: str,
    journal_index: _ValidatedJournalIndex | None = None,
) -> Mapping[str, Any] | None:
    """Bind an explicitly retrieved Capture inventory to its original write.

    The command writer emits Blob rows, its sole Capture, then its artifacts.
    At least one artifact is required, so its last auxiliary reference carries
    capture_id. The schema10 expression index navigates to that command; the
    exact journal and rows, rather than the extracted index value, prove custody.
    """

    payload = _successor_raw_capture_payload_from_connection(connection, capture_id=capture_id)
    if payload is None:
        return None
    row = connection.execute(
        "SELECT * FROM raw_capture WHERE capture_id = ?", (capture_id,),
    ).fetchone()
    if str(row["project_id"]) != project_id:
        raise WorkspaceIntegrityError("raw Capture belongs to another project")
    metadata = connection.execute(
        "SELECT root_digest_version, current_project_commit FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    if journal_index is None and int(metadata["root_digest_version"]) == 6:
        origins = tuple(connection.execute(
            "SELECT project_commit_no FROM transition_journal "
            "WHERE command_kind = 'commit_raw_capture' "
            "AND json_extract(auxiliary_writes_json, '$[#-1].primary_key.capture_id') = ?",
            (capture_id,),
        ))
        if len(origins) != 1 or not 0 < int(origins[0]["project_commit_no"]) <= int(
            metadata["current_project_commit"]
        ):
            raise WorkspaceIntegrityError("raw Capture lacks one exact command origin")
        journal = _validated_commit_envelope(
            connection, project_id=project_id, commit_no=int(origins[0]["project_commit_no"])
        )
        if journal is None:
            raise WorkspaceIntegrityError("raw Capture has no journaled command origin")
        _require_auxiliary_reference(journal, AuxiliaryTable.RAW_CAPTURE, row)
    else:
        spec = _AUXILIARY_SPECS[AuxiliaryTable.RAW_CAPTURE]
        if journal_index is None:
            journal_index = _validated_journal_index(connection, project_id=project_id)
        origin = _journaled_auxiliary_origin(
            connection, project_id=project_id, table=AuxiliaryTable.RAW_CAPTURE,
            row_values={column: row[column] for column in spec.columns},
            journal_index=journal_index,
        )
        journal = journal_index.journals_by_commit[origin.project_commit_no][0]
    artifacts = tuple(connection.execute(
        "SELECT * FROM raw_capture_artifact WHERE capture_id = ? ORDER BY ordinal",
        (capture_id,),
    ))
    expected_keys = {
        int(item["primary_key"]["ordinal"])
        for item in journal.auxiliary_writes
        if item["table"] == AuxiliaryTable.RAW_CAPTURE_ARTIFACT.value
        and item["primary_key"].get("capture_id") == capture_id
    }
    if expected_keys != {int(item["ordinal"]) for item in artifacts}:
        raise WorkspaceIntegrityError("raw Capture artifact inventory differs from its origin")
    for artifact in artifacts:
        _require_auxiliary_reference(journal, AuxiliaryTable.RAW_CAPTURE_ARTIFACT, artifact)
    return payload


def _validated_evidence_payload_from_row(
    connection: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    journal: _ValidatedTransitionJournalRow | None = None,
) -> Mapping[str, Any]:
    """Reconstruct one exact Evidence payload and validate its ordered Blob links."""

    spec = _AUXILIARY_SPECS[AuxiliaryTable.EVIDENCE_ITEM_REVISION]
    try:
        values = {
            column: loads_strict_json(str(row[column]))
            if column in spec.json_columns else row[column]
            for column in spec.columns
        }
        roles = tuple(connection.execute(
            "SELECT * FROM evidence_blob WHERE evidence_id = ? AND evidence_revision = ? "
            "ORDER BY ordinal", (row["evidence_id"], row["revision"]),
        ))
        if [int(item["ordinal"]) for item in roles] != list(range(len(roles))):
            raise WorkspaceIntegrityError("Evidence Blob ordinals are not contiguous")
        payload = _evidence_revision_payload_from_values(
            values,
            [(int(item["ordinal"]), str(item["role"]), str(item["blob_sha256"]))
             for item in roles],
        )
        if (
            canonical_payload(payload).sha256 != str(row["payload_digest"])
            or str(row["canonical_effect"]) != "none"
        ):
            raise WorkspaceIntegrityError("Evidence revision payload digest mismatch")
        if journal is not None:
            _require_auxiliary_reference(journal, AuxiliaryTable.EVIDENCE_ITEM_REVISION, row)
            for item in roles:
                _require_auxiliary_reference(journal, AuxiliaryTable.EVIDENCE_BLOB, item)
        return payload
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise WorkspaceIntegrityError("Evidence revision is not one exact persisted payload") from exc


def _successor_evidence_payload_from_connection(
    connection: sqlite3.Connection,
    *,
    evidence_id: str,
    revision: int,
) -> Mapping[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM evidence_item_revision WHERE evidence_id = ? AND revision = ?",
        (evidence_id, revision),
    ).fetchone()
    if row is None:
        return None
    record = dict(_validated_evidence_payload_from_row(connection, row))
    record.pop("revision")
    sources = [
        {
            "source_ordinal": int(source["source_ordinal"]),
            "capture_id": str(source["capture_id"]),
            "artifact_ordinal": int(source["artifact_ordinal"]),
            "exact_scope": loads_strict_json_object(str(source["exact_scope_json"])),
        }
        for source in connection.execute(
            "SELECT source_ordinal, capture_id, artifact_ordinal, exact_scope_json "
            "FROM evidence_capture_source WHERE evidence_id = ? AND evidence_revision = ? "
            "ORDER BY source_ordinal",
            (evidence_id, revision),
        )
    ]
    subject = record.get("subject")
    interpreted_inputs = (
        subject.get("interpreted_owner_inputs", [])
        if isinstance(subject, Mapping)
        else []
    )
    if not isinstance(interpreted_inputs, (list, tuple)):
        raise WorkspaceIntegrityError(
            "Evidence interpreted-owner inputs are not an ordered reference sequence"
        )
    return {
        "record": record,
        "sources": sources,
        "interpreted_inputs": list(interpreted_inputs),
    }


def _successor_annotation_payload_from_connection(
    connection: sqlite3.Connection,
    *,
    annotation_id: str,
    revision: int,
) -> Mapping[str, Any] | None:
    row = connection.execute(
        "SELECT * "
        "FROM capture_scope_annotation_revision "
        "WHERE annotation_id = ? AND revision = ?",
        (annotation_id, revision),
    ).fetchone()
    if row is None:
        return None
    payload = {
        "annotation_id": annotation_id,
        "capture_id": str(row["capture_id"]),
        "exact_scope": loads_strict_json_object(str(row["exact_scope_json"])),
        "lifecycle": str(row["lifecycle"]),
    }
    spec = _AUXILIARY_SPECS[AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_REVISION]
    if (
        canonical_payload(payload).sha256 != str(row["payload_digest"])
        or _row_digest(
            AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_REVISION.value,
            {column: row[column] for column in spec.columns},
        ) != str(row["row_digest"])
        or row["predecessor_revision"] != (None if revision == 1 else revision - 1)
    ):
        raise WorkspaceIntegrityError("capture annotation exact revision digest mismatch")
    return payload


def _resolve_successor_auxiliary_semantics(
    connection: sqlite3.Connection,
    prepared: Sequence[_PreparedAuxiliary],
    *,
    source: _SuccessorStorageCommandSource | None,
) -> tuple[tuple[_PreparedAuxiliary, ...], bool]:
    if (
        source is None
        or source.family is RevisionCommandFamily.HOST
        or source.command_kind
        in {
            "commit_context_revision",
            "commit_formal_session_revision",
            "fence_mission_revision",
            "migrate_mission_model_policy",
            "reauthorize_mission_revision",
            "commit_candidate_revision",
            "commit_branch_revision",
            "commit_strategy_revision",
        }
    ):
        return tuple(prepared), False
    if source.command_kind == "commit_raw_capture":
        normalized_prepared: list[_PreparedAuxiliary] = []
        blob_spec = _AUXILIARY_SPECS[AuxiliaryTable.BLOB]
        for item in prepared:
            if item.table is not AuxiliaryTable.BLOB:
                normalized_prepared.append(item)
                continue
            existing_blob = connection.execute(
                "SELECT "
                + ", ".join(blob_spec.columns)
                + " FROM blob WHERE sha256 = ?",
                (item.values["sha256"],),
            ).fetchone()
            if existing_blob is None:
                normalized_prepared.append(item)
                continue
            stable_columns = tuple(
                column
                for column in blob_spec.columns
                if column not in {"first_verified_at", "last_verified_at"}
            )
            if any(
                existing_blob[column] != item.values[column]
                for column in stable_columns
            ):
                raise StaleCommandError(
                    "raw capture CAS digest already has different stable Blob facts"
                )
            values = {column: existing_blob[column] for column in blob_spec.columns}
            row_payload = {
                "table": AuxiliaryTable.BLOB.value,
                "values": values,
            }
            normalized_prepared.append(
                _PreparedAuxiliary(
                    table=AuxiliaryTable.BLOB,
                    values=MappingProxyType(values),
                    row_digest=_digest(canonical_json_bytes(row_payload)),
                )
            )
        prepared = tuple(normalized_prepared)
        capture_rows = [
            item for item in prepared if item.table is AuxiliaryTable.RAW_CAPTURE
        ]
        if len(capture_rows) != 1:
            raise WorkspaceIntegrityError("raw capture projection is not singular")
        capture_id = str(capture_rows[0].values["capture_id"])
        if capture_id != canonical_raw_capture_id(
            project_id=str(capture_rows[0].values["project_id"]),
            capture_kind=str(capture_rows[0].values["capture_kind"]),
            observation_id=str(capture_rows[0].values["observation_id"]),
        ):
            raise WorkspaceIntegrityError(
                "raw capture projection has a non-canonical observation identity"
            )
        if (
            connection.execute(
                "SELECT 1 FROM mission_revision WHERE object_id = ? LIMIT 1",
                (capture_rows[0].values["mission_id"],),
            ).fetchone()
            is None
        ):
            raise StaleCommandError("raw capture references an absent Mission owner")
        identity_row = connection.execute(
            "SELECT capture_id FROM raw_capture WHERE project_id = ? "
            "AND capture_kind = ? AND observation_id = ?",
            (
                capture_rows[0].values["project_id"],
                capture_rows[0].values["capture_kind"],
                capture_rows[0].values["observation_id"],
            ),
        ).fetchone()
        if identity_row is not None and str(identity_row["capture_id"]) != capture_id:
            raise StaleCommandError(
                "raw capture observation identity already names another capture"
            )
        existing = _successor_raw_capture_payload_from_connection(
            connection,
            capture_id=capture_id,
        )
        if existing is None:
            return tuple(prepared), False
        if (
            canonical_payload(existing).sha256
            != canonical_payload(source.semantic_payload).sha256
        ):
            raise StaleCommandError("raw capture identity already has different facts")
        return (
            tuple(item for item in prepared if item.table is AuxiliaryTable.BLOB),
            True,
        )
    if source.command_kind == "initialize_direct_mission_genesis":
        if prepared:
            raise WorkspaceIntegrityError(
                "successor genesis cannot carry auxiliary rows"
            )
        return (), False
    if source.target_head_key is None:
        raise WorkspaceIntegrityError("successor semantic command has no target head")
    actual_head = _successor_head_from_connection(
        connection,
        source.target_head_key,
    )
    if source.command_kind in _EVIDENCE_REVISION_COMMAND_KINDS:
        evidence_id = source.target_head_key.removeprefix("evidence:")
        existing = (
            _successor_evidence_payload_from_connection(
                connection,
                evidence_id=evidence_id,
                revision=actual_head[0],
            )
            if actual_head is not None
            else None
        )
        removable = {
            AuxiliaryTable.EVIDENCE_ITEM_REVISION,
            AuxiliaryTable.EVIDENCE_CAPTURE_SOURCE,
        }
    elif source.command_kind == "commit_capture_scope_annotation_revision":
        annotation_id = source.target_head_key.removeprefix("capture_annotation:")
        existing = (
            _successor_annotation_payload_from_connection(
                connection,
                annotation_id=annotation_id,
                revision=actual_head[0],
            )
            if actual_head is not None
            else None
        )
        removable = {
            AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_REVISION,
            AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_HEAD,
        }
    else:
        raise WorkspaceIntegrityError("unsupported successor auxiliary command")
    if (
        existing is not None
        and canonical_payload(existing).sha256
        == canonical_payload(source.semantic_payload).sha256
    ):
        return (
            tuple(item for item in prepared if item.table not in removable),
            True,
        )
    expected_head = (
        None
        if source.expected_target_revision is None
        else (
            source.expected_target_revision,
            source.expected_target_payload_digest,
        )
    )
    if actual_head != expected_head:
        raise StaleCommandError(
            f"successor target head is stale: {source.target_head_key}"
        )
    return tuple(prepared), False


def _relation_json_object(value: Any, label: str) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str):
        try:
            return loads_strict_json_object(value)
        except ValueError as exc:
            raise ValueError(f"{label} is not a canonical JSON object") from exc
    raise ValueError(f"{label} is not a JSON object")


def _evidence_endpoint_record(
    connection: sqlite3.Connection,
    prepared_evidence: Mapping[tuple[str, int], Mapping[str, Any]],
    key: tuple[str, int],
    *,
    persisted_only: bool = False,
) -> Mapping[str, Any]:
    values = None if persisted_only else prepared_evidence.get(key)
    if values is None:
        row = connection.execute(
            "SELECT subtype, subject_json FROM evidence_item_revision "
            "WHERE evidence_id = ? AND revision = ?",
            key,
        ).fetchone()
        if row is None:
            raise StaleCommandError(
                f"Evidence relation endpoint is absent: {key[0]}@{key[1]}"
            )
        subtype = str(row["subtype"])
        subject = _relation_json_object(
            row["subject_json"],
            f"Evidence {key[0]}@{key[1]} subject",
        )
    else:
        subtype = str(values["subtype"])
        subject = _relation_json_object(
            values["subject_json"],
            f"Evidence {key[0]}@{key[1]} subject",
        )
    return MappingProxyType({"subtype": subtype, "subject": subject})


def _validate_requirement_relation_endpoints(
    connection: sqlite3.Connection,
    values: Mapping[str, Any],
    *,
    prepared_evidence: Mapping[tuple[str, int], Mapping[str, Any]],
    persisted_only: bool,
) -> ResolutionRequirementScope:
    scope = ResolutionRequirementScope.from_payload(
        _relation_json_object(
            values["scope_json"],
            f"resolution requirement {values['relation_id']} scope",
        )
    )
    source_key = (
        str(values["source_evidence_id"]),
        int(values["source_revision"]),
    )
    target_key = (
        str(values["target_evidence_id"]),
        int(values["target_revision"]),
    )
    if source_key == target_key:
        raise ValueError(
            "resolution requirement source and target Evidence must be distinct"
        )
    source = _evidence_endpoint_record(
        connection,
        prepared_evidence,
        source_key,
        persisted_only=persisted_only,
    )
    target = _evidence_endpoint_record(
        connection,
        prepared_evidence,
        target_key,
        persisted_only=persisted_only,
    )
    if (
        source["subtype"] != "session_output"
        or source["subject"].get("session_id") != scope.session_id
    ):
        raise ValueError(
            "resolution requirement source must be its exact Session output Evidence"
        )
    if (
        connection.execute(
            "SELECT 1 FROM session_settlement WHERE session_id = ? LIMIT 1",
            (scope.session_id,),
        ).fetchone()
        is None
    ):
        raise StaleCommandError(
            "resolution requirement source Session has no persisted settlement"
        )
    target_subject = target["subject"]
    if (
        target["subtype"] != "resolution_requirement"
        or target_subject.get("relation_id") != values["relation_id"]
        or target_subject.get("session_id") != scope.session_id
        or target_subject.get("requirement_kind") != scope.requirement_kind.value
    ):
        raise ValueError(
            "resolution requirement target Evidence subject does not bind the relation"
        )
    return scope


def _validate_resolution_relation_endpoints(
    connection: sqlite3.Connection,
    prepared_auxiliary: Sequence[_PreparedAuxiliary],
) -> None:
    """Enforce typed requirement/resolver roles against exact writer state."""

    prepared_evidence: dict[tuple[str, int], Mapping[str, Any]] = {}
    relation_rows: list[Mapping[str, Any]] = []
    for item in prepared_auxiliary:
        if item.table is AuxiliaryTable.EVIDENCE_ITEM_REVISION:
            key = (
                str(item.values["evidence_id"]),
                int(item.values["revision"]),
            )
            if key in prepared_evidence:
                raise ValueError("Evidence command repeats one Evidence revision")
            prepared_evidence[key] = item.values
        elif item.table is AuxiliaryTable.EVIDENCE_RELATION:
            relation_rows.append(item.values)

    pending_requirement_ids = {
        str(values["relation_id"])
        for values in relation_rows
        if values["relation_kind"] == "resolution_requirement"
    }
    for values in relation_rows:
        relation_kind = str(values["relation_kind"])
        if relation_kind == "resolution_requirement":
            _validate_requirement_relation_endpoints(
                connection,
                values,
                prepared_evidence=prepared_evidence,
                persisted_only=False,
            )
            continue
        if relation_kind != "consumer_use":
            continue
        raw_scope = _relation_json_object(
            values["scope_json"],
            f"consumer use {values['relation_id']} scope",
        )
        try:
            satisfaction = ResolutionRequirementSatisfactionScope.from_payload(
                raw_scope
            )
        except ValueError:
            # Historical ordinary consumer-use scopes are not resolution
            # satisfactions and retain their prior behavior.
            continue
        requirement_id = satisfaction.requirement_relation_id
        if requirement_id in pending_requirement_ids:
            raise StaleCommandError(
                "resolution satisfaction must follow its requirement in a later commit"
            )
        requirement = connection.execute(
            "SELECT relation_id, source_evidence_id, source_revision, "
            "target_evidence_id, target_revision, relation_kind, scope_json "
            "FROM evidence_relation WHERE relation_id = ?",
            (requirement_id,),
        ).fetchone()
        if requirement is None or str(requirement["relation_kind"]) != (
            "resolution_requirement"
        ):
            raise StaleCommandError(
                "resolution satisfaction has no persisted requirement relation"
            )
        _validate_requirement_relation_endpoints(
            connection,
            requirement,
            prepared_evidence={},
            persisted_only=True,
        )
        relation_target = (
            str(values["target_evidence_id"]),
            int(values["target_revision"]),
        )
        requirement_source = (
            str(requirement["source_evidence_id"]),
            int(requirement["source_revision"]),
        )
        requirement_target = (
            str(requirement["target_evidence_id"]),
            int(requirement["target_revision"]),
        )
        resolver_source = (
            str(values["source_evidence_id"]),
            int(values["source_revision"]),
        )
        if relation_target != requirement_target:
            raise ValueError(
                "resolution satisfaction must target the exact requirement Evidence"
            )
        _evidence_endpoint_record(
            connection,
            prepared_evidence,
            requirement_target,
            persisted_only=True,
        )
        _evidence_endpoint_record(
            connection,
            prepared_evidence,
            resolver_source,
        )
        if resolver_source in {requirement_source, requirement_target}:
            raise ValueError(
                "resolution satisfaction resolver must differ from original and target Evidence"
            )




def _resolve_identical_blob_reuses(
    connection: sqlite3.Connection,
    prepared: Sequence[_PreparedAuxiliary],
) -> frozenset[tuple[AuxiliaryTable, tuple[Any, ...]]]:
    """Treat an exact persisted Blob row as an idempotent content assertion.

    Blob identity is its SHA-256.  Different Evidence revisions may therefore
    cite the same immutable CAS object.  The complete metadata row must match;
    otherwise the new command is stale or is attempting to reinterpret an
    existing content identity.  The original prepared write remains in the
    sealed command envelope and journal, while the SQL INSERT is omitted.
    That keeps first execution and command replay byte-identical.
    """

    reused: set[tuple[AuxiliaryTable, tuple[Any, ...]]] = set()
    spec = _AUXILIARY_SPECS[AuxiliaryTable.BLOB]
    columns_sql = ", ".join(spec.columns)
    for item in prepared:
        if item.table is not AuxiliaryTable.BLOB:
            continue
        primary_key = tuple(item.values[column] for column in spec.primary_key)
        existing = connection.execute(
            f"SELECT {columns_sql} FROM blob WHERE sha256 = ?",
            primary_key,
        ).fetchone()
        if existing is None:
            continue
        mismatched = tuple(
            column for column in spec.columns if existing[column] != item.values[column]
        )
        if mismatched:
            raise StaleCommandError(
                "Blob SHA-256 already exists with different immutable metadata: "
                + ", ".join(mismatched)
            )
        reused.add((AuxiliaryTable.BLOB, primary_key))
    return frozenset(reused)


def _utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def _require_text(value: str, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    if "\x00" in value:
        raise ValueError(f"{label} cannot contain a NUL byte")
    return value.strip()


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def canonical_raw_capture_id(
    *,
    project_id: str,
    capture_kind: str,
    observation_id: str,
) -> str:
    """Return the sole identity for one project-local factual observation."""

    identity = {
        "project_id": _require_text(project_id, "project_id"),
        "capture_kind": capture_kind,
        "observation_id": _require_text(observation_id, "observation_id"),
    }
    if capture_kind not in {"assignment", "output"}:
        raise ValueError("capture_kind must be assignment or output")
    return f"raw-capture:{canonical_payload(identity).sha256[:48]}"


_CONTEXT_INLINE_MEDIA_TYPES = frozenset(
    {"text/plain", "application/json", "application/x-ndjson"}
)


def _context_blob_delivery_mode(
    *,
    media_type: str,
    encoding: str | None,
    supported_media_types: frozenset[str],
    supported_encodings: frozenset[str],
    binary_encoding_supported: bool,
    staged_input_supported: bool,
) -> str | None:
    """Return the exact policy-permitted delivery mode, or no delivery."""

    media_supported = (
        media_type in supported_media_types or "*/*" in supported_media_types
    )
    encoding_supported = (
        binary_encoding_supported
        if encoding is None
        else encoding in supported_encodings
    )
    if not media_supported or not encoding_supported:
        return None
    if media_type.casefold() in _CONTEXT_INLINE_MEDIA_TYPES and encoding == "utf-8":
        return "inline"
    if staged_input_supported:
        return "staged_copy"
    return None


def _historical_session_context_roots(
    session: Mapping[str, Any],
) -> tuple[Mapping[str, Any], ...]:
    """Enumerate Store-owned Candidate/Evidence roots retained by one Session."""

    roots: list[Mapping[str, Any]] = []
    for reference in session["input_references"]:
        if reference["kind"] not in {"candidate", "evidence"}:
            continue
        roots.append(
            deep_freeze(
                {
                    "kind": str(reference["kind"]),
                    "identity": str(reference["identity"]),
                    "revision": int(reference["revision"]),
                    "digest_sha256": (
                        str(reference["digest_sha256"])
                        if reference["kind"] == "evidence"
                        else None
                    ),
                    "reason": "historical_session_input",
                }
            )
        )
    requirement = session["resolution_requirement_ref"]
    if requirement is not None:
        roots.append(
            deep_freeze(
                {
                    "kind": "evidence",
                    "identity": str(requirement["requirement_evidence_id"]),
                    "revision": int(requirement["requirement_revision"]),
                    "digest_sha256": None,
                    "reason": "historical_session_resolution_requirement",
                }
            )
        )
    return tuple(roots)


def _object_from_json(text: str) -> Mapping[str, Any]:
    return deep_freeze(loads_strict_json_object(text))


def _validate_successor_head_key(key: str) -> None:
    key = _require_text(key, "successor head key")
    if key.startswith("evidence:"):
        TypedWorkspaceId(IdentityKind.CONTEXT, key.removeprefix("evidence:"))
        return
    if key.startswith("capture_annotation:"):
        TypedWorkspaceId(
            IdentityKind.CONTEXT,
            key.removeprefix("capture_annotation:"),
        )
        return
    TypedWorkspaceId.parse(key)


def _validate_typed_revision_row(
    object_id: TypedWorkspaceId,
    row: sqlite3.Row,
) -> None:
    """Validate exactly one persisted owner revision, without a history scan."""

    revision_table, _ = _REVISION_TABLES[object_id.kind]
    try:
        payload = canonical_payload(loads_strict_json_object(str(row["payload_json"])))
        authorization = canonical_payload(
            loads_strict_json_object(str(row["authorization_json"]))
        )
        terminal = canonical_payload(
            loads_strict_json_object(str(row["terminal_history_json"]))
        )
        revision = int(row["revision"])
        values = {column: row[column] for column in _REVISION_DIGEST_COLUMNS}
        if (
            str(row["object_id"]) != object_id.value
            or revision < 1
            or row["predecessor_revision"] != (None if revision == 1 else revision - 1)
            or payload.text != str(row["payload_json"])
            or payload.sha256 != str(row["payload_digest"])
            or authorization.text != str(row["authorization_json"])
            or terminal.text != str(row["terminal_history_json"])
            or _row_digest(revision_table, values) != str(row["row_digest"])
        ):
            raise WorkspaceIntegrityError(
                f"{object_id.kind.value} revision identity, payload, or full-row digest mismatch"
            )
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise WorkspaceIntegrityError(
            f"{object_id.kind.value} revision is not one exact persisted owner row"
        ) from exc


def _head_owner_journal(
    connection: sqlite3.Connection,
    head: sqlite3.Row,
) -> _ValidatedTransitionJournalRow:
    metadata = connection.execute(
        "SELECT project_id, current_project_commit FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    if metadata is None or not 0 < int(head["project_commit_no"]) <= int(
        metadata["current_project_commit"]
    ):
        raise WorkspaceIntegrityError("owner head has no valid project-commit ownership")
    journal = _validated_commit_envelope(
        connection,
        project_id=str(metadata["project_id"]),
        commit_no=int(head["project_commit_no"]),
    )
    if journal is None:
        raise WorkspaceIntegrityError("owner head has no exact journaled project commit")
    return journal


def _require_typed_revision_binding(
    journal: _ValidatedTransitionJournalRow,
    object_id: TypedWorkspaceId,
    row: sqlite3.Row,
) -> None:
    """Bind one exact row to its root6 journal commitment when the origin has one."""

    reference = RevisionRef(object_id, int(row["revision"])).key
    if journal.changed_head_rows_by_reference is not None:
        if journal.changed_head_rows_by_reference.get(reference) != {
            "reference": reference,
            "payload_digest": str(row["payload_digest"]),
            "row_digest": str(row["row_digest"]),
        }:
            raise WorkspaceIntegrityError("typed revision differs from its journaled row binding")
    elif reference not in journal.changed_head_references:
        raise WorkspaceIntegrityError("typed revision project-commit ownership mismatch")


_ACTIVE_AUDIT_JOURNAL_INDEX: ContextVar[_ValidatedJournalIndex | None] = ContextVar(
    "workspace_store_active_audit_journal_index", default=None
)


_RETAINED_HEAD_EMPTY_ROOT = hashlib.sha256(
    b"mathematical_research.retained_head.empty.v1\x00"
).hexdigest()
_RETAINED_HEAD_LEAF_FIELDS = (
    "transition_id", "kind", "object_id", "revision", "source_project_commit",
    "payload_digest", "revision_row_digest",
)


def _retained_head_leaf(project_id: str, member: Mapping[str, Any]) -> str:
    # Project scoping prevents replay even if two projects reuse an execution ID.
    return _digest(b"mathematical_research.retained_head.leaf.v1\x00" + canonical_json_bytes({
        "project_id": project_id,
        **{key: member[key] for key in _RETAINED_HEAD_LEAF_FIELDS},
    }))


def _retained_head_node(left: str, right: str) -> str:
    return _digest(b"mathematical_research.retained_head.node.v1\x00"
                   + bytes.fromhex(left) + bytes.fromhex(right))


def _retained_head_set(
    project_id: str, members: Sequence[Mapping[str, Any]],
) -> tuple[str, tuple[Mapping[str, Any], ...]]:
    """Materialize the migration-owned set; never called by routine validation."""
    ordered = sorted(members, key=lambda item: (item["kind"], item["object_id"]))
    if len({(item["kind"], item["object_id"]) for item in ordered}) != len(ordered):
        raise WorkspaceIntegrityError("duplicate retained-head membership identity")
    if not ordered:
        return _RETAINED_HEAD_EMPTY_ROOT, ()
    levels = [[_retained_head_leaf(project_id, item) for item in ordered]]
    while len(levels[-1]) > 1:
        level = levels[-1]
        levels.append([_retained_head_node(level[i], level[min(i + 1, len(level) - 1)])
                       for i in range(0, len(level), 2)])
    rows = []
    for ordinal, member in enumerate(ordered):
        position = ordinal
        siblings = []
        for level in levels[:-1]:
            siblings.append(level[min(position ^ 1, len(level) - 1)])
            position //= 2
        rows.append({**member, "ordinal": ordinal,
                     "proof_json": canonical_payload({"siblings": siblings}).text})
    return levels[-1][0], tuple(rows)


def _retained_head_member(transition_id: str, object_id: TypedWorkspaceId,
                          row: sqlite3.Row) -> dict[str, Any]:
    _validate_typed_revision_row(object_id, row)
    if int(row["revision"]) != 1:
        raise WorkspaceIntegrityError("retained head must be the exact genesis revision")
    return {
        "transition_id": transition_id, "kind": object_id.kind.value,
        "object_id": object_id.value, "revision": int(row["revision"]),
        "source_project_commit": 0, "payload_digest": str(row["payload_digest"]),
        "revision_row_digest": str(row["row_digest"]),
    }


def _validate_retained_head_proof(
    project_id: str, binding: Mapping[str, Any], *, root: str, count: int,
) -> None:
    """Verify one canonical path in O(log(count)), with no database enumeration."""
    try:
        ordinal = binding["ordinal"]
        if (type(count) is not int or count < 1 or count > 2**63 - 1
            or type(ordinal) is not int or not 0 <= ordinal < count
            or re.fullmatch(r"[0-9a-f]{64}", root) is None):
            raise ValueError("invalid ordinal/count/root")
        proof = loads_strict_json_object(binding["proof_json"])
        if (set(proof) != {"siblings"}
            or canonical_payload(proof).text != binding["proof_json"]
            or not isinstance(proof["siblings"], list)
            or len(proof["siblings"]) != (count - 1).bit_length()):
            raise ValueError("noncanonical proof or length")
        digest = _retained_head_leaf(project_id, binding)
        width, position = count, ordinal
        for sibling in proof["siblings"]:
            direction = "left" if position % 2 else "right"
            if (not isinstance(sibling, str)
                or re.fullmatch(r"[0-9a-f]{64}", sibling) is None
                or (position == width - 1 and width % 2 and sibling != digest)):
                raise ValueError("invalid sibling or direction")
            digest = (_retained_head_node(sibling, digest) if direction == "left"
                      else _retained_head_node(digest, sibling))
            position //= 2
            width = (width + 1) // 2
        if digest != root:
            raise ValueError("root mismatch")
    except (KeyError, TypeError, ValueError, UnicodeDecodeError) as exc:
        raise WorkspaceIntegrityError("retained-head membership proof is invalid: " + str(exc)) from exc


def _require_retained_head_binding(connection: sqlite3.Connection,
                                   object_id: TypedWorkspaceId, row: sqlite3.Row) -> None:
    transition = _validated_schema_v10_root_transition(connection)
    binding = connection.execute(
        "SELECT * FROM workspace_root_transition_retained_head "
        "WHERE transition_id = ? AND kind = ? AND object_id = ?",
        (transition.transition_id, object_id.kind.value, object_id.value),
    ).fetchone()
    expected = _retained_head_member(transition.transition_id, object_id, row)
    if binding is None or any(binding[key] != value for key, value in expected.items()):
        raise WorkspaceIntegrityError("selected retained head lacks its exact migration binding")
    project_id = str(connection.execute(
        "SELECT project_id FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()[0])
    _validate_retained_head_proof(project_id, binding, root=transition.retained_head_root,
                                count=transition.retained_head_count)


def _require_retained_genesis_revision(
    connection: sqlite3.Connection,
    object_id: TypedWorkspaceId,
    row: sqlite3.Row,
    *,
    journal_index: _ValidatedJournalIndex | None = None,
) -> None:
    """Authenticate a current inherited head or an explicit historical revision.

    Root6 current heads use one migration membership proof. Explicit historical
    access and older generations retain the source-bound recovery derivation;
    full audits forward their existing snapshot index.
    """
    if int(row["revision"]) != 1:
        raise WorkspaceIntegrityError("retained genesis origin must be revision one")
    metadata = connection.execute(
        "SELECT project_id, schema_version, root_digest_version, operating_mode "
        "FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    if metadata is None or not is_direct_mission_generation(
        int(metadata["schema_version"]), int(metadata["root_digest_version"]),
        str(metadata["operating_mode"]),
    ):
        raise WorkspaceIntegrityError("retained genesis origin requires a direct Mission generation")
    if int(metadata["root_digest_version"]) == 6 and journal_index is None:
        _require_retained_head_binding(connection, object_id, row)
        return
    if journal_index is None:
        scoped = _ACTIVE_AUDIT_JOURNAL_INDEX.get()
        if scoped is not None and scoped.connection is connection:
            journal_index = scoped
        else:
            journal_index = _validated_journal_index(connection, project_id=str(metadata["project_id"]))
    if journal_index.connection is not connection or journal_index.project_id != str(metadata["project_id"]):
        raise WorkspaceIntegrityError("retained genesis index belongs to another snapshot")
    if journal_index.legacy_prefix_digests is None:
        if _root5_auxiliary_cutover_project_commit(journal_index.journals) is None:
            raise WorkspaceIntegrityError("retained genesis origin has no authenticated legacy cutover")
        _direct_recovery_facts_from_connection(
            connection, project_id=str(metadata["project_id"]),
            cut_project_commit=None, journal_index=journal_index,
        )
    key = (object_id.kind, object_id.value, int(row["revision"]))
    if journal_index.legacy_prefix_digests.get(key) != str(row["payload_digest"]):
        raise WorkspaceIntegrityError("typed revision is not an authenticated retained genesis prefix")


def _typed_head_from_connection(
    connection: sqlite3.Connection,
    object_id: TypedWorkspaceId,
) -> sqlite3.Row | None:
    revision_table, head_table = _REVISION_TABLES[object_id.kind]
    head = connection.execute(
        f"SELECT * FROM {head_table} WHERE object_id = ?", (object_id.value,)
    ).fetchone()
    if head is None:
        return None
    row = connection.execute(
        f"SELECT * FROM {revision_table} WHERE object_id = ? AND revision = ?",
        (object_id.value, head["revision"]),
    ).fetchone()
    if row is None:
        raise WorkspaceIntegrityError(f"{object_id.kind.value} head revision is absent")
    _validate_typed_revision_row(object_id, row)
    if (
        str(head["payload_digest"]) != str(row["payload_digest"])
    ):
        raise WorkspaceIntegrityError(
            f"{object_id.kind.value} head projection or project-commit ownership mismatch"
        )
    if int(head["project_commit_no"]) == 0:
        _require_retained_genesis_revision(connection, object_id, row)
    else:
        journal = _head_owner_journal(connection, head)
        _require_typed_revision_binding(journal, object_id, row)
    return row


def _require_auxiliary_reference(
    journal: _ValidatedTransitionJournalRow,
    table: AuxiliaryTable,
    row: sqlite3.Row,
) -> None:
    spec = _AUXILIARY_SPECS[table]
    values = {column: row[column] for column in spec.columns}
    primary_key = {column: row[column] for column in spec.primary_key}
    expected = {
        "table": table.value,
        "primary_key": primary_key,
        "row_digest": _row_digest(table.value, values),
    }
    reference = journal.auxiliary_writes_by_identity.get(
        (table.value, canonical_json_bytes(primary_key))
    )
    if reference != expected or (
        spec.stored_row_digest and str(row["row_digest"]) != expected["row_digest"]
    ):
        raise WorkspaceIntegrityError(
            f"{table.value} exact row does not match its owner transition"
        )


def _validated_evidence_head_from_connection(
    connection: sqlite3.Connection,
    evidence_id: str,
) -> sqlite3.Row | None:
    head = connection.execute(
        "SELECT * FROM evidence_item_head WHERE evidence_id = ?", (evidence_id,)
    ).fetchone()
    if head is None:
        return None
    row = connection.execute(
        "SELECT * FROM evidence_item_revision WHERE evidence_id = ? AND revision = ?",
        (evidence_id, head["revision"]),
    ).fetchone()
    if row is None or str(head["payload_digest"]) != str(row["payload_digest"]):
        raise WorkspaceIntegrityError("Evidence head does not bind its exact revision")
    journal = _head_owner_journal(connection, head)
    advance = journal.evidence_head_advances_by_id.get(evidence_id)
    if advance is None or (
        advance["target_revision"] != int(head["revision"])
        or advance["target_payload_digest"] != str(head["payload_digest"])
    ):
        raise WorkspaceIntegrityError("Evidence head project-commit ownership mismatch")
    revision_created_here = (
        AuxiliaryTable.EVIDENCE_ITEM_REVISION.value,
        canonical_json_bytes(
            {"evidence_id": evidence_id, "revision": int(head["revision"])}
        ),
    ) in journal.auxiliary_writes_by_identity
    # A legal head advance may select an already persisted revision. Its exact
    # payload remains bound by the advance; closure reads retain origin checks.
    _validated_evidence_payload_from_row(
        connection, row, journal=journal if revision_created_here else None
    )
    if revision_created_here:
        _require_evidence_source_references(connection, row, journal)
    return head


def _require_evidence_source_references(
    connection: sqlite3.Connection,
    row: sqlite3.Row,
    journal: _ValidatedTransitionJournalRow,
) -> None:
    sources = tuple(connection.execute(
        "SELECT * FROM evidence_capture_source WHERE evidence_id = ? "
        "AND evidence_revision = ? ORDER BY source_ordinal",
        (row["evidence_id"], row["revision"]),
    ))
    expected_ordinals = journal.evidence_source_ordinals_by_revision.get(
        (str(row["evidence_id"]), int(row["revision"])), frozenset()
    )
    if expected_ordinals != {int(item["source_ordinal"]) for item in sources}:
        raise WorkspaceIntegrityError("Evidence capture-source inventory differs from its origin")
    for source in sources:
        _require_auxiliary_reference(journal, AuxiliaryTable.EVIDENCE_CAPTURE_SOURCE, source)


def _validated_annotation_head_from_connection(
    connection: sqlite3.Connection,
    annotation_id: str,
) -> sqlite3.Row | None:
    head = connection.execute(
        "SELECT * FROM capture_scope_annotation_head WHERE annotation_id = ?",
        (annotation_id,),
    ).fetchone()
    if head is None:
        return None
    row = connection.execute(
        "SELECT * FROM capture_scope_annotation_revision "
        "WHERE annotation_id = ? AND revision = ?",
        (annotation_id, head["revision"]),
    ).fetchone()
    if row is None or str(row["payload_digest"]) != str(head["payload_digest"]):
        raise WorkspaceIntegrityError("capture annotation head does not bind its revision")
    journal = _head_owner_journal(connection, head)
    _require_auxiliary_reference(journal, AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_HEAD, head)
    _require_auxiliary_reference(journal, AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_REVISION, row)
    _successor_annotation_payload_from_connection(
        connection, annotation_id=annotation_id, revision=int(head["revision"])
    )
    return head


def _successor_head_from_connection(
    connection: sqlite3.Connection,
    key: str,
) -> tuple[int, str] | None:
    _validate_successor_head_key(key)
    if key.startswith("evidence:"):
        row = _validated_evidence_head_from_connection(
            connection, key.removeprefix("evidence:")
        )
    elif key.startswith("capture_annotation:"):
        row = _validated_annotation_head_from_connection(
            connection, key.removeprefix("capture_annotation:")
        )
    else:
        object_id = TypedWorkspaceId.parse(key)
        row = _typed_head_from_connection(connection, object_id)
    if row is None:
        return None
    return int(row["revision"]), str(row["payload_digest"])


def _normalize_successor_dependency_heads(
    dependencies: Mapping[str, tuple[int, str]] | None,
) -> tuple[tuple[str, int, str], ...]:
    if dependencies is None:
        return ()
    if not isinstance(dependencies, Mapping):
        raise TypeError("expected_dependency_heads must be a mapping")
    normalized: list[tuple[str, int, str]] = []
    for key, value in dependencies.items():
        _validate_successor_head_key(key)
        if (
            not isinstance(value, (list, tuple))
            or len(value) != 2
            or isinstance(value[0], bool)
            or not isinstance(value[0], int)
            or value[0] < 1
            or not isinstance(value[1], str)
            or re.fullmatch(r"[0-9a-f]{64}", value[1]) is None
        ):
            raise ValueError(
                "each successor dependency must be an exact revision/digest pair"
            )
        normalized.append((key, value[0], value[1]))
    if len({item[0] for item in normalized}) != len(normalized):
        raise ValueError("successor dependency heads contain duplicate owner keys")
    return tuple(sorted(normalized))


def _validate_interpreted_evidence_inputs(
    connection: sqlite3.Connection,
    source: _SuccessorStorageCommandSource,
) -> None:
    """Resolve every derived-Evidence premise to one exact persisted owner revision."""

    if source.command_kind != _EVIDENCE_MEANING_COMMAND_KIND:
        return
    raw_inputs = source.semantic_payload.get("interpreted_inputs", ())
    if not raw_inputs:
        return
    record = source.semantic_payload.get("record")
    subject = record.get("subject") if isinstance(record, Mapping) else None
    if not isinstance(subject, Mapping) or canonical_json_bytes(
        subject.get("interpreted_owner_inputs")
    ) != canonical_json_bytes(raw_inputs):
        raise WorkspaceIntegrityError(
            "derived Evidence inputs differ from its persisted subject payload"
        )
    bound_dependencies = {
        key: (revision, digest) for key, revision, digest in source.dependency_heads
    }
    for reference in raw_inputs:
        kind = str(reference["kind"])
        identity = str(reference["identity"])
        revision = int(reference["revision"])
        digest = str(reference["payload_sha256"])
        if kind == "candidate":
            revision_table = "candidate_revision"
            head_table = "candidate_head"
            head_key = TypedWorkspaceId(IdentityKind.CANDIDATE, identity).key
        elif kind == "evidence":
            revision_table = "evidence_item_revision"
            head_table = "evidence_item_head"
            head_key = f"evidence:{identity}"
        else:  # Structural validation rejects this before command issuance.
            raise WorkspaceIntegrityError(
                "derived Evidence has a non-interpreted owner premise"
            )
        identity_column = "object_id" if kind == "candidate" else "evidence_id"
        persisted = connection.execute(
            f"SELECT payload_digest FROM {revision_table} "
            f"WHERE {identity_column} = ? AND revision = ?",
            (identity, revision),
        ).fetchone()
        if persisted is None or str(persisted["payload_digest"]) != digest:
            raise StaleCommandError(
                f"derived Evidence premise is absent or stale: "
                f"{kind}:{identity}@{revision}"
            )
        head = connection.execute(
            f"SELECT revision, payload_digest FROM {head_table} "
            f"WHERE {identity_column} = ?",
            (identity,),
        ).fetchone()
        if head is None:
            raise WorkspaceIntegrityError(
                f"derived Evidence premise has no current owner head: {head_key}"
            )
        current = (int(head["revision"]), str(head["payload_digest"]))
        if (
            current == (revision, digest)
            and bound_dependencies.get(head_key) != current
        ):
            raise StaleCommandError(
                f"current derived Evidence premise is not dependency-bound: {head_key}"
            )


_EVIDENCE_SEMANTIC_RECORD_KEYS = frozenset(
    {
        "evidence_id",
        "subtype",
        "subject",
        "exact_scope",
        "rigor",
        "limitations",
        "non_inferences",
        "security_classification",
        "retention",
        "blob_roles",
        "availability_state",
        "canonical_effect",
    }
)


def _evidence_from_semantic_record(
    value: object,
    *,
    revision: int,
) -> EvidenceItemRevision:
    if not isinstance(value, Mapping) or set(value) != _EVIDENCE_SEMANTIC_RECORD_KEYS:
        raise WorkspaceIntegrityError(
            "Evidence semantic record has the wrong closed shape"
        )
    return EvidenceItemRevision(
        evidence_id=str(value["evidence_id"]),
        revision=revision,
        subtype=str(value["subtype"]),
        subject=value["subject"],
        exact_scope=str(value["exact_scope"]),
        rigor=str(value["rigor"]),
        limitations=tuple(str(item) for item in value["limitations"]),
        non_inferences=tuple(str(item) for item in value["non_inferences"]),
        security_classification=str(value["security_classification"]),
        retention=str(value["retention"]),
        blob_roles=tuple((str(item[0]), str(item[1])) for item in value["blob_roles"]),
        availability_state=str(value["availability_state"]),
        canonical_effect=str(value["canonical_effect"]),
    )


def _candidate_author_root_thread(
    connection: sqlite3.Connection,
    candidate: Mapping[str, Any],
    *,
    candidate_revision: int | None = None,
    candidate_digest: str | None = None,
) -> str | None:
    """Resolve the root that authored one exact Candidate revision.

    Native Candidates carry their Executive Epoch directly.  Formal-attempt
    Candidates intentionally carry formal mathematical provenance instead, so
    their author is reconstructed from the immutable Candidate commit and the
    unique Executive Epoch lifecycle containing that project commit.  This
    uses existing causal custody rather than adding a second author record.
    """

    provenance = candidate.get("provenance")
    mission_id = candidate.get("mission_id")
    if not isinstance(mission_id, str):
        return None
    executive_epoch_id: str | None = None
    if isinstance(provenance, Mapping) and provenance.get("kind") == (
        "native_executive_epoch"
    ):
        declared_epoch = provenance.get("executive_epoch_id")
        if isinstance(declared_epoch, str):
            executive_epoch_id = declared_epoch

    if executive_epoch_id is None:
        candidate_id = candidate.get("candidate_id")
        if (
            not isinstance(candidate_id, str)
            or not isinstance(candidate_revision, int)
            or candidate_revision < 1
            or not isinstance(candidate_digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", candidate_digest) is None
        ):
            return None
        candidate_object_id = TypedWorkspaceId(IdentityKind.CANDIDATE, candidate_id)
        persisted = connection.execute(
            "SELECT * FROM candidate_revision "
            "WHERE object_id = ? AND revision = ?",
            (candidate_id, candidate_revision),
        ).fetchone()
        if persisted is None or str(persisted["payload_digest"]) != candidate_digest:
            raise WorkspaceIntegrityError(
                "Candidate author reconstruction does not bind the exact revision"
            )
        _validate_typed_revision_row(candidate_object_id, persisted)
        changed_head = f"candidate:{candidate_id}@{candidate_revision}"
        changed_heads_json = canonical_payload([changed_head]).text
        matching_commits = tuple(
            int(row["project_commit_no"])
            for row in connection.execute(
                "SELECT project_commit_no FROM transition_journal "
                "WHERE command_kind = 'commit_candidate_revision' "
                "AND changed_heads_json = ? ORDER BY project_commit_no LIMIT 2",
                (changed_heads_json,),
            )
        )
        if len(matching_commits) != 1:
            if not matching_commits:
                return None
            raise WorkspaceIntegrityError(
                "Candidate revision has ambiguous authoring transitions"
            )
        candidate_commit = matching_commits[0]
        metadata = connection.execute(
            "SELECT project_id FROM workspace_metadata WHERE singleton = 1"
        ).fetchone()
        if metadata is None:
            raise WorkspaceIntegrityError(
                "Candidate author reconstruction lacks workspace metadata"
            )
        journal = _validated_commit_envelope(
            connection,
            project_id=str(metadata["project_id"]),
            commit_no=candidate_commit,
        )
        if journal is None:
            raise WorkspaceIntegrityError(
                "Candidate revision has no journaled authoring transition"
            )
        _require_typed_revision_binding(journal, candidate_object_id, persisted)
        latest_epoch_event = connection.execute(
            "SELECT executive_epoch_id, event_kind FROM executive_epoch_event "
            "WHERE mission_id = ? AND project_commit_no < ? "
            "ORDER BY project_commit_no DESC, event_ordinal DESC LIMIT 1",
            (mission_id, candidate_commit),
        ).fetchone()
        if (
            latest_epoch_event is None
            or str(latest_epoch_event["event_kind"]) != "bound"
        ):
            return None
        executive_epoch_id = str(latest_epoch_event["executive_epoch_id"])

    chain = _read_executive_epoch_events_from_connection(
        connection,
        executive_epoch_id=executive_epoch_id,
        mission_id=mission_id,
    )
    bound = tuple(item for item in chain if str(item["event_kind"]) == "bound")
    if len(bound) != 1:
        raise WorkspaceIntegrityError(
            "Candidate A1 author provenance has no exact bound root thread"
        )
    return str(bound[0]["event"]["goal_thread_id"])


def _validate_candidate_a1_triage_inputs(
    store: "WorkspaceStore",
    connection: sqlite3.Connection,
    source: _SuccessorStorageCommandSource,
    prepared_auxiliary: Sequence[AuxiliaryWrite | _PreparedAuxiliary],
) -> None:
    """Bind one reserved triage finding to its exact A1, reviewer, and sources."""

    if source.command_kind != _CANDIDATE_A1_TRIAGE_COMMAND_KIND:
        return
    evidence = _evidence_from_semantic_record(
        source.semantic_payload.get("record"),
        revision=1,
    )
    try:
        triage = candidate_a1_triage_from_evidence(evidence)
    except (TypeError, ValueError) as exc:
        raise WorkspaceIntegrityError(
            "Candidate A1 triage Evidence is not the exact reserved contract"
        ) from exc
    if source.target_head_key != f"evidence:{triage.evidence.evidence_id}":
        raise WorkspaceIntegrityError(
            "Candidate A1 triage target differs from its deterministic Evidence identity"
        )
    candidate_ref = triage.candidate_ref
    candidate_row = connection.execute(
        "SELECT payload_json, payload_digest FROM candidate_revision "
        "WHERE object_id = ? AND revision = ?",
        (candidate_ref.candidate_id, candidate_ref.revision),
    ).fetchone()
    if candidate_row is None or str(candidate_row["payload_digest"]) != (
        candidate_ref.digest_sha256
    ):
        raise StaleCommandError(
            "Candidate A1 triage does not bind one exact persisted Candidate revision"
        )
    candidate = loads_strict_json_object(str(candidate_row["payload_json"]))
    candidate_mission_id = candidate.get("mission_id")
    if candidate_mission_id is None:
        author = candidate.get("author")
        candidate_mission_id = (
            author.get("mission_id") if isinstance(author, Mapping) else None
        )
    if candidate_mission_id != candidate_ref.mission_id:
        raise StaleCommandError("Candidate A1 triage belongs to another Mission")
    metadata = connection.execute(
        "SELECT * FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    if metadata is None:
        raise WorkspaceIntegrityError("Candidate A1 triage has no workspace metadata")
    _candidate_a1_material(
        store,
        connection,
        candidate=candidate,
        candidate_revision=candidate_ref.revision,
        candidate_digest=candidate_ref.digest_sha256,
        metadata=metadata,
        require_open=True,
    )

    chain = _read_executive_epoch_events_from_connection(
        connection,
        executive_epoch_id=str(source.executive_epoch_id),
        mission_id=candidate_ref.mission_id,
    )
    bound = tuple(item for item in chain if str(item["event_kind"]) == "bound")
    if len(bound) != 1:
        raise WorkspaceIntegrityError(
            "Candidate A1 triage requires one exact active root thread"
        )
    root_thread_id = str(bound[0]["event"]["goal_thread_id"])
    reviewer = triage.reviewer
    if (
        reviewer.root_thread_id != root_thread_id
        or reviewer.parent_thread_id != root_thread_id
        or reviewer.reviewer_thread_id == root_thread_id
    ):
        raise StaleCommandError(
            "Candidate A1 triage reviewer is not the active root's exact direct child"
        )
    candidate_author_root = _candidate_author_root_thread(
        connection,
        candidate,
        candidate_revision=candidate_ref.revision,
        candidate_digest=candidate_ref.digest_sha256,
    )
    historical_author = candidate.get("author")
    historical_principal = (
        historical_author.get("principal_id")
        if isinstance(historical_author, Mapping)
        else None
    )
    if reviewer.reviewer_thread_id == candidate_author_root or (
        isinstance(historical_principal, str)
        and reviewer.reviewer_identity == historical_principal
    ):
        raise StaleCommandError(
            "Candidate A1 triage reviewer cannot be the Candidate author"
        )

    context_key = reviewer.context_id
    if not context_key.startswith("context:"):
        raise WorkspaceIntegrityError(
            "Candidate A1 triage reviewer Context identity is not typed"
        )
    context_id = context_key.removeprefix("context:")
    context_row = connection.execute(
        "SELECT payload_json, payload_digest FROM context_revision "
        "WHERE object_id = ? AND revision = ?",
        (context_id, reviewer.context_revision),
    ).fetchone()
    if context_row is None or str(context_row["payload_digest"]) != (
        reviewer.context_digest_sha256
    ):
        raise StaleCommandError(
            "Candidate A1 triage reviewer Context is absent or stale"
        )
    context = loads_strict_json_object(str(context_row["payload_json"]))
    if context.get("mission_id") != candidate_ref.mission_id:
        raise StaleCommandError(
            "Candidate A1 triage reviewer Context belongs to another Mission"
        )

    source_rows = tuple(
        item
        for item in prepared_auxiliary
        if item.table is AuxiliaryTable.EVIDENCE_CAPTURE_SOURCE
    )
    if len(source_rows) != 1:
        raise WorkspaceIntegrityError(
            "Candidate A1 triage requires one exact captured reviewer submission"
        )
    source_row = source_rows[0]
    if (
        int(source_row.values["source_ordinal"]) != 0
        or int(source_row.values["artifact_ordinal"]) != 0
    ):
        raise WorkspaceIntegrityError(
            "Candidate A1 triage reviewer submission must be capture artifact zero"
        )
    captured = _validated_raw_capture_read_from_connection(
        connection, project_id=store.project_id,
        capture_id=str(source_row.values["capture_id"]),
    )
    capture = None if captured is None else captured["record"]
    if capture is None:
        raise StaleCommandError("Candidate A1 triage reviewer capture is absent")
    capture_provenance = capture["provenance"]
    if (
        str(capture["mission_id"]) != candidate_ref.mission_id
        or str(capture["capture_kind"]) != "output"
        or str(capture["assignment_id"]) != reviewer.reviewer_thread_id
        or capture_provenance.get("bridge") != "native_host_observation"
        or capture_provenance.get("material_kind") != "output"
        or capture_provenance.get("root_thread_id") != reviewer.root_thread_id
        or capture_provenance.get("parent_thread_id") != reviewer.parent_thread_id
        or capture_provenance.get("child_thread_id") != reviewer.reviewer_thread_id
    ):
        raise StaleCommandError(
            "Candidate A1 triage reviewer capture differs from its exact child lineage"
        )

    for reference in triage.cited_basis:
        row = connection.execute(
            "SELECT subject_json, payload_digest, availability_state "
            "FROM evidence_item_revision WHERE evidence_id = ? AND revision = ?",
            (reference.evidence_id, reference.revision),
        ).fetchone()
        subject = (
            None if row is None else loads_strict_json_object(str(row["subject_json"]))
        )
        if (
            row is None
            or str(row["payload_digest"]) != reference.digest_sha256
            or str(row["availability_state"]) != "verified_available"
            or subject is None
            or subject.get("mission_id") != reference.mission_id
            or reference.mission_id != candidate_ref.mission_id
        ):
            raise StaleCommandError(
                "Candidate A1 triage cited Evidence is absent, stale, or cross-Mission"
            )


def _admission_evidence_from_connection(
    connection: sqlite3.Connection,
    *,
    evidence_id: str,
    subtype: str,
) -> EvidenceItemRevision | None:
    head = _validated_evidence_head_from_connection(connection, evidence_id)
    payload = _successor_evidence_payload_from_connection(
        connection,
        evidence_id=evidence_id,
        revision=1,
    )
    if payload is None:
        return None
    if head is None or int(head["revision"]) != 1:
        raise WorkspaceIntegrityError("Admission Evidence lacks its exact immutable head")
    record = payload.get("record")
    evidence = _evidence_from_semantic_record(record, revision=1)
    if evidence.subtype != subtype:
        raise WorkspaceIntegrityError(
            "complete-claim Admission Evidence identity has the wrong subtype"
        )
    return evidence


def _candidate_admission_source_closure_from_connection(
    connection: sqlite3.Connection,
    *,
    mission_id: str,
    candidate_ref: CandidateA1Ref,
) -> tuple[AdmissionOwnerRevisionRef, ...]:
    """Reconstruct only the exact owner graph authored by the Candidate."""

    from .mission_executive import OwnerRevisionRef

    allowed = {"evidence", "context", "branch", "candidate"}
    root = OwnerRevisionRef(
        "candidate",
        candidate_ref.candidate_id,
        candidate_ref.revision,
        candidate_ref.digest_sha256,
    )
    def outgoing(reference: Any) -> tuple[Any, ...]:
        if reference.kind != "evidence":
            resolved = _resolve_direct_checkpoint_owner_from_connection(
                connection,
                reference,
                mission_id=mission_id,
            )
            if reference.kind == "candidate":
                document = resolved.validated_document
                rows = list(document.get("supporting_refs", ()))
                for edge in document.get("argument_edges", ()):
                    rows.extend(edge["authority"].get("refs", ()))
                return tuple(
                    OwnerRevisionRef(
                        kind=str(item["kind"]),
                        identity=str(item["id"]),
                        revision=int(item["revision"]),
                        payload_sha256=str(item["digest_sha256"]),
                    )
                    for item in rows
                    if item["kind"] in allowed
                )
            if reference.kind == "branch":
                return tuple(
                    item
                    for item in _direct_checkpoint_exact_owner_refs(
                        resolved.validated_document.get("owner_refs", ())
                    )
                    if item.kind in allowed
                )
            return tuple(resolved.outgoing_refs)
        payload = _successor_evidence_payload_from_connection(
            connection,
            evidence_id=reference.identity,
            revision=reference.revision,
        )
        if payload is None:
            raise StaleCommandError("Admission Evidence basis is absent")
        record = payload["record"]
        full_record = {**record, "revision": reference.revision}
        if (
            canonical_payload(full_record).sha256 != reference.payload_sha256
            or record.get("subject", {}).get("mission_id") != mission_id
            or record.get("subtype") in ADMISSION_RESERVED_SUBTYPES
            or record.get("subtype") == CANDIDATE_A1_TRIAGE_EVIDENCE_SUBTYPE
        ):
            raise WorkspaceIntegrityError(
                "Admission Evidence basis is stale, cross-Mission, or reserved"
            )
        refs = _direct_checkpoint_exact_owner_refs(
            (
                record.get("subject", {}).get("interpreted_owner_inputs", ()),
                record.get("subject", {}).get("dependencies", ()),
            )
        )
        return tuple(refs)

    root_outgoing = outgoing(root)
    pending = {
        canonical_json_bytes(item.to_mapping()): item
        for item in root_outgoing
        if item.kind in allowed and item != root
    }
    closure: dict[bytes, object] = {}
    root_key = canonical_json_bytes(root.to_mapping())
    while pending:
        key = min(pending)
        reference = pending.pop(key)
        if key in closure or key == root_key:
            continue
        closure[key] = reference
        for nested in outgoing(reference):
            nested_key = canonical_json_bytes(nested.to_mapping())
            if (
                nested.kind in allowed
                and nested_key != root_key
                and nested_key not in closure
            ):
                pending[nested_key] = nested
    return tuple(
        AdmissionOwnerRevisionRef(
            kind=closure[key].kind,
            identity=closure[key].identity,
            revision=closure[key].revision,
            payload_sha256=closure[key].payload_sha256,
        )
        for key in sorted(closure)
    )


def _admission_case_from_connection(
    connection: sqlite3.Connection,
    case_ref: AdmissionEvidenceRef,
) -> AdmissionCaseRecord:
    evidence = _admission_evidence_from_connection(
        connection,
        evidence_id=case_ref.evidence_id,
        subtype=ADMISSION_CASE_EVIDENCE_SUBTYPE,
    )
    if evidence is None:
        raise StaleCommandError("Admission Case is absent")
    record = admission_case_from_evidence(evidence)
    if record.payload_digest != case_ref.payload_sha256 or case_ref.revision != 1:
        raise StaleCommandError("Admission Case ref is stale")
    return record


def _admission_review_from_connection(
    connection: sqlite3.Connection,
    review_ref: AdmissionEvidenceRef,
) -> AdmissionReviewRecord:
    evidence = _admission_evidence_from_connection(
        connection,
        evidence_id=review_ref.evidence_id,
        subtype=ADMISSION_REVIEW_EVIDENCE_SUBTYPE,
    )
    if evidence is None:
        raise StaleCommandError("Admission Review is absent")
    record = admission_review_from_evidence(evidence)
    if record.payload_digest != review_ref.payload_sha256 or review_ref.revision != 1:
        raise StaleCommandError("Admission Review ref is stale")
    return record


def _admission_lineage_authority_violation(
    *,
    case: AdmissionCaseRecord,
    review: AdmissionReviewRecord,
    decision: AdmissionDecisionRecord,
    candidate_ref: CandidateA1Ref,
) -> str | None:
    """Return the first exact persisted Admission lineage-authority defect."""

    case_ref = AdmissionEvidenceRef(
        case.evidence.evidence_id,
        case.evidence.revision,
        case.payload_digest,
    )
    review_ref = AdmissionEvidenceRef(
        review.evidence.evidence_id,
        review.evidence.revision,
        review.payload_digest,
    )
    authorized_basis = {
        *case.source_closure,
        AdmissionOwnerRevisionRef(
            kind="candidate",
            identity=candidate_ref.candidate_id,
            revision=candidate_ref.revision,
            payload_sha256=candidate_ref.digest_sha256,
        ),
    }
    if case.candidate_ref != candidate_ref:
        return "Case Candidate differs"
    if review.candidate_ref != candidate_ref or review.case_ref != case_ref:
        return "Review lineage differs"
    if (
        decision.candidate_ref != candidate_ref
        or decision.case_ref != case_ref
        or decision.review_ref != review_ref
    ):
        return "Decision lineage differs"
    if any(item not in authorized_basis for item in review.cited_basis):
        return "Review cited basis leaves the exact Case"
    if any(item not in authorized_basis for item in decision.cited_basis):
        return "Decision cited basis leaves the exact Case"
    candidate_author_thread_id = case.candidate_author_thread_id
    if (
        case.triage_reviewer_thread_id == candidate_author_thread_id
        or review.reviewer.thread_id
        in {candidate_author_thread_id, case.triage_reviewer_thread_id}
        or decision.admitter.thread_id
        in {
            candidate_author_thread_id,
            case.triage_reviewer_thread_id,
            review.reviewer.thread_id,
        }
    ):
        return "Admission roles are not thread-disjoint from the exact Candidate lineage"
    return None


def _candidate_a1_admission_rejection_from_connection(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    candidate_ref: CandidateA1Ref,
) -> Mapping[str, Any] | None:
    """Derive one exact A1 rejection solely from its persisted Decision Evidence."""

    case_evidence = _admission_evidence_from_connection(
        connection,
        evidence_id=admission_case_evidence_id(project_id, candidate_ref),
        subtype=ADMISSION_CASE_EVIDENCE_SUBTYPE,
    )
    if case_evidence is None:
        return None
    case = admission_case_from_evidence(case_evidence)
    if case.project_id != project_id or case.candidate_ref != candidate_ref:
        raise WorkspaceIntegrityError("Admission Case differs from its exact Candidate A1")
    case_ref = AdmissionEvidenceRef(
        case.evidence.evidence_id,
        case.evidence.revision,
        case.payload_digest,
    )
    review_evidence = _admission_evidence_from_connection(
        connection,
        evidence_id=admission_review_evidence_id(case_ref),
        subtype=ADMISSION_REVIEW_EVIDENCE_SUBTYPE,
    )
    if review_evidence is None:
        return None
    review = admission_review_from_evidence(review_evidence)
    if review.case_ref != case_ref or review.candidate_ref != candidate_ref:
        raise WorkspaceIntegrityError(
            "Admission Review differs from its exact Candidate A1 Case"
        )
    review_ref = AdmissionEvidenceRef(
        review.evidence.evidence_id,
        review.evidence.revision,
        review.payload_digest,
    )
    decision_evidence = _admission_evidence_from_connection(
        connection,
        evidence_id=admission_decision_evidence_id(case_ref, review_ref),
        subtype=ADMISSION_DECISION_EVIDENCE_SUBTYPE,
    )
    if decision_evidence is None:
        return None
    decision = admission_decision_from_evidence(decision_evidence)
    lineage_violation = _admission_lineage_authority_violation(
        case=case,
        review=review,
        decision=decision,
        candidate_ref=candidate_ref,
    )
    if lineage_violation is not None:
        raise WorkspaceIntegrityError(
            f"Admission rejection authority is stale: {lineage_violation}"
        )
    if decision.disposition != ADMISSION_DECISION_REJECT:
        return None
    return {
        "disposition": "independently_invalidated",
        "candidate_ref": candidate_ref.to_payload(),
        "admission_decision_ref": {
            "decision_id": decision.evidence.evidence_id,
            "digest_sha256": decision.payload_digest,
        },
        "objections": [item.to_payload() for item in decision.objections],
        "cited_basis": [item.to_payload() for item in decision.cited_basis],
    }


def _admission_capture_matches_actor(
    connection: sqlite3.Connection,
    *,
    source_rows: Sequence[AuxiliaryWrite | _PreparedAuxiliary],
    mission_id: str,
    actor: Any,
) -> None:
    rows = tuple(
        item for item in source_rows if item.table is AuxiliaryTable.EVIDENCE_CAPTURE_SOURCE
    )
    if len(rows) != 1 or int(rows[0].values["source_ordinal"]) != 0 or int(
        rows[0].values["artifact_ordinal"]
    ) != 0:
        raise WorkspaceIntegrityError(
            "Admission submission requires exactly captured artifact zero"
        )
    metadata = connection.execute(
        "SELECT project_id FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    if metadata is None:
        raise WorkspaceIntegrityError("Admission capture has no project owner")
    captured = _validated_raw_capture_read_from_connection(
        connection, project_id=str(metadata["project_id"]),
        capture_id=str(rows[0].values["capture_id"]),
    )
    capture = None if captured is None else captured["record"]
    provenance = (
        None
        if capture is None
        else capture["provenance"]
    )
    if (
        capture is None
        or str(capture["mission_id"]) != mission_id
        or str(capture["capture_kind"]) != "output"
        or str(capture["assignment_id"]) != actor.thread_id
        or provenance.get("bridge") != "native_host_observation"
        or provenance.get("root_thread_id") != actor.root_thread_id
        or provenance.get("parent_thread_id") != actor.parent_thread_id
        or provenance.get("child_thread_id") != actor.thread_id
    ):
        raise StaleCommandError(
            "Admission submission capture differs from its exact granted child"
        )


def _validate_complete_claim_admission_inputs(
    store: "WorkspaceStore",
    connection: sqlite3.Connection,
    source: _SuccessorStorageCommandSource,
    prepared_auxiliary: Sequence[AuxiliaryWrite | _PreparedAuxiliary],
) -> None:
    """Enforce exact eligibility, closure, roles, order, and zero-effect state."""

    if source.command_kind not in _ADMISSION_COMMAND_KINDS:
        return
    evidence = _evidence_from_semantic_record(source.semantic_payload.get("record"), revision=1)
    try:
        if source.command_kind == _ADMISSION_CASE_COMMAND_KIND:
            record: AdmissionCaseRecord | AdmissionReviewRecord | AdmissionDecisionRecord = (
                admission_case_from_evidence(evidence)
            )
        elif source.command_kind == _ADMISSION_REVIEW_COMMAND_KIND:
            record = admission_review_from_evidence(evidence)
        else:
            record = admission_decision_from_evidence(evidence)
    except (TypeError, ValueError) as exc:
        raise WorkspaceIntegrityError(
            "complete-claim Admission Evidence violates its reserved contract"
        ) from exc
    if source.target_head_key != f"evidence:{evidence.evidence_id}":
        raise WorkspaceIntegrityError("Admission target identity is stale")

    candidate_ref = record.candidate_ref
    candidate_row = connection.execute(
        "SELECT payload_json, payload_digest FROM candidate_revision "
        "WHERE object_id = ? AND revision = ?",
        (candidate_ref.candidate_id, candidate_ref.revision),
    ).fetchone()
    if candidate_row is None or str(candidate_row["payload_digest"]) != candidate_ref.digest_sha256:
        raise StaleCommandError("Admission Candidate revision is absent or stale")
    candidate = loads_strict_json_object(str(candidate_row["payload_json"]))
    metadata = connection.execute("SELECT * FROM workspace_metadata WHERE singleton = 1").fetchone()
    if metadata is None:
        raise WorkspaceIntegrityError("Admission has no workspace metadata")
    a1 = _candidate_a1_material(
        store,
        connection,
        candidate=candidate,
        candidate_revision=candidate_ref.revision,
        candidate_digest=candidate_ref.digest_sha256,
        metadata=metadata,
        require_open=True,
    )
    if a1["triage_disposition"] != CANDIDATE_A1_TRIAGE_ADMISSION_READY:
        raise StaleCommandError("Admission requires persisted admission_ready triage")
    triage_evidence = _admission_evidence_from_connection(
        connection,
        evidence_id=str(a1["triage_evidence_id"]),
        subtype=CANDIDATE_A1_TRIAGE_EVIDENCE_SUBTYPE,
    )
    # The generic loader above intentionally accepts only an exact requested subtype.
    if triage_evidence is None:
        raise WorkspaceIntegrityError("Admission-ready triage Evidence is absent")
    triage = candidate_a1_triage_from_evidence(triage_evidence)

    if isinstance(record, AdmissionCaseRecord):
        expected_triage = AdmissionEvidenceRef(
            triage.evidence.evidence_id, triage.evidence.revision, triage.payload_digest
        )
        complete_claim = candidate.get("complete_target_claim")
        if (
            record.project_id != store.project_id
            or record.triage_ref != expected_triage
            or not isinstance(complete_claim, Mapping)
            or complete_claim.get("target") != "riemann_hypothesis"
            or record.candidate_disposition != complete_claim.get("disposition")
            or record.exact_claim != candidate.get("exact_statement")
            or record.candidate_author_thread_id
            != _candidate_author_root_thread(
                connection,
                candidate,
                candidate_revision=candidate_ref.revision,
                candidate_digest=candidate_ref.digest_sha256,
            )
            or record.triage_reviewer_thread_id != triage.reviewer.reviewer_thread_id
        ):
            raise StaleCommandError("Admission Case differs from the eligible exact A1")
        expected_closure = _candidate_admission_source_closure_from_connection(
            connection, mission_id=candidate_ref.mission_id, candidate_ref=candidate_ref
        )
        if record.source_closure != expected_closure:
            raise StaleCommandError(
                "Admission Case source closure is not the exact Candidate-authored basis"
            )
        if any(
            item.table is AuxiliaryTable.EVIDENCE_CAPTURE_SOURCE
            for item in prepared_auxiliary
        ):
            raise WorkspaceIntegrityError("Admission Case does not accept submission bytes")
        return

    case = _admission_case_from_connection(connection, record.case_ref)
    if case.candidate_ref != candidate_ref:
        raise StaleCommandError("Admission record differs from its exact Case Candidate")
    case_ref = AdmissionEvidenceRef(case.evidence.evidence_id, 1, case.payload_digest)
    if record.case_ref != case_ref:
        raise StaleCommandError("Admission record Case ref is stale")
    forbidden_threads = {
        case.candidate_author_thread_id,
        case.triage_reviewer_thread_id,
        record.reviewer.root_thread_id if isinstance(record, AdmissionReviewRecord) else record.admitter.root_thread_id,
    }
    authorized_basis = {
        *case.source_closure,
        AdmissionOwnerRevisionRef(
            kind="candidate",
            identity=case.candidate_ref.candidate_id,
            revision=case.candidate_ref.revision,
            payload_sha256=case.candidate_ref.digest_sha256,
        ),
    }
    if isinstance(record, AdmissionReviewRecord):
        if record.reviewer.thread_id in forbidden_threads:
            raise StaleCommandError("Admission reviewer has a conflicting prior role")
        if any(item not in authorized_basis for item in record.cited_basis):
            raise StaleCommandError("Admission Review cites material outside the exact Case")
        _admission_capture_matches_actor(
            connection,
            source_rows=prepared_auxiliary,
            mission_id=candidate_ref.mission_id,
            actor=record.reviewer,
        )
        return

    review = _admission_review_from_connection(connection, record.review_ref)
    lineage_violation = _admission_lineage_authority_violation(
        case=case,
        review=review,
        decision=record,
        candidate_ref=candidate_ref,
    )
    if lineage_violation is not None:
        raise StaleCommandError(
            f"Admission Decision authority is stale: {lineage_violation}"
        )
    if (
        record.disposition == ADMISSION_DECISION_AUTHORIZE
        and review.disposition != ADMISSION_REVIEW_NO_MATERIAL_OBJECTION
    ):
        raise StaleCommandError(
            "authorize_exact_delta requires an exact no_material_objection review"
        )
    if record.canonical_result_binding is not None and (
        record.canonical_result_binding["candidate_disposition"] != case.candidate_disposition
        or record.canonical_result_binding["exact_claim"] != case.exact_claim
    ):
        raise StaleCommandError("Admission canonical-result binding differs from its Case")
    _admission_capture_matches_actor(
        connection,
        source_rows=prepared_auxiliary,
        mission_id=candidate_ref.mission_id,
        actor=record.admitter,
    )


def _typed_command_source_binding(
    family: RevisionCommandFamily,
    source: object,
) -> tuple[str, str]:
    """Bind one exact successor owner projection to its storage command."""

    family = RevisionCommandFamily(family)
    if type(source) is not _SuccessorStorageCommandSource:
        raise TypeError("current storage commands require an exact successor source")
    source.__post_init__()
    if family is not source.family:
        raise TypeError("successor storage source belongs to another owner family")
    return "successor_storage_command", canonical_payload(source.to_payload()).sha256


def _validate_family_scope(
    *,
    family: RevisionCommandFamily,
    source_kind: str,
    command_kind: str,
    writes: Sequence[RevisionWrite],
    auxiliary_writes: Sequence[AuxiliaryWrite],
    evidence_head_advances: Sequence[EvidenceHeadAdvance],
) -> None:
    """Enforce the closed physical projection of one successor owner command."""

    if source_kind != "successor_storage_command":
        raise ValueError("current storage commands require successor owner authority")
    if command_kind not in _FAMILY_COMMAND_KINDS[family]:
        raise ValueError(
            f"{command_kind!r} is not a closed {family.value} command kind"
        )
    forbidden_identities = sorted(
        {
            write.object_id.kind.value
            for write in writes
            if write.object_id.kind not in _FAMILY_IDENTITY_KINDS[family]
        }
    )
    if forbidden_identities:
        raise ValueError(
            f"{family.value} cannot write identity kinds: "
            + ", ".join(forbidden_identities)
        )
    forbidden_tables = sorted(
        {
            write.table.value
            for write in auxiliary_writes
            if write.table not in _FAMILY_AUXILIARY_TABLES[family]
        }
    )
    if forbidden_tables:
        raise ValueError(
            f"{family.value} cannot write auxiliary tables: "
            + ", ".join(forbidden_tables)
        )
    candidate_a1_projection = (
        family is RevisionCommandFamily.CANDIDATE
        and command_kind == "commit_candidate_revision"
        and bool(auxiliary_writes)
    )
    if (
        evidence_head_advances
        and family is not RevisionCommandFamily.EVIDENCE
        and not candidate_a1_projection
    ):
        raise ValueError("only Evidence-owning commands may advance Evidence heads")

    if family is RevisionCommandFamily.CAPTURE:
        allowed_by_command = {
            "commit_raw_capture": {
                AuxiliaryTable.BLOB,
                AuxiliaryTable.RAW_CAPTURE,
                AuxiliaryTable.RAW_CAPTURE_ARTIFACT,
            },
            "commit_capture_scope_annotation_revision": {
                AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_REVISION,
                AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_HEAD,
            },
        }
        allowed = allowed_by_command.get(command_kind)
        if (
            allowed is None
            or writes
            or evidence_head_advances
            or not auxiliary_writes
            or {item.table for item in auxiliary_writes} - allowed
        ):
            raise ValueError("capture command exceeds its exact owner projection")
        return
    if family is RevisionCommandFamily.CONTEXT:
        if (
            command_kind != "commit_context_revision"
            or len(writes) != 1
            or writes[0].object_id.kind is not IdentityKind.CONTEXT
            or auxiliary_writes
            or evidence_head_advances
        ):
            raise ValueError("Context command exceeds its exact owner projection")
        return
    if (
        family is RevisionCommandFamily.MISSION
        and command_kind == "initialize_direct_mission_genesis"
    ):
        if (
            tuple(write.object_id.kind for write in writes)
            != (
                IdentityKind.MISSION,
                IdentityKind.BRANCH,
                IdentityKind.STRATEGY,
            )
            or any(
                write.expected_revision is not None
                or bool(write.authorization)
                or bool(write.terminal_history)
                or write.created_session_id is not None
                or write.created_evidence_id is not None
                for write in writes
            )
            or auxiliary_writes
            or evidence_head_advances
        ):
            raise ValueError(
                "successor genesis must append exactly one bare Mission, Branch, "
                "and Strategy revision"
            )
        return
    if family in {
        RevisionCommandFamily.MISSION,
        RevisionCommandFamily.SESSION,
        RevisionCommandFamily.CANDIDATE,
        RevisionCommandFamily.BRANCH,
        RevisionCommandFamily.STRATEGY,
    }:
        expected = {
            RevisionCommandFamily.MISSION: (
                (
                    command_kind
                    if command_kind in {
                        "migrate_mission_model_policy", "reauthorize_mission_revision"
                    }
                    else "fence_mission_revision"
                ),
                IdentityKind.MISSION,
            ),
            RevisionCommandFamily.SESSION: (
                "commit_formal_session_revision",
                IdentityKind.SESSION,
            ),
            RevisionCommandFamily.CANDIDATE: (
                "commit_candidate_revision",
                IdentityKind.CANDIDATE,
            ),
            RevisionCommandFamily.BRANCH: (
                "commit_branch_revision",
                IdentityKind.BRANCH,
            ),
            RevisionCommandFamily.STRATEGY: (
                "commit_strategy_revision",
                IdentityKind.STRATEGY,
            ),
        }[family]
        invalid = (
            command_kind != expected[0]
            or len(writes) != 1
            or writes[0].object_id.kind is not expected[1]
        )
        if family is RevisionCommandFamily.CANDIDATE:
            has_a1_rows = bool(auxiliary_writes or evidence_head_advances)
            invalid = invalid or (
                has_a1_rows
                and (
                    {item.table for item in auxiliary_writes}
                    != _CANDIDATE_A1_AUXILIARY_TABLES
                    or len(evidence_head_advances) != 1
                )
            )
        else:
            invalid = invalid or bool(auxiliary_writes) or bool(evidence_head_advances)
        if invalid:
            raise ValueError(
                f"{expected[1].value.title()} command exceeds its exact owner projection"
            )
        return
    if family is RevisionCommandFamily.HOST:
        tables = tuple(item.table for item in auxiliary_writes)
        expected_tables = (
            (
                AuxiliaryTable.EXECUTIVE_EPOCH_EVENT,
                AuxiliaryTable.CONTINUATION_CHECKPOINT,
            )
            if command_kind == "checkpoint_executive_epoch"
            else (AuxiliaryTable.EXECUTIVE_EPOCH_EVENT,)
        )
        if writes or evidence_head_advances or tables != expected_tables:
            raise ValueError("Host command exceeds its exact lifecycle projection")
        return
    if family is RevisionCommandFamily.EVIDENCE:
        if (
            command_kind not in _EVIDENCE_REVISION_COMMAND_KINDS
            or writes
            or {item.table for item in auxiliary_writes}
            - {
                AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                AuxiliaryTable.EVIDENCE_CAPTURE_SOURCE,
            }
            or len(evidence_head_advances) != 1
        ):
            raise ValueError(
                "Evidence command exceeds its exact owner projection"
            )
        return
    raise ValueError("successor storage command has the wrong owner family")
def _validate_typed_source_command_binding(
    *,
    family: RevisionCommandFamily,
    source: object,
    source_digest: str,
    project_id: str,
    root_identity: str,
    actor: str,
    expected_project_commit: int,
    expected_root_digest: str,
    expected_canonical_authority_digest: str,
    command_id: str,
    command_kind: str,
    request: Mapping[str, Any],
    authorization: Mapping[str, Any] | None,
) -> None:
    """Bind an exact successor source to this local command envelope."""

    del source_digest, project_id, root_identity, actor, command_id
    if type(source) is not _SuccessorStorageCommandSource:
        raise TypeError("current storage commands require an exact successor source")
    canonical_authority_is_valid = (
        expected_canonical_authority_digest
        == _RAW_CAPTURE_CANONICAL_AUTHORITY_SENTINEL
        if command_kind == "commit_raw_capture"
        else (
            expected_canonical_authority_digest
            != _RAW_CAPTURE_CANONICAL_AUTHORITY_SENTINEL
            and re.fullmatch(
                r"[0-9a-f]{64}", expected_canonical_authority_digest
            )
            is not None
        )
    )
    if (
        source.family is not family
        or source.command_kind != command_kind
        or source.request_digest != canonical_payload(request).sha256
        or expected_project_commit != _SUCCESSOR_LOCAL_PROJECT_COMMIT_SENTINEL
        or expected_root_digest != _SUCCESSOR_LOCAL_ROOT_DIGEST_SENTINEL
        or not canonical_authority_is_valid
        or (authorization is not None and bool(authorization))
    ):
        raise ValueError(
            "successor storage command does not bind its exact local envelope"
        )


def _mission_source_records(source: object) -> Mapping[str, Any]:
    collection_keys = {
        IdentityKind.MISSION: ("missions", "mission_id"),
        IdentityKind.BRANCH: ("branches", "branch_id"),
        IdentityKind.STRATEGY: ("strategies", "strategy_id"),
        IdentityKind.CONTEXT: ("contexts", "context_id"),
        IdentityKind.SESSION: ("sessions", "session_id"),
        IdentityKind.CANDIDATE: ("candidates", "candidate_id"),
    }
    records: dict[str, Any] = {}
    for kind, (collection, identity_key) in collection_keys.items():
        values = source.document.get(collection, ())
        if not isinstance(values, (list, tuple)):
            raise ValueError(f"MissionBundle {collection} must be an array")
        for record in values:
            if not isinstance(record, Mapping) or not isinstance(
                record.get(identity_key), str
            ):
                raise ValueError(
                    f"MissionBundle {collection} has no typed {identity_key}"
                )
            key = TypedWorkspaceId(kind, str(record[identity_key])).key
            if key in records:
                raise ValueError(
                    "MissionBundle persistence projection has duplicate IDs"
                )
            records[key] = record
    return MappingProxyType(records)


def _mission_aggregate_head_revisions(
    connection: sqlite3.Connection,
    *,
    mission_bundle: object,
    allow_successor_heads: bool,
) -> tuple[tuple[str, int], ...]:
    """Validate and return only the heads owned by one retained aggregate."""

    records = _mission_source_records(mission_bundle)
    aggregate_head_revisions: list[tuple[str, int]] = []
    aggregate_head_digests: dict[str, str] = {}
    current_head_keys: set[str] = set()
    for kind, (revision_table, head_table) in _REVISION_TABLES.items():
        for row in connection.execute(
            f"SELECT h.object_id, h.revision, r.payload_digest "
            f"FROM {head_table} h JOIN {revision_table} r "
            "ON r.object_id = h.object_id AND r.revision = h.revision "
            "ORDER BY h.object_id"
        ):
            object_key = TypedWorkspaceId(kind, str(row["object_id"])).key
            current_head_keys.add(object_key)
            if object_key in records and not allow_successor_heads:
                aggregate_head_revisions.append((object_key, int(row["revision"])))
                aggregate_head_digests[object_key] = str(row["payload_digest"])
    required_head_keys = set(records)
    if (not allow_successor_heads and current_head_keys != required_head_keys) or (
        allow_successor_heads and not required_head_keys.issubset(current_head_keys)
    ):
        raise WorkspaceIntegrityError(
            "Mission runtime snapshot does not match its retained head set"
        )
    if allow_successor_heads:
        for object_key, record in records.items():
            object_id = TypedWorkspaceId.parse(object_key)
            revision = record.get("revision")
            if (
                isinstance(revision, bool)
                or not isinstance(revision, int)
                or revision < 1
            ):
                raise WorkspaceIntegrityError(
                    "retained Mission aggregate record has no historical typed revision"
                )
            revision_table, _head_table = _REVISION_TABLES[object_id.kind]
            historical = connection.execute(
                f"SELECT payload_json, payload_digest FROM {revision_table} "
                "WHERE object_id = ? AND revision = ?",
                (object_id.value, revision),
            ).fetchone()
            payload = canonical_payload(record)
            if historical is None or (
                str(historical["payload_json"]) != payload.text
                or str(historical["payload_digest"]) != payload.sha256
            ):
                raise WorkspaceIntegrityError(
                    "Mission runtime aggregate differs from its retained historical "
                    "typed revisions"
                )
            aggregate_head_revisions.append((object_key, revision))
        return tuple(sorted(aggregate_head_revisions))
    if any(
        aggregate_head_digests.get(object_key) != canonical_payload(record).sha256
        for object_key, record in records.items()
    ):
        raise WorkspaceIntegrityError(
            "Mission runtime aggregate differs from its retained typed heads"
        )
    return tuple(sorted(aggregate_head_revisions))








_PURPORTED_COMPLETE_EVIDENCE_PREFIX = "evidence:purported-complete:"
_PURPORTED_COMPLETE_ALERT_PREFIX = "alert:purported-complete:"
_PURPORTED_COMPLETE_ARTIFACT_ROLE = "purported_complete_route_artifact"


@dataclass(frozen=True, slots=True)
class _CandidateA1RouteIds:
    """Deterministic identities for the direct Candidate A1 preservation chain."""

    package_digest: str
    intake_id: str
    evidence_id: str
    closure_id: str
    alert_id: str
    hold_id: str
    delivery_intent_id: str


def _candidate_a1_route_ids(package_digest: str) -> _CandidateA1RouteIds:
    if re.fullmatch(r"[0-9a-f]{64}", package_digest) is None:
        raise ValueError("Candidate A1 package digest must be lowercase SHA-256")
    alert_id = f"{_PURPORTED_COMPLETE_ALERT_PREFIX}{package_digest}"
    return _CandidateA1RouteIds(
        package_digest=package_digest,
        intake_id=f"intake:purported-complete:{package_digest}",
        evidence_id=f"evidence:purported-complete:{package_digest}",
        closure_id=f"closure:purported-complete:{package_digest}",
        alert_id=alert_id,
        hold_id=f"hold:{alert_id}",
        delivery_intent_id=f"delivery:{alert_id}",
    )


_SUCCESSOR_CANDIDATE_A1_REQUIREMENT = MappingProxyType(
    {
        "kind": "candidate_a1_requirement",
        "classification": "purported_complete_rh_proof_or_disproof",
        "required_atomic_effect": "open_preservation_first_a1_hold",
    }
)
_PURPORTED_COMPLETE_SUBJECT_KEYS = frozenset(
    {
        "kind",
        "package_digest",
        "intake_id",
        "candidate_id",
        "claimed_scope",
        "artifact_digest",
        "expected_alert_id",
        "expected_hold_id",
        "expected_delivery_intent_id",
    }
)


def _candidate_a1_triage_from_connection(
    connection: sqlite3.Connection,
    *,
    mission_id: str,
    candidate_id: str,
    candidate_revision: int,
    candidate_digest: str,
    journal_index: _ValidatedJournalIndex | None = None,
) -> tuple[CandidateA1TriageRecord, Mapping[str, Any]] | None:
    evidence_id = candidate_a1_triage_evidence_id(
        candidate_id=candidate_id,
        candidate_revision=candidate_revision,
        candidate_digest_sha256=candidate_digest,
    )
    head = _validated_evidence_head_from_connection(connection, evidence_id)
    if head is None:
        if connection.execute(
            "SELECT 1 FROM evidence_item_revision WHERE evidence_id = ? AND revision = 1",
            (evidence_id,),
        ).fetchone() is not None:
            raise WorkspaceIntegrityError("persisted Candidate A1 triage lacks its immutable head")
        return None
    if int(head["revision"]) != 1:
        raise WorkspaceIntegrityError(
            "Candidate A1 triage is not one exact immutable Evidence revision"
        )
    persisted = _successor_evidence_payload_from_connection(
        connection,
        evidence_id=evidence_id,
        revision=1,
    )
    if persisted is None:
        raise WorkspaceIntegrityError("Candidate A1 triage Evidence body is absent")
    record_payload = dict(deep_thaw(persisted["record"]))
    record_payload["revision"] = 1
    evidence = EvidenceItemRevision(
        evidence_id=str(record_payload["evidence_id"]),
        revision=1,
        subtype=str(record_payload["subtype"]),
        subject=record_payload["subject"],
        exact_scope=str(record_payload["exact_scope"]),
        rigor=str(record_payload["rigor"]),
        limitations=tuple(str(item) for item in record_payload["limitations"]),
        non_inferences=tuple(str(item) for item in record_payload["non_inferences"]),
        security_classification=str(record_payload["security_classification"]),
        retention=str(record_payload["retention"]),
        blob_roles=tuple(
            (str(item[0]), str(item[1])) for item in record_payload["blob_roles"]
        ),
        availability_state=str(record_payload["availability_state"]),
        canonical_effect=str(record_payload["canonical_effect"]),
    )
    try:
        triage = candidate_a1_triage_from_evidence(evidence)
    except (TypeError, ValueError) as exc:
        raise WorkspaceIntegrityError(
            "Candidate A1 triage Evidence failed exact reconstruction"
        ) from exc
    if (
        triage.candidate_ref.mission_id != mission_id
        or triage.candidate_ref.candidate_id != candidate_id
        or triage.candidate_ref.revision != candidate_revision
        or triage.candidate_ref.digest_sha256 != candidate_digest
        or triage.payload_digest != str(head["payload_digest"])
        or persisted["interpreted_inputs"]
        or len(persisted["sources"]) != 1
    ):
        raise WorkspaceIntegrityError(
            "Candidate A1 triage differs from its exact Candidate or source binding"
        )
    source = persisted["sources"][0]
    expected_scope = {
        "kind": "candidate_a1_triage_submission",
        "candidate_id": candidate_id,
        "candidate_revision": candidate_revision,
        "candidate_digest": candidate_digest,
        "grant_id": triage.reviewer.grant_id,
    }
    if (
        int(source["source_ordinal"]) != 0
        or int(source["artifact_ordinal"]) != 0
        or deep_thaw(source["exact_scope"]) != expected_scope
    ):
        raise WorkspaceIntegrityError(
            "Candidate A1 triage source does not bind the exact frozen review"
        )
    metadata = connection.execute(
        "SELECT project_id FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    if metadata is None:
        raise WorkspaceIntegrityError("Candidate A1 triage capture has no project owner")
    captured = _validated_raw_capture_read_from_connection(
        connection, project_id=str(metadata["project_id"]),
        capture_id=str(source["capture_id"]), journal_index=journal_index,
    )
    capture = None if captured is None else captured["record"]
    capture_provenance = (
        None
        if capture is None
        else capture["provenance"]
    )
    if (
        capture is None
        or str(capture["mission_id"]) != mission_id
        or str(capture["capture_kind"]) != "output"
        or str(capture["assignment_id"]) != triage.reviewer.reviewer_thread_id
        or capture_provenance is None
        or capture_provenance.get("bridge") != "native_host_observation"
        or capture_provenance.get("material_kind") != "output"
        or capture_provenance.get("root_thread_id") != triage.reviewer.root_thread_id
        or capture_provenance.get("parent_thread_id")
        != triage.reviewer.parent_thread_id
        or capture_provenance.get("child_thread_id")
        != triage.reviewer.reviewer_thread_id
    ):
        raise WorkspaceIntegrityError(
            "Candidate A1 triage capture differs from reviewer provenance"
        )
    return triage, deep_freeze(
        {
            "source": deep_thaw(source),
            "payload_digest": str(head["payload_digest"]),
            "created_at": str(connection.execute(
                "SELECT created_at FROM evidence_item_revision WHERE evidence_id = ? AND revision = 1",
                (evidence_id,),
            ).fetchone()[0]),
        }
    )


def _validated_purported_complete_evidence(
    connection: sqlite3.Connection,
    *,
    evidence_id: str,
    auxiliary_specs: Mapping[AuxiliaryTable, _AuxiliarySpec] = _AUXILIARY_SPECS,
    journal_index: _ValidatedJournalIndex | None = None,
) -> dict[str, Any]:
    """Reconstruct one exact verified purported-complete Evidence binding.

    This read-side check deliberately derives the package, artifact, closure,
    and later A1 identities from persisted rows.  A subtype or ID prefix alone
    is never a valid control-plane intake.
    """

    if not evidence_id.startswith(_PURPORTED_COMPLETE_EVIDENCE_PREFIX):
        raise WorkspaceIntegrityError(
            "purported-complete-route Evidence ID does not bind its safe package"
        )
    package_sha256 = evidence_id.removeprefix(_PURPORTED_COMPLETE_EVIDENCE_PREFIX)
    if not re.fullmatch(r"[0-9a-f]{64}", package_sha256):
        raise WorkspaceIntegrityError(
            "purported-complete-route Evidence ID has no package SHA-256"
        )
    route_ids = _candidate_a1_route_ids(package_sha256)
    if evidence_id != route_ids.evidence_id:
        raise WorkspaceIntegrityError(
            "purported-complete-route Evidence ID is not canonical"
        )

    row = connection.execute(
        "SELECT h.revision AS head_revision, h.payload_digest AS head_payload_digest, "
        "r.subtype, r.subject_json, r.availability_state, r.canonical_effect, "
        "r.payload_digest FROM evidence_item_head h "
        "JOIN evidence_item_revision r ON r.evidence_id = h.evidence_id "
        "AND r.revision = h.revision WHERE h.evidence_id = ?",
        (evidence_id,),
    ).fetchone()
    if row is None:
        raise WorkspaceIntegrityError(
            "purported-complete-route Evidence head is absent"
        )
    origin_project_commit_no: int | None = None
    if journal_index is None:
        # This intake is an immutable revision-one Evidence/closure projection
        # written by one command. Exact head validation proves the commit used
        # below; the closure-origin check still proves membership in that command.
        verified_head = _validated_evidence_head_from_connection(connection, evidence_id)
        if verified_head is None:
            raise WorkspaceIntegrityError("purported-complete-route Evidence head is absent")
        origin_project_commit_no = int(verified_head["project_commit_no"])
    if (
        int(row["head_revision"]) != 1
        or str(row["subtype"]) != "purported_complete_route"
        or str(row["availability_state"]) != "verified_available"
        or str(row["canonical_effect"]) != "none"
        or str(row["head_payload_digest"]) != str(row["payload_digest"])
    ):
        raise WorkspaceIntegrityError(
            "purported-complete-route Evidence is not one verified proof-neutral revision"
        )
    try:
        subject = loads_strict_json_object(str(row["subject_json"]))
    except ValueError as exc:
        raise WorkspaceIntegrityError(
            "purported-complete-route Evidence subject is not strict JSON"
        ) from exc
    candidate_id = subject.get("candidate_id")
    claimed_scope = subject.get("claimed_scope")
    artifact_digest = subject.get("artifact_digest")
    if (
        set(subject) != _PURPORTED_COMPLETE_SUBJECT_KEYS
        or (
            candidate_id is not None
            and (not isinstance(candidate_id, str) or not candidate_id)
        )
        or not isinstance(claimed_scope, list)
        or not claimed_scope
        or any(not isinstance(item, str) or not item for item in claimed_scope)
        or len(set(claimed_scope)) != len(claimed_scope)
        or not isinstance(artifact_digest, str)
        or re.fullmatch(r"[0-9a-f]{64}", artifact_digest) is None
    ):
        raise WorkspaceIntegrityError(
            "purported-complete-route Evidence subject is not the closed route contract"
        )
    expected_subject = {
        "kind": "purported_complete_route",
        "package_digest": package_sha256,
        "intake_id": route_ids.intake_id,
        "candidate_id": candidate_id,
        "claimed_scope": claimed_scope,
        "artifact_digest": artifact_digest,
        "expected_alert_id": route_ids.alert_id,
        "expected_hold_id": route_ids.hold_id,
        "expected_delivery_intent_id": route_ids.delivery_intent_id,
    }
    if subject != expected_subject:
        raise WorkspaceIntegrityError(
            "purported-complete-route Evidence subject does not bind canonical route IDs"
        )

    blob_rows = list(
        connection.execute(
            "SELECT ordinal, role, blob_sha256 FROM evidence_blob "
            "WHERE evidence_id = ? AND evidence_revision = 1 "
            "ORDER BY ordinal LIMIT 2",
            (evidence_id,),
        )
    )
    if len(blob_rows) != 1 or (
        int(blob_rows[0]["ordinal"]),
        str(blob_rows[0]["role"]),
        str(blob_rows[0]["blob_sha256"]),
    ) != (0, _PURPORTED_COMPLETE_ARTIFACT_ROLE, artifact_digest):
        raise WorkspaceIntegrityError(
            "purported-complete-route Evidence does not bind one exact artifact role"
        )
    blob_row = connection.execute(
        "SELECT integrity_state, availability_state, quarantine_state FROM blob "
        "WHERE sha256 = ?",
        (artifact_digest,),
    ).fetchone()
    if blob_row is None or (
        str(blob_row["integrity_state"]),
        str(blob_row["availability_state"]),
        str(blob_row["quarantine_state"]),
    ) != ("verified", "verified_available", "clear"):
        raise WorkspaceIntegrityError(
            "purported-complete-route artifact is not verified ordinary Evidence"
        )

    closure_row = connection.execute(
        "SELECT * FROM closure_manifest WHERE closure_id = ?",
        (route_ids.closure_id,),
    ).fetchone()
    if closure_row is None:
        raise WorkspaceIntegrityError(
            "purported-complete-route Evidence has no canonical closure"
        )
    try:
        manifest = closure_manifest_from_payload(
            loads_strict_json_object(str(closure_row["contract_json"]))
        )
        persisted_members = loads_strict_json(str(closure_row["members_json"]))
    except ValueError as exc:
        raise WorkspaceIntegrityError(
            "purported-complete-route closure is not one strict manifest"
        ) from exc
    if (
        manifest.closure_id != route_ids.closure_id
        or manifest.root.target_kind != "evidence"
        or manifest.root.target_id != evidence_id
        or manifest.root.target_revision != 1
        or str(closure_row["root_kind"]) != manifest.root.target_kind
        or str(closure_row["root_digest"]) != manifest.manifest_sha256
        or canonical_json_bytes(persisted_members)
        != canonical_json_bytes([member.to_payload() for member in manifest.members])
    ):
        raise WorkspaceIntegrityError(
            "purported-complete-route closure does not bind the canonical Evidence root"
        )
    evidence_member = next(
        (
            member
            for member in manifest.members
            if member.kind == "evidence"
            and member.member_id == evidence_id
            and member.revision == 1
        ),
        None,
    )
    if evidence_member is None or (
        evidence_member.payload_sha256 != str(row["payload_digest"])
        or {
            reference.target_id
            for reference in evidence_member.references
            if reference.relation == "blob" and reference.target_kind == "blob"
        }
        != {artifact_digest}
    ):
        raise WorkspaceIntegrityError(
            "purported-complete-route closure differs from Evidence or artifact"
        )
    origin = _validated_persisted_closure_authority_at_write(
        connection,
        closure_id=route_ids.closure_id,
        auxiliary_specs=auxiliary_specs,
        journal_index=journal_index,
        project_commit_no=origin_project_commit_no,
    )
    if origin.closure_digest != manifest.manifest_sha256:
        raise WorkspaceIntegrityError(
            "purported-complete-route closure has no exact authority-at-write"
        )
    return {
        "package_sha256": package_sha256,
        "route_ids": route_ids,
        "evidence_payload_sha256": str(row["payload_digest"]),
        "artifact_sha256": artifact_digest,
        "origin_project_commit_no": origin.project_commit_no,
        "candidate_id": candidate_id,
        "claimed_scope": tuple(claimed_scope),
        "closure_manifest_sha256": manifest.manifest_sha256,
    }


def _candidate_a1_material(
    store: "WorkspaceStore",
    connection: sqlite3.Connection,
    *,
    candidate: Mapping[str, Any],
    candidate_revision: int,
    candidate_digest: str,
    metadata: sqlite3.Row,
    require_open: bool,
    cas: EvidenceCAS | None = None,
    auxiliary_specs: Mapping[AuxiliaryTable, _AuxiliarySpec] = _AUXILIARY_SPECS,
    physical_closure_ids: frozenset[str] | None = None,
    journal_index: _ValidatedJournalIndex | None = None,
) -> dict[str, Any]:
    """Reconstruct one exact Candidate artifact -> incumbent A1 chain."""

    if (
        isinstance(candidate_revision, bool)
        or not isinstance(candidate_revision, int)
        or candidate_revision < 1
    ):
        raise ValueError("Candidate A1 revision must be positive")

    if journal_index is None:
        matches = tuple(
            _validated_purported_complete_evidence(
                connection, evidence_id=str(row["evidence_id"]),
                auxiliary_specs=auxiliary_specs,
            )
            for row in connection.execute(
                "SELECT h.evidence_id FROM evidence_item_revision r "
                "JOIN evidence_item_head h ON r.evidence_id = h.evidence_id "
                "AND r.revision = h.revision "
                "WHERE r.subtype = 'purported_complete_route' "
                "AND json_extract(r.subject_json, '$.candidate_id') = ? "
                "AND json_extract(r.subject_json, '$.artifact_digest') = ? "
                "ORDER BY h.evidence_id LIMIT 2",
                (candidate["candidate_id"], candidate_digest),
            )
        )
    elif journal_index.candidate_a1_routes is None:
        route_matches: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in connection.execute(
            "SELECT h.evidence_id FROM evidence_item_head h "
            "JOIN evidence_item_revision r ON r.evidence_id = h.evidence_id "
            "AND r.revision = h.revision "
            "WHERE r.subtype = 'purported_complete_route' ORDER BY h.evidence_id"
        ):
            validated = _validated_purported_complete_evidence(
                connection, evidence_id=str(row["evidence_id"]),
                auxiliary_specs=auxiliary_specs, journal_index=journal_index,
            )
            route_matches.setdefault((validated["candidate_id"], validated["artifact_sha256"]), []).append(validated)
        routes = {key: tuple(value) for key, value in route_matches.items()}
        journal_index.candidate_a1_routes = MappingProxyType(routes)
        matches = routes.get((candidate["candidate_id"], candidate_digest), ())
    else:
        routes = journal_index.candidate_a1_routes
        matches = routes.get((candidate["candidate_id"], candidate_digest), ())
    if len(matches) != 1:
        raise StaleCommandError(
            "full-RH Candidate requires one exact purported-complete A1 intake "
            "whose artifact is the canonical Candidate document"
        )
    validated = matches[0]
    route_ids = validated["route_ids"]
    alert = connection.execute(
        "SELECT severity, summary_json FROM alert_event WHERE alert_id = ?",
        (route_ids.alert_id,),
    ).fetchone()
    hold = connection.execute(
        "SELECT exact_scope_json, lifecycle FROM hold WHERE hold_id = ? "
        "AND alert_id = ?",
        (route_ids.hold_id, route_ids.alert_id),
    ).fetchone()
    if alert is None or hold is None:
        raise StaleCommandError(
            "full-RH Candidate intake has no exact persisted A1 alert and hold"
        )
    summary = loads_strict_json_object(str(alert["summary_json"]))
    scope_value = loads_strict_json(str(hold["exact_scope_json"]))
    if not isinstance(scope_value, list) or any(
        not isinstance(item, str) or not item for item in scope_value
    ):
        raise WorkspaceIntegrityError("Candidate A1 hold scope is malformed")
    scope = tuple(scope_value)
    expected_scope = tuple(
        sorted(
            {
                route_ids.intake_id,
                route_ids.evidence_id,
                candidate["candidate_id"],
                *validated["claimed_scope"],
            }
        )
    )
    if (
        str(alert["severity"]) != "A1"
        or summary
        != {
            "summary_code": "candidate_review_required",
            "trigger_digest": validated["package_sha256"],
            "closure_digest": validated["closure_manifest_sha256"],
        }
        or str(hold["lifecycle"]) != "open"
        or scope != expected_scope
    ):
        raise WorkspaceIntegrityError(
            "Candidate A1 alert, hold, scope, or closure binding is inconsistent"
        )
    physical_digest: str
    if physical_closure_ids is None or route_ids.closure_id in physical_closure_ids:
        physical = store._load_verified_closure_bundle_from_connection(
            connection,
            cas=EvidenceCAS(store.paths) if cas is None else cas,
            closure_id=route_ids.closure_id,
            metadata=metadata,
            auxiliary_specs=auxiliary_specs,
            journal_index=journal_index,
            origin_project_commit_no=validated["origin_project_commit_no"],
        )
        physical_digest = physical.manifest.manifest_sha256
    else:
        physical_digest = _validated_persisted_closure_authority_at_write(
            connection,
            closure_id=route_ids.closure_id,
            auxiliary_specs=auxiliary_specs,
            journal_index=journal_index,
            project_commit_no=validated["origin_project_commit_no"],
        ).closure_digest
    if physical_digest != validated["closure_manifest_sha256"]:
        raise WorkspaceIntegrityError(
            "Candidate A1 closure failed physical CAS reverification"
        )

    if journal_index is None:
        resolutions = tuple(
            connection.execute(
                "SELECT resolution_id, authorization_json, resolution_json "
                "FROM hold_resolution WHERE hold_id = ? "
                "ORDER BY resolution_id LIMIT 2",
                (route_ids.hold_id,),
            )
        )
    else:
        resolutions = journal_index.hold_resolutions.get(route_ids.hold_id, ())
    if len(resolutions) > 1:
        raise WorkspaceIntegrityError("Candidate A1 hold has multiple resolutions")
    candidate_author = candidate.get("author")
    candidate_mission_id = candidate.get("mission_id")
    if candidate_mission_id is None and isinstance(candidate_author, Mapping):
        candidate_mission_id = candidate_author.get("mission_id")
    if not isinstance(candidate_mission_id, str) or not candidate_mission_id:
        raise WorkspaceIntegrityError("Candidate A1 has no exact Mission identity")
    triage_material = _candidate_a1_triage_from_connection(
        connection,
        mission_id=candidate_mission_id,
        candidate_id=str(candidate["candidate_id"]),
        candidate_revision=candidate_revision,
        candidate_digest=candidate_digest,
        journal_index=journal_index,
    )
    if resolutions and triage_material is not None:
        raise WorkspaceIntegrityError(
            "Candidate A1 cannot carry both a retired resolution and current triage"
        )
    triage = None if triage_material is None else triage_material[0]
    triage_readback = None if triage_material is None else triage_material[1]
    triage_invalidated = (
        triage is not None and triage.disposition == CANDIDATE_A1_TRIAGE_INVALIDATED
    )
    exact_candidate_ref = CandidateA1Ref(
        mission_id=candidate_mission_id,
        candidate_id=str(candidate["candidate_id"]),
        revision=candidate_revision,
        digest_sha256=candidate_digest,
    )
    candidate_rejection = _candidate_a1_admission_rejection_from_connection(
        connection,
        project_id=store.project_id,
        candidate_ref=exact_candidate_ref,
    )
    admitted_terminal = _current_admitted_result_from_connection(
        connection,
        project_id=store.project_id,
        mission_id=candidate_mission_id,
        journal_index=journal_index,
    )
    candidate_admission = None
    if admitted_terminal is not None:
        admitted_candidate_ref = admitted_terminal["admitted_result"]["candidate_ref"]
        if admitted_candidate_ref == {
            "mission_id": candidate_mission_id,
            "candidate_id": candidate["candidate_id"],
            "revision": candidate_revision,
            "digest_sha256": candidate_digest,
        }:
            candidate_admission = admitted_terminal
    if candidate_admission is not None and (
        triage is None
        or triage.disposition != CANDIDATE_A1_TRIAGE_ADMISSION_READY
    ):
        raise WorkspaceIntegrityError(
            "canonical admitted result lacks admission_ready triage for its exact A1"
        )
    if candidate_rejection is not None and (
        triage is None
        or triage.disposition != CANDIDATE_A1_TRIAGE_ADMISSION_READY
        or candidate_admission is not None
    ):
        raise WorkspaceIntegrityError(
            "Admission rejection lacks admission_ready triage or conflicts with an admitted result"
        )
    if require_open and (
        resolutions or triage_invalidated or candidate_admission or candidate_rejection
    ):
        raise StaleCommandError(
            "Candidate registration requires its exact A1 hold to remain open"
        )
    resolution_id: str | None = None
    resolution_authorization: Mapping[str, Any] | None = None
    resolution: Mapping[str, Any] | None = None
    resolution_digest: str | None = None
    if resolutions:
        resolution_id = str(resolutions[0]["resolution_id"])
        resolution_authorization = loads_strict_json_object(
            str(resolutions[0]["authorization_json"])
        )
        resolution = loads_strict_json_object(str(resolutions[0]["resolution_json"]))
        resolution_digest = _digest(
            canonical_json_bytes(
                {
                    "resolution_id": resolution_id,
                    "authorization": resolution_authorization,
                    "resolution": resolution,
                }
            )
        )
        decision_id = resolution.get("decision_id")
        decision_digest = resolution.get("decision_digest")
        decision_row = connection.execute(
            "SELECT candidate_id, candidate_revision, candidate_digest, "
            "disposition, document_json, document_digest, "
            "open_a1_binding_digest FROM admission_decision WHERE decision_id = ?",
            (decision_id,),
        ).fetchone()
        decision_document = (
            None
            if decision_row is None
            else loads_strict_json_object(str(decision_row["document_json"]))
        )
        open_binding = (
            None
            if decision_document is None
            else decision_document.get("full_rh_a1_binding")
        )
        expected_reason = {
            "authorize_exact_delta": "authorized_exact_delta",
            "reject": "rejected_candidate",
            "blocked": "blocked_candidate",
        }.get(None if decision_row is None else str(decision_row["disposition"]))
        open_binding_digest = (
            None
            if not isinstance(open_binding, Mapping)
            else canonical_payload(open_binding).sha256
        )
        expected_request = {
            "decision_id": decision_id,
            "decision_digest": decision_digest,
            "open_a1_binding_digest": open_binding_digest,
            "hold_id": route_ids.hold_id,
        }
        if (
            decision_row is None
            or decision_document is None
            or not isinstance(decision_id, str)
            or not isinstance(decision_digest, str)
            or canonical_payload(decision_document).sha256
            != str(decision_row["document_digest"])
            or str(decision_row["document_digest"]) != decision_digest
            or str(decision_row["candidate_id"]) != candidate["candidate_id"]
            or int(decision_row["candidate_revision"]) != candidate_revision
            or str(decision_row["candidate_digest"]) != candidate_digest
            or decision_document.get("candidate_ref")
            != {
                "candidate_id": candidate["candidate_id"],
                "revision": candidate_revision,
                "digest_sha256": candidate_digest,
            }
            or open_binding_digest is None
            or str(decision_row["open_a1_binding_digest"]) != open_binding_digest
            or resolution_id != f"resolution:admission:{decision_digest}"
            or resolution
            != {
                "reason_code": expected_reason,
                "decision_id": decision_id,
                "decision_digest": decision_digest,
                "open_a1_binding_digest": open_binding_digest,
                "remaining_hold_ids": [],
            }
            or resolution_authorization
            != {
                "command_request_digest": canonical_payload(expected_request).sha256,
                "principal_id": decision_document.get("admitter", {}).get(
                    "principal_id"
                ),
                "review_context_id": decision_document.get("admitter", {}).get(
                    "context_id"
                ),
                "resolution_authorization_digest": decision_digest,
            }
        ):
            raise WorkspaceIntegrityError(
                "Candidate A1 resolution does not bind its exact persisted Decision"
            )

    scope_set = set(scope)
    for row in connection.execute(
        "SELECT h.hold_id, h.exact_scope_json FROM hold h "
        "JOIN alert_event e ON e.alert_id = h.alert_id "
        "WHERE e.severity = 'A2' AND h.lifecycle = 'open' "
        "AND NOT EXISTS(SELECT 1 FROM hold_resolution r WHERE r.hold_id = h.hold_id)"
    ):
        a2_scope = _load_canonical_hold_scope(
            str(row["exact_scope_json"]),
            label="A2 hold scope",
        )
        if scope_set.intersection(a2_scope):
            raise StaleCommandError(
                "Candidate A1 binding intersects an unresolved A2 integrity hold"
            )

    return {
        "package_digest": validated["package_sha256"],
        "intake_id": route_ids.intake_id,
        "evidence_id": route_ids.evidence_id,
        "evidence_revision": 1,
        "evidence_payload_digest": validated["evidence_payload_sha256"],
        "artifact_digest": validated["artifact_sha256"],
        "closure_id": route_ids.closure_id,
        "closure_digest": validated["closure_manifest_sha256"],
        "alert_id": route_ids.alert_id,
        "hold_id": route_ids.hold_id,
        "scope": scope,
        "hold_lifecycle": (
            "resolved"
            if resolutions or triage_invalidated or candidate_admission or candidate_rejection
            else "open"
        ),
        "triage_disposition": (None if triage is None else triage.disposition),
        "triage_evidence_id": (None if triage is None else triage.evidence.evidence_id),
        "triage_evidence_revision": (
            None if triage is None else triage.evidence.revision
        ),
        "triage_evidence_payload_digest": (
            None if triage is None else triage.payload_digest
        ),
        "triage_record": (None if triage is None else triage.evidence.to_payload()),
        "triage_source": (
            None if triage_readback is None else triage_readback["source"]
        ),
        "admission_decision_id": (
            None
            if candidate_admission is None and candidate_rejection is None
            else (
                candidate_admission["admission_decision_ref"]["id"]
                if candidate_admission is not None
                else candidate_rejection["admission_decision_ref"]["decision_id"]
            )
        ),
        "admission_decision_digest": (
            None
            if candidate_admission is None and candidate_rejection is None
            else (
                candidate_admission["admission_decision_ref"]["digest_sha256"]
                if candidate_admission is not None
                else candidate_rejection["admission_decision_ref"]["digest_sha256"]
            )
        ),
        "admitted_result": (
            None if candidate_admission is None else candidate_admission["admitted_result"]
        ),
        "admission_rejection": candidate_rejection,
        "admission_project_commit": (
            None
            if candidate_admission is None
            else candidate_admission["project_commit"]
        ),
        "admission_transition_digest": (
            None
            if candidate_admission is None
            else candidate_admission["transition_digest"]
        ),
        "resolution_id": resolution_id,
        "resolution_authorization": resolution_authorization,
        "resolution": resolution,
        "resolution_digest": resolution_digest,
    }


def _load_canonical_hold_scope(raw_json: str, *, label: str) -> tuple[str, ...]:
    """Load one exact nonempty, unique, canonically ordered hold scope."""

    try:
        value = loads_strict_json(raw_json)
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise WorkspaceIntegrityError(f"{label} is not strict JSON") from exc
    if (
        not isinstance(value, list)
        or not value
        or any(
            not isinstance(item, str) or not item.strip() or item != item.strip()
            for item in value
        )
    ):
        raise WorkspaceIntegrityError(
            f"{label} must be a nonempty sequence of nonblank IDs"
        )
    scope = tuple(value)
    if len(scope) != len(set(scope)) or scope != tuple(sorted(scope)):
        raise WorkspaceIntegrityError(
            f"{label} must be unique and in canonical sorted order"
        )
    return scope








def _historical_candidate_requires_a1(candidate: Mapping[str, Any]) -> bool:
    """Conservatively preserve an old Candidate-v1 complete-RH A1 route."""

    if candidate.get("full_rh_case") is True:
        return True
    statement = candidate.get("exact_statement")
    claimed_scope = candidate.get("claimed_scope")
    if not isinstance(statement, str) or not isinstance(claimed_scope, str):
        return False
    statement_text = " ".join(statement.casefold().split())
    scope_text = " ".join(claimed_scope.casefold().split())
    combined = f"{statement_text} {scope_text}"
    names_rh = "riemann hypothesis" in combined or re.search(
        r"\brh\b", combined
    ) is not None
    bare_statement = re.sub(r"[^a-z0-9 ]", "", statement_text).strip()
    if bare_statement in {"riemann hypothesis", "the riemann hypothesis", "rh"}:
        return True
    direct_assertion = re.search(
        r"(?:\b(?:prove[sd]?|disprove[sd]?|refute[sd]?|resolve[sd]?|"
        r"establish(?:es|ed)?)\b.{0,80}\b(?:rh|riemann hypothesis)\b)"
        r"|(?:\b(?:rh|riemann hypothesis)\b.{0,80}\b(?:holds|is (?:true|false|"
        r"valid)|has been (?:proved|disproved|refuted|resolved|established))\b)",
        combined,
    )
    complete_scope = re.search(
        r"\b(?:complete|full|global|unconditional)\b.{0,80}"
        r"\b(?:proof|disproof|resolution|theorem|rh|riemann hypothesis)\b"
        r"|\b(?:proof|disproof|resolution|theorem|rh|riemann hypothesis)\b"
        r".{0,80}\b(?:complete|full|global|unconditional)\b",
        scope_text,
    )
    if names_rh and (direct_assertion is not None or complete_scope is not None):
        return True
    quantifies_all_nontrivial_zeros = re.search(
        r"\b(?:all|every)\b.{0,80}\bnontrivial zero(?:s)?\b",
        combined,
    )
    asserts_critical_line = "critical line" in combined or re.search(
        r"\breal part (?:is |equals |equal to )?(?:one half|1\s*/\s*2)\b",
        combined,
    )
    return (
        quantifies_all_nontrivial_zeros is not None
        and asserts_critical_line is not None
    )


def _validate_durable_candidate_document(
    store: "WorkspaceStore",
    connection: sqlite3.Connection,
    *,
    candidate: Mapping[str, Any],
    require_open_a1: bool,
    cas: EvidenceCAS | None = None,
    auxiliary_specs: Mapping[AuxiliaryTable, _AuxiliarySpec] = _AUXILIARY_SPECS,
    physical_closure_ids: frozenset[str] | None = None,
    journal_index: _ValidatedJournalIndex | None = None,
) -> dict[str, Any] | None:
    """Validate direct Candidate meaning and retain neutral Candidate-v1 A1 history."""

    metadata = connection.execute(
        "SELECT * FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    if metadata is None:
        raise WorkspaceIntegrityError("workspace metadata is absent")
    candidate_id = candidate.get("candidate_id")
    if not isinstance(candidate_id, str) or not candidate_id:
        raise WorkspaceIntegrityError("durable Candidate identity is invalid")
    candidate_digest = canonical_payload(candidate).sha256
    if journal_index is None:
        persisted = tuple(
            connection.execute(
                "SELECT revision, payload_json, payload_digest "
                "FROM candidate_revision WHERE object_id = ? "
                "AND payload_digest = ? ORDER BY revision",
                (candidate_id, candidate_digest),
            )
        )
    else:
        persisted = journal_index.candidate_revisions.get((candidate_id, candidate_digest), ())
    if len(persisted) != 1 or (
        str(persisted[0]["payload_json"]) != canonical_payload(candidate).text
        or str(persisted[0]["payload_digest"]) != candidate_digest
    ):
        raise WorkspaceIntegrityError(
            "durable Candidate does not bind one exact Store revision"
        )

    successor_candidate = (
        is_direct_mission_generation(
            int(metadata["schema_version"]),
            int(metadata["root_digest_version"]),
            str(metadata["operating_mode"]),
        )
        and candidate.get("schema_version") in {2, 3}
    )
    if successor_candidate:
        from .candidate_revision import (
            candidate_a1_requirement,
            validate_candidate_revision,
        )

        validation = validate_candidate_revision(candidate)
        if not validation.ok or validation.value is None:
            assert validation.failure is not None
            raise WorkspaceIntegrityError(
                "durable Candidate contract is invalid: "
                f"{validation.failure.location}: {validation.failure.message}"
            )
        if (
            candidate.get("authority_class") != "candidate_only"
            or candidate.get("canonical_effect") != "none"
        ):
            raise WorkspaceIntegrityError(
                "durable Candidate is not native and proof-neutral"
            )
        requires_a1 = candidate_a1_requirement(candidate) is not None
    else:
        revision = candidate.get("revision")
        if (
            isinstance(revision, bool)
            or not isinstance(revision, int)
            or revision < 1
        ):
            raise WorkspaceIntegrityError(
                "historical Candidate revision identity is invalid"
            )
        requires_a1 = _historical_candidate_requires_a1(candidate)

    if not requires_a1:
        return None
    return _candidate_a1_material(
        store,
        connection,
        candidate=candidate,
        candidate_revision=int(persisted[0]["revision"]),
        candidate_digest=candidate_digest,
        metadata=metadata,
        require_open=require_open_a1,
        cas=cas,
        auxiliary_specs=auxiliary_specs,
        journal_index=journal_index,
        physical_closure_ids=physical_closure_ids,
    )


def _mission_reservation_state_projection(
    document: Mapping[str, Any],
) -> Mapping[str, Mapping[str, Any]]:
    """Project the durable semantic Reservation state, excluding write metadata."""

    sessions = {str(item["session_id"]): item for item in document.get("sessions", ())}
    projected: dict[str, Mapping[str, Any]] = {}
    for reservation in document.get("reservations", ()):
        reservation_id = str(reservation["reservation_id"])
        session_id = str(reservation["session_id"])
        session = sessions.get(session_id)
        if session is None:
            raise ValueError("Mission Reservation targets an absent Session")
        projected[reservation_id] = {
            "reservation_id": reservation_id,
            "mission_id": session["mission_id"],
            "mission_revision": session["mission_revision"],
            "session_id": session_id,
            "ceiling_json": {
                "resource_kind": reservation["resource_kind"],
                "amount": reservation["amount"],
            },
            "lifecycle": reservation["status"],
        }
    return MappingProxyType(projected)


def _stored_reservation_state_projection(
    connection: sqlite3.Connection,
) -> Mapping[str, Mapping[str, Any]]:
    projected: dict[str, Mapping[str, Any]] = {}
    for row in connection.execute(
        "SELECT reservation_id, mission_id, mission_revision, session_id, "
        "ceiling_json, lifecycle FROM reservation ORDER BY reservation_id"
    ):
        reservation_id = str(row["reservation_id"])
        projected[reservation_id] = {
            "reservation_id": reservation_id,
            "mission_id": str(row["mission_id"]),
            "mission_revision": int(row["mission_revision"]),
            "session_id": (
                str(row["session_id"]) if row["session_id"] is not None else None
            ),
            "ceiling_json": loads_strict_json_object(str(row["ceiling_json"])),
            "lifecycle": str(row["lifecycle"]),
        }
    return MappingProxyType(projected)


def _mission_reservation_projection_with_current_store_settlements(
    connection: sqlite3.Connection,
    document: Mapping[str, Any],
) -> Mapping[str, Mapping[str, Any]]:
    """Overlay only Store-owned contract-7 final accounting onto Mission state."""

    projected = _mission_reservation_state_projection(document)
    settled_sessions = {
        str(row["session_id"])
        for row in connection.execute(
            "SELECT session_id FROM session_settlement "
            "WHERE settlement_contract_version = 7"
        )
    }
    if not settled_sessions:
        return projected
    return MappingProxyType(
        {
            reservation_id: {
                **deep_thaw(values),
                "lifecycle": (
                    "settled"
                    if values["session_id"] in settled_sessions
                    else values["lifecycle"]
                ),
            }
            for reservation_id, values in projected.items()
        }
    )














def _require_exact_auxiliary_rows(
    *,
    actual: Sequence[AuxiliaryWrite],
    expected: Mapping[tuple[AuxiliaryTable, str], Mapping[str, Any]],
) -> None:
    """Require one exact caller row for each typed-source projection."""

    actual_by_key: dict[tuple[AuxiliaryTable, str], Mapping[str, Any]] = {}
    for item in actual:
        spec = _AUXILIARY_SPECS[item.table]
        if len(spec.primary_key) != 1:
            raise ValueError("exact typed projection requires a scalar primary key")
        key = (item.table, str(item.values[spec.primary_key[0]]))
        if key in actual_by_key:
            raise ValueError("typed projection contains a duplicate auxiliary row")
        actual_by_key[key] = item.values
    if set(actual_by_key) != set(expected):
        raise ValueError("auxiliary rows are not the complete typed-source projection")
    for key, expected_values in expected.items():
        if (
            canonical_payload(actual_by_key[key]).sha256
            != canonical_payload(expected_values).sha256
        ):
            raise ValueError(
                f"{key[0].value} row is not the exact typed-source projection"
            )








def _evidence_revision_payload_from_values(
    values: Mapping[str, Any],
    roles: Sequence[tuple[int, str, str]],
) -> Mapping[str, Any]:
    """Reconstruct the one canonical Evidence payload from durable column values."""

    evidence_id = str(values["evidence_id"])
    revision = int(values["revision"])
    ordered_roles = sorted(roles)
    exact_scope = values["exact_scope_json"]
    security = values["security_json"]
    retention = values["retention_json"]
    if (
        not isinstance(exact_scope, Mapping)
        or not exact_scope
        or not isinstance(security, Mapping)
        or set(security) != {"classification"}
        or not isinstance(retention, Mapping)
        or set(retention) != {"policy"}
    ):
        raise ValueError(
            "Evidence revision JSON fields do not match the typed contract"
        )
    return {
        "evidence_id": evidence_id,
        "revision": revision,
        "subtype": values["subtype"],
        "subject": values["subject_json"],
        "exact_scope": (
            exact_scope["scope"] if set(exact_scope) == {"scope"} else exact_scope
        ),
        "rigor": values["rigor"],
        "limitations": list(values["limitations_json"]),
        "non_inferences": list(values["non_inferences_json"]),
        "security_classification": security["classification"],
        "retention": retention["policy"],
        "blob_roles": [[role, digest] for _, role, digest in ordered_roles],
        "availability_state": values["availability_state"],
        "canonical_effect": "none",
    }


def _evidence_revision_payload_from_writes(
    evidence_write: AuxiliaryWrite,
    all_writes: Sequence[AuxiliaryWrite],
) -> Mapping[str, Any]:
    values = evidence_write.values
    evidence_id = str(values["evidence_id"])
    revision = int(values["revision"])
    roles = [
        (
            int(item.values["ordinal"]),
            str(item.values["role"]),
            str(item.values["blob_sha256"]),
        )
        for item in all_writes
        if item.table is AuxiliaryTable.EVIDENCE_BLOB
        and str(item.values["evidence_id"]) == evidence_id
        and int(item.values["evidence_revision"]) == revision
    ]
    return _evidence_revision_payload_from_values(values, roles)


def _validate_evidence_source_writes(
    source: object,
    auxiliary_writes: Sequence[AuxiliaryWrite],
    evidence_head_advances: Sequence[EvidenceHeadAdvance],
) -> None:
    if type(source) is EvidenceItemRevision:
        if any(
            item.table
            not in {AuxiliaryTable.EVIDENCE_ITEM_REVISION, AuxiliaryTable.EVIDENCE_BLOB}
            for item in auxiliary_writes
        ):
            raise ValueError(
                "an EvidenceItemRevision source cannot authorize unrelated metadata"
            )
        evidence_rows = [
            item
            for item in auxiliary_writes
            if item.table is AuxiliaryTable.EVIDENCE_ITEM_REVISION
        ]
        if len(evidence_rows) != 1:
            raise ValueError(
                "Evidence revision command requires exactly one Evidence row"
            )
        reconstructed = _evidence_revision_payload_from_writes(
            evidence_rows[0], auxiliary_writes
        )
        source_digest = _digest(canonical_json_bytes(source.to_payload()))
        if (
            canonical_payload(reconstructed).sha256 != source_digest
            or evidence_rows[0].values["payload_digest"] != source_digest
        ):
            raise ValueError("Evidence row is not the exact typed EvidenceItemRevision")
        for advance in evidence_head_advances:
            if (
                advance.evidence_id != source.evidence_id
                or advance.target_revision != source.revision
                or advance.target_payload_digest
                != _digest(canonical_json_bytes(source.to_payload()))
            ):
                raise ValueError(
                    "Evidence head does not bind the typed Evidence source"
                )
        return

    if isinstance(source, tuple):
        evidence, disposition = source
        disposition.verify_issued()
        directive = disposition.directive
        tombstone = disposition.tombstone
        if evidence_head_advances:
            raise ValueError("security-disposed Evidence cannot advance an active head")
        expected_tables = {
            AuxiliaryTable.EVIDENCE_ITEM_REVISION,
            AuxiliaryTable.DELETION_DIRECTIVE,
            AuxiliaryTable.EVIDENCE_TOMBSTONE,
        }
        if evidence.blob_roles:
            expected_tables.add(AuxiliaryTable.EVIDENCE_BLOB)
        if (
            len(auxiliary_writes) != 3 + len(evidence.blob_roles)
            or {item.table for item in auxiliary_writes} != expected_tables
        ):
            raise ValueError(
                "Evidence security disposition requires its complete durable projection"
            )
        singleton_rows = {
            item.table: item
            for item in auxiliary_writes
            if item.table is not AuxiliaryTable.EVIDENCE_BLOB
        }
        blob_rows = sorted(
            (
                str(item.values["evidence_id"]),
                int(item.values["evidence_revision"]),
                int(item.values["ordinal"]),
                str(item.values["role"]),
                str(item.values["blob_sha256"]),
            )
            for item in auxiliary_writes
            if item.table is AuxiliaryTable.EVIDENCE_BLOB
        )
        expected_blob_rows = [
            (evidence.evidence_id, evidence.revision, ordinal, role, digest)
            for ordinal, (role, digest) in enumerate(evidence.blob_roles)
        ]
        if blob_rows != expected_blob_rows:
            raise ValueError("security-disposed Evidence Blob rows are not exact")
        evidence_row = singleton_rows[AuxiliaryTable.EVIDENCE_ITEM_REVISION]
        evidence_digest = _digest(canonical_json_bytes(evidence.to_payload()))
        if (
            canonical_payload(
                _evidence_revision_payload_from_writes(evidence_row, auxiliary_writes)
            ).sha256
            != evidence_digest
            or evidence_row.values["payload_digest"] != evidence_digest
        ):
            raise ValueError("security-disposed Evidence row is not exact")
        expected_directive = {
            "directive_id": directive.directive_id,
            "authorization_json": {
                "authorization_sha256": directive.authorization_sha256
            },
            "exact_scope_json": {
                "reason": directive.reason,
                "blob_sha256s": list(directive.blob_sha256s),
                "evidence_references": [
                    list(item) for item in directive.evidence_references
                ],
            },
            "lifecycle": directive.lifecycle,
        }
        expected_tombstone = {
            "tombstone_id": tombstone.tombstone_id,
            "evidence_id": tombstone.evidence_id,
            "evidence_revision": tombstone.evidence_revision,
            "directive_id": tombstone.directive_id,
            "reason_json": {"reason_sha256": tombstone.reason_sha256},
        }
        if (
            canonical_payload(
                singleton_rows[AuxiliaryTable.DELETION_DIRECTIVE].values
            ).sha256
            != canonical_payload(expected_directive).sha256
            or canonical_payload(
                singleton_rows[AuxiliaryTable.EVIDENCE_TOMBSTONE].values
            ).sha256
            != canonical_payload(expected_tombstone).sha256
        ):
            raise ValueError("Evidence security disposition row is not exact")
        return

    members = {
        (member.kind, member.member_id, member.revision): member
        for member in source.members
    }
    evidence_members = {
        (member.member_id, int(member.revision)): member
        for member in source.members
        if member.kind == "evidence" and member.revision is not None
    }
    for item in auxiliary_writes:
        values = item.values
        if item.table is AuxiliaryTable.BLOB:
            if ("blob", str(values["sha256"]), None) not in members:
                raise ValueError("Closure source does not contain the Blob row")
        elif item.table is AuxiliaryTable.EVIDENCE_ITEM_REVISION:
            key = (str(values["evidence_id"]), int(values["revision"]))
            member = evidence_members.get(key)
            if member is None:
                raise ValueError("Closure source does not contain the Evidence row")
            reconstructed = _evidence_revision_payload_from_writes(
                item, auxiliary_writes
            )
            if (
                canonical_payload(reconstructed).sha256 != member.payload_sha256
                or values["payload_digest"] != member.payload_sha256
            ):
                raise ValueError(
                    "Evidence row content does not match its closure digest"
                )
        elif item.table is AuxiliaryTable.EVIDENCE_BLOB:
            evidence_key = (
                str(values["evidence_id"]),
                int(values["evidence_revision"]),
            )
            if (
                evidence_key not in evidence_members
                or (
                    "blob",
                    str(values["blob_sha256"]),
                    None,
                )
                not in members
            ):
                raise ValueError("Evidence-Blob link is outside the closure")
        elif item.table is AuxiliaryTable.PROVENANCE_EVENT:
            member = members.get(("provenance", str(values["provenance_id"]), 1))
            contract = {
                "provenance_id": values["provenance_id"],
                "evidence_id": values["evidence_id"],
                "evidence_revision": values["evidence_revision"],
                "origin": values["origin_json"],
                "activity": values["activity_json"],
                "agent": values["agent_json"],
                "tool": values["tool_json"],
                "input": values["input_json"],
                "transformation": values["transformation_json"],
                "custody": values["custody_json"],
            }
            if (
                member is None
                or canonical_payload(contract).sha256 != member.payload_sha256
            ):
                raise ValueError("Provenance row does not match its closure member")
        elif item.table is AuxiliaryTable.INDEPENDENCE_DISCLOSURE:
            member = members.get(
                ("independence_disclosure", str(values["disclosure_id"]), 1)
            )
            contract = {
                "disclosure_id": values["disclosure_id"],
                "evidence_id": values["evidence_id"],
                "evidence_revision": values["evidence_revision"],
                "model": values["model_json"],
                "exposure": values["exposure_json"],
                "method": values["method_json"],
                "sources": values["sources_json"],
                "implementation": values["implementation_json"],
                "environment": values["environment_json"],
                "correlation": values["correlation_json"],
            }
            if (
                member is None
                or canonical_payload(contract).sha256 != member.payload_sha256
            ):
                raise ValueError("Independence row does not match its closure member")
        elif item.table is AuxiliaryTable.EVIDENCE_RELATION:
            for key in (
                (str(values["source_evidence_id"]), int(values["source_revision"])),
                (str(values["target_evidence_id"]), int(values["target_revision"])),
            ):
                if key not in evidence_members:
                    raise ValueError("Evidence relation leaves the exact closure")
        elif item.table is AuxiliaryTable.CLOSURE_MANIFEST:
            expected = {
                "closure_id": source.closure_id,
                "root_kind": source.root.target_kind,
                "root_digest": source.manifest_sha256,
                "members_json": [member.to_payload() for member in source.members],
                "contract_json": source.to_payload(),
            }
            if canonical_payload(values).sha256 != canonical_payload(expected).sha256:
                raise ValueError("Closure row is not the exact typed ClosureManifest")
        else:
            raise ValueError("Closure commit contains an unsupported Evidence row")
    for advance in evidence_head_advances:
        member = evidence_members.get((advance.evidence_id, advance.target_revision))
        if member is None or member.payload_sha256 != advance.target_payload_digest:
            raise ValueError("Evidence head advancement is outside the closure")
    closure_rows = [
        item
        for item in auxiliary_writes
        if item.table is AuxiliaryTable.CLOSURE_MANIFEST
    ]
    if (
        len(closure_rows) != 1
        or str(closure_rows[0].values["closure_id"]) != source.closure_id
    ):
        raise ValueError(
            "verified Evidence commit requires its one exact ClosureManifest row"
        )














def _validate_source_to_writes(
    *,
    family: RevisionCommandFamily,
    source: object,
    command_id: str,
    command_kind: str,
    writes: Sequence[RevisionWrite],
    auxiliary_writes: Sequence[AuxiliaryWrite],
    evidence_head_advances: Sequence[EvidenceHeadAdvance],
    prepared_receipt: object | None = None,
    allocation: Mapping[str, Any] | None = None,
    result_context: object | None = None,
) -> None:
    """Reject physical rows that differ from the exact successor projection."""

    del family, command_id, command_kind
    if prepared_receipt is not None or allocation is not None or result_context is not None:
        raise ValueError("successor storage has no generic Attempt ingress")
    if type(source) is not _SuccessorStorageCommandSource:
        raise TypeError("current storage commands require an exact successor source")
    if source.projection_digest != _successor_projection_digest(
        writes,
        auxiliary_writes,
        evidence_head_advances,
    ):
        raise ValueError(
            "successor storage rows differ from their exact typed projection"
        )
    if source.command_kind == "reauthorize_mission_revision" and (
        len(writes) != 1
        or canonical_payload(writes[0].payload).sha256
        != canonical_payload(source.semantic_payload.get("mission")).sha256
    ):
        raise ValueError(
            "Mission reauthorization write differs from its exact new grant"
        )
    if source.command_kind == "initialize_direct_mission_genesis":
        projected_heads = source.semantic_payload.get("heads")
        actual_heads = tuple(
            {
                "kind": write.object_id.kind.value,
                "identity": write.object_id.value,
                "revision": 1,
                "payload_sha256": canonical_payload(write.payload).sha256,
            }
            for write in writes
        )
        if (
            not isinstance(projected_heads, (list, tuple))
            or tuple(projected_heads) != actual_heads
        ):
            raise ValueError(
                "successor genesis writes differ from their exact direct heads"
            )














_ADMITTED_RESULT_REBIND_COMMAND_KIND = "rebind_admitted_result"
_ADMITTED_RESULT_REBIND_CONTRACT = (
    "mathematical_research.admitted_result_rebind.v1"
)
_ADMITTED_RESULT_REBIND_ACTOR = "workstation-admitted-result-rebind"
_ADMITTED_RESULT_REBIND_AUTHORIZATION_KEYS = frozenset(
    {
        "authority_kind",
        "contract",
        "project_id",
        "mission_id",
        "admitted_result",
        "source_canonical_authority",
        "source_canonical_authority_digest",
        "target_canonical_authority",
        "target_canonical_authority_digest",
        "selected_release_sha",
        "predecessor_checkpoint_ref",
    }
)


def _admitted_result_rebind_authorization(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    journal: _ValidatedTransitionJournalRow | sqlite3.Row,
    expected_source_authority_digest: str | None = None,
    expected_target_authority_digest: str | None = None,
) -> Mapping[str, Any]:
    """Validate one exact canonical result rebind from retained authority.

    The journal is the only durable rebind fact.  Admission records remain
    proof-neutral; this validator proves that the exceptional authority delta
    is exactly the one derived from one persisted authorizing Decision.
    """

    journal_row = journal.row if isinstance(journal, _ValidatedTransitionJournalRow) else journal
    if str(journal_row["command_kind"]) != _ADMITTED_RESULT_REBIND_COMMAND_KIND:
        raise WorkspaceIntegrityError("admitted-result rebind command kind is stale")
    if isinstance(journal, _ValidatedTransitionJournalRow) and (
        journal.changed_heads
        or journal.auxiliary_writes
        or journal.evidence_head_advances
    ):
        raise WorkspaceIntegrityError(
            "admitted-result rebind must not change owner or auxiliary state"
        )
    try:
        authorization = loads_strict_json_object(
            str(journal_row["authorization_json"])
        )
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise WorkspaceIntegrityError(
            "admitted-result rebind authorization is not strict JSON"
        ) from exc
    source_authority = authorization.get("source_canonical_authority")
    target_authority = authorization.get("target_canonical_authority")
    source_digest = authorization.get("source_canonical_authority_digest")
    target_digest = authorization.get("target_canonical_authority_digest")
    checkpoint_ref = authorization.get("predecessor_checkpoint_ref")
    admitted_result = authorization.get("admitted_result")
    if (
        set(authorization) != _ADMITTED_RESULT_REBIND_AUTHORIZATION_KEYS
        or authorization.get("authority_kind") != "admitted_result_rebind"
        or authorization.get("contract") != _ADMITTED_RESULT_REBIND_CONTRACT
        or authorization.get("project_id") != project_id
        or not isinstance(authorization.get("mission_id"), str)
        or not authorization["mission_id"]
        or not isinstance(source_authority, Mapping)
        or not isinstance(target_authority, Mapping)
        or not isinstance(source_digest, str)
        or re.fullmatch(r"[0-9a-f]{64}", source_digest) is None
        or not isinstance(target_digest, str)
        or re.fullmatch(r"[0-9a-f]{64}", target_digest) is None
        or source_digest == target_digest
        or not isinstance(authorization.get("selected_release_sha"), str)
        or re.fullmatch(r"[0-9a-f]{40}", authorization["selected_release_sha"])
        is None
        or not isinstance(checkpoint_ref, Mapping)
        or set(checkpoint_ref) != {"checkpoint_id", "payload_sha256"}
        or not isinstance(checkpoint_ref.get("checkpoint_id"), str)
        or not checkpoint_ref["checkpoint_id"]
        or not isinstance(checkpoint_ref.get("payload_sha256"), str)
        or re.fullmatch(r"[0-9a-f]{64}", checkpoint_ref["payload_sha256"])
        is None
        or not isinstance(admitted_result, Mapping)
    ):
        raise WorkspaceIntegrityError(
            "admitted-result rebind authorization has the wrong closed binding"
        )
    source_validated = _validated_current_canonical_authority_json(
        canonical_payload(source_authority).text
    )
    target_validated = _validated_current_canonical_authority_json(
        canonical_payload(target_authority).text
    )
    if (
        canonical_payload(source_validated).sha256 != source_digest
        or canonical_payload(target_validated).sha256 != target_digest
        or target_validated["source_commit"]
        != authorization["selected_release_sha"]
        or (
            expected_source_authority_digest is not None
            and source_digest != expected_source_authority_digest
        )
        or (
            expected_target_authority_digest is not None
            and target_digest != expected_target_authority_digest
        )
        or str(journal_row["canonical_effect"]) != "exact_authorized_delta"
    ):
        raise WorkspaceIntegrityError(
            "admitted-result rebind authority delta is stale"
        )

    checkpoint = _read_continuation_checkpoint_from_connection(
        connection,
        checkpoint_id=str(checkpoint_ref["checkpoint_id"]),
        mission_id=str(authorization["mission_id"]),
    )
    if (
        checkpoint is None
        or checkpoint["payload_digest"] != checkpoint_ref["payload_sha256"]
        or int(checkpoint["project_commit_no"])
        >= int(journal_row["project_commit_no"])
    ):
        raise WorkspaceIntegrityError(
            "admitted-result rebind predecessor checkpoint is absent or stale"
        )

    candidate_ref = admitted_result.get("candidate_ref")
    decision_ref = admitted_result.get("admission_decision_ref")
    if (
        set(admitted_result)
        != {
            "target",
            "disposition",
            "theorem_or_counterexample_claim",
            "candidate_ref",
            "admission_decision_ref",
        }
        or admitted_result.get("target") != "riemann_hypothesis"
        or admitted_result.get("disposition") not in {"proved", "disproved"}
        or not isinstance(
            admitted_result.get("theorem_or_counterexample_claim"), str
        )
        or not admitted_result["theorem_or_counterexample_claim"].strip()
        or not isinstance(candidate_ref, Mapping)
        or not isinstance(decision_ref, Mapping)
        or set(decision_ref) != {"decision_id", "digest_sha256"}
        or not isinstance(decision_ref.get("decision_id"), str)
        or not decision_ref["decision_id"]
        or not isinstance(decision_ref.get("digest_sha256"), str)
        or re.fullmatch(r"[0-9a-f]{64}", decision_ref["digest_sha256"])
        is None
    ):
        raise WorkspaceIntegrityError(
            "admitted-result rebind result binding is invalid"
        )
    evidence = _admission_evidence_from_connection(
        connection,
        evidence_id=str(decision_ref["decision_id"]),
        subtype=ADMISSION_DECISION_EVIDENCE_SUBTYPE,
    )
    if evidence is None:
        raise WorkspaceIntegrityError(
            "admitted-result rebind Admission Decision is absent"
        )
    try:
        decision = admission_decision_from_evidence(evidence)
        from .canonical_admission import admitted_result_from_decision

        expected_result = admitted_result_from_decision(decision)
    except (TypeError, ValueError) as exc:
        raise WorkspaceIntegrityError(
            "admitted-result rebind Admission Decision is invalid"
        ) from exc
    if (
        decision.disposition != ADMISSION_DECISION_AUTHORIZE
        or decision.payload_digest != decision_ref["digest_sha256"]
        or deep_thaw(expected_result) != deep_thaw(admitted_result)
        or decision.candidate_ref.to_payload() != candidate_ref
        or decision.candidate_ref.mission_id != authorization["mission_id"]
    ):
        raise WorkspaceIntegrityError(
            "admitted-result rebind differs from its exact Admission Decision"
        )
    return deep_freeze(authorization)


def _current_admitted_result_from_connection(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    mission_id: str,
    journal_index: _ValidatedJournalIndex | None = None,
) -> Mapping[str, Any] | None:
    """Read the terminal result only from its exact current rebind journal.

    Candidate/A1 and Admission records remain proof-neutral.  This projection
    therefore does not infer canonical truth from their consensus: it returns a
    result only when the Store's current canonical authority is the exact target
    of the controller-owned admitted-result rebind.
    """

    if journal_index is not None and mission_id in journal_index.admitted_results:
        return journal_index.admitted_results[mission_id]
    metadata = connection.execute(
        "SELECT schema_version, root_digest_version, operating_mode, canonical_authority_digest "
        "FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    if metadata is None:
        raise WorkspaceIntegrityError("admitted-result projection lacks workspace metadata")
    current_authority_digest = str(metadata["canonical_authority_digest"])
    routine_root6 = journal_index is None and (
        int(metadata["schema_version"]), int(metadata["root_digest_version"]),
        str(metadata["operating_mode"]),
    ) == (10, 6, "mission_runtime")
    if routine_root6:
        rows = tuple(connection.execute(
            "SELECT * FROM transition_journal WHERE command_kind = ? "
            "AND json_extract(authorization_json, '$.target_canonical_authority_digest') = ? "
            "ORDER BY sequence_no LIMIT 2",
            (_ADMITTED_RESULT_REBIND_COMMAND_KIND, current_authority_digest),
        ))
        if not rows and connection.execute(
            "SELECT 1 FROM transition_journal WHERE command_kind = ? LIMIT 1",
            (_ADMITTED_RESULT_REBIND_COMMAND_KIND,),
        ).fetchone() is not None:
            raise WorkspaceIntegrityError("current canonical authority has no unique admitted-result rebind")
    elif journal_index is None:
        rows = tuple(connection.execute(
            "SELECT * FROM transition_journal WHERE command_kind = ? ORDER BY project_commit_no",
            (_ADMITTED_RESULT_REBIND_COMMAND_KIND,),
        ))
    else:
        rows = tuple(item.row for item in journal_index.journals_by_kind.get(_ADMITTED_RESULT_REBIND_COMMAND_KIND, ()))
    if not rows:
        if journal_index is not None:
            journal_index.admitted_results[mission_id] = None
        return None
    matching: list[Mapping[str, Any]] = []
    canonical_result: Mapping[str, Any] | None = None
    for row in rows:
        if routine_root6:
            _validated_commit_envelope(
                connection, project_id=project_id, commit_no=int(row["project_commit_no"])
            )
        try:
            changed_heads = loads_strict_json(str(row["changed_heads_json"]))
            auxiliary_writes = loads_strict_json(
                str(row["auxiliary_writes_json"])
            )
            evidence_advances = loads_strict_json(
                str(row["evidence_head_advances_json"])
            )
            authorization = _admitted_result_rebind_authorization(
                connection,
                project_id=project_id,
                journal=row,
            )
        except (TypeError, ValueError, UnicodeDecodeError) as exc:
            raise WorkspaceIntegrityError(
                "admitted-result projection journal is invalid"
            ) from exc
        if (
            str(row["project_id"]) != project_id
            or str(row["actor"]) != _ADMITTED_RESULT_REBIND_ACTOR
            or changed_heads != []
            or auxiliary_writes != []
            or evidence_advances != []
            or canonical_payload(auxiliary_writes).sha256
            != str(row["auxiliary_writes_digest"])
            or canonical_payload(evidence_advances).sha256
            != str(row["evidence_head_advances_digest"])
        ):
            raise WorkspaceIntegrityError(
                "admitted-result projection journal changed noncanonical state"
            )
        transition_body = {
            "sequence_no": int(row["sequence_no"]),
            "project_id": str(row["project_id"]),
            "project_commit_no": int(row["project_commit_no"]),
            "command_id": str(row["command_id"]),
            "command_kind": str(row["command_kind"]),
            "request_digest": str(row["request_digest"]),
            "actor": str(row["actor"]),
            "writer_epoch": int(row["writer_epoch"]),
            "changed_heads": changed_heads,
            "auxiliary_writes_digest": str(row["auxiliary_writes_digest"]),
            "evidence_head_advances_digest": str(
                row["evidence_head_advances_digest"]
            ),
            "authorization_digest": canonical_payload(authorization).sha256,
            "canonical_effect": str(row["canonical_effect"]),
            "predecessor_digest": row["predecessor_digest"],
            "created_at": str(row["created_at"]),
        }
        if "changed_head_rows_json" in row.keys() and row["changed_head_rows_json"] is not None:
            changed_head_rows = loads_strict_json(str(row["changed_head_rows_json"]))
            if changed_head_rows != [] or str(row["changed_head_rows_json"]) != "[]":
                raise WorkspaceIntegrityError("admitted-result projection changed typed-row state")
            transition_body["changed_head_rows_digest"] = canonical_payload(changed_head_rows).sha256
        if _digest(canonical_json_bytes(transition_body)) != str(
            row["digest_sha256"]
        ):
            raise WorkspaceIntegrityError(
                "admitted-result projection journal digest is stale"
            )
        if authorization["mission_id"] != mission_id:
            raise WorkspaceIntegrityError(
                "admitted-result projection crossed its Mission boundary"
            )
        result = authorization["admitted_result"]
        if canonical_result is None:
            canonical_result = result
        elif deep_thaw(canonical_result) != deep_thaw(result):
            raise WorkspaceIntegrityError(
                "admitted-result rebind history contains conflicting terminal truth"
            )
        if authorization["target_canonical_authority_digest"] == (
            current_authority_digest
        ):
            matching.append(
                deep_freeze(
                    {
                        "admitted_result": deep_thaw(result),
                        "admission_decision_ref": {
                            "id": result["admission_decision_ref"]["decision_id"],
                            "digest_sha256": result["admission_decision_ref"][
                                "digest_sha256"
                            ],
                        },
                        "project_commit": int(row["project_commit_no"]),
                        "transition_digest": str(row["digest_sha256"]),
                        "canonical_authority_digest": current_authority_digest,
                    }
                )
            )
    if len(matching) != 1:
        raise WorkspaceIntegrityError(
            "current canonical authority has no unique admitted-result rebind"
        )
    if journal_index is not None:
        journal_index.admitted_results[mission_id] = matching[0]
    return matching[0]


def _command_canonical_effect(command_kind: str) -> str:
    return (
        "exact_authorized_delta"
        if command_kind
        in {
            "persist_admission_canonical_receipt",
            "complete_admission_canonical_rebind",
            "upgrade_dot6_successor",
            _ADMITTED_RESULT_REBIND_COMMAND_KIND,
        }
        else "none"
    )


def _validated_historical_admission_transactions(
    connection: sqlite3.Connection,
    *,
    validated_journals: Sequence[_ValidatedTransitionJournalRow],
) -> Mapping[str, Mapping[str, Any]]:
    """Validate retired canonical Admission rows without reissuing live owners."""

    stages: dict[str, list[tuple[str, Mapping[str, Any]]]] = {}
    allowed = (
        "persist_admission_canonical_intent",
        "persist_admission_canonical_receipt",
        "complete_admission_canonical_rebind",
    )
    for journal in validated_journals:
        references = tuple(
            reference
            for reference in journal.auxiliary_writes
            if isinstance(reference, Mapping)
            and reference.get("table")
            == AuxiliaryTable.ADMISSION_CANONICAL_TRANSACTION.value
        )
        if not references:
            continue
        command_kind = str(journal.row["command_kind"])
        if (
            len(references) != 1
            or len(journal.auxiliary_writes) != 1
            or command_kind not in allowed
        ):
            raise WorkspaceIntegrityError(
                "historical canonical Admission stage is ambiguous"
            )
        primary_key = references[0].get("primary_key")
        if (
            not isinstance(primary_key, Mapping)
            or set(primary_key) != {"transaction_id"}
            or not isinstance(primary_key.get("transaction_id"), str)
            or not primary_key["transaction_id"]
        ):
            raise WorkspaceIntegrityError(
                "historical canonical Admission identity is invalid"
            )
        stages.setdefault(str(primary_key["transaction_id"]), []).append(
            (command_kind, references[0])
        )

    persisted_ids = {
        str(row["transaction_id"])
        for row in connection.execute(
            "SELECT transaction_id FROM admission_canonical_transaction"
        )
    }
    if persisted_ids != set(stages):
        raise WorkspaceIntegrityError(
            "historical canonical Admission rows differ from journal history"
        )

    spec = _AUXILIARY_SPECS[AuxiliaryTable.ADMISSION_CANONICAL_TRANSACTION]
    records: dict[str, Mapping[str, Any]] = {}
    for transaction_id in sorted(stages):
        row = connection.execute(
            "SELECT " + ", ".join(spec.columns)
            + " FROM admission_canonical_transaction WHERE transaction_id = ?",
            (transaction_id,),
        ).fetchone()
        if row is None:
            raise WorkspaceIntegrityError(
                "historical canonical Admission row is missing"
            )
        values = {column: row[column] for column in spec.columns}
        lifecycle = str(values["lifecycle"])
        expected_stages = {
            "pending": allowed[:1],
            "applied": allowed[:2],
            "rebound": allowed,
        }.get(lifecycle)
        actual_stages = tuple(kind for kind, _reference in stages[transaction_id])
        if expected_stages is None or actual_stages != expected_stages:
            raise WorkspaceIntegrityError(
                "historical canonical Admission lifecycle is not contiguous"
            )
        final_reference = stages[transaction_id][-1][1]
        if _row_digest(
            AuxiliaryTable.ADMISSION_CANONICAL_TRANSACTION.value,
            values,
        ) != final_reference.get("row_digest"):
            raise WorkspaceIntegrityError(
                "historical canonical Admission final row digest is stale"
            )

        decoded: dict[str, Any] = {}
        for column in (
            "intent_json",
            "successor_json",
            "receipt_json",
            "workspace_rebind_json",
        ):
            raw = values[column]
            decoded[column.removesuffix("_json")] = (
                loads_strict_json_object(str(raw)) if raw is not None else None
            )
        for document_key, digest_column in (
            ("intent", "intent_digest"),
            ("successor", "successor_digest"),
            ("receipt", "receipt_digest"),
            ("workspace_rebind", "workspace_rebind_digest"),
        ):
            document = decoded[document_key]
            digest = values[digest_column]
            if (document is None) != (digest is None) or (
                document is not None
                and canonical_payload(document).sha256 != str(digest)
            ):
                raise WorkspaceIntegrityError(
                    "historical canonical Admission document digest is invalid"
                )
        if (
            (
                lifecycle == "pending"
                and (
                    decoded["receipt"] is not None
                    or decoded["workspace_rebind"] is not None
                )
            )
            or (
                lifecycle == "applied"
                and (
                    decoded["receipt"] is None
                    or decoded["workspace_rebind"] is not None
                )
            )
            or (
                lifecycle == "rebound"
                and (decoded["receipt"] is None or decoded["workspace_rebind"] is None)
            )
        ):
            raise WorkspaceIntegrityError(
                "historical canonical Admission stage payload is inconsistent"
            )
        records[transaction_id] = MappingProxyType(
            {
                **values,
                **decoded,
            }
        )
    return MappingProxyType(records)


def _revision_command_envelope_digest(
    *,
    project_id: str,
    root_identity: str,
    command_id: str,
    actor: str,
    command_kind: str,
    request: Mapping[str, Any],
    writes: Sequence[RevisionWrite],
    result: Mapping[str, Any],
    auxiliary_writes: Sequence[AuxiliaryWrite],
    evidence_head_advances: Sequence[EvidenceHeadAdvance],
    authorization: Mapping[str, Any] | None,
    expected_project_commit: int,
    expected_root_digest: str,
    expected_canonical_authority_digest: str,
) -> str:
    material = {
        "project_id": project_id,
        "root_identity": root_identity,
        "command_id": command_id,
        "actor": actor,
        "command_kind": command_kind,
        "request_digest": canonical_payload(request).sha256,
        "writes": [
            {
                "object": write.object_id.key,
                "expected_revision": write.expected_revision,
                "payload_digest": canonical_payload(write.payload).sha256,
                "authorization_digest": canonical_payload(write.authorization).sha256,
                "terminal_history_digest": canonical_payload(
                    write.terminal_history
                ).sha256,
                "created_session_id": write.created_session_id,
                "created_evidence_id": write.created_evidence_id,
            }
            for write in writes
        ],
        "result_digest": canonical_payload(result).sha256,
        "auxiliary_writes": [
            {
                "table": write.table.value,
                "values_digest": canonical_payload(write.values).sha256,
            }
            for write in auxiliary_writes
        ],
        "evidence_head_advances": [
            {
                "evidence_id": item.evidence_id,
                "target_revision": item.target_revision,
                "target_payload_digest": item.target_payload_digest,
                "expected_revision": item.expected_revision,
                "expected_payload_digest": item.expected_payload_digest,
            }
            for item in evidence_head_advances
        ],
        "authorization_digest": canonical_payload(authorization or {}).sha256,
        "expected_project_commit": expected_project_commit,
        "expected_root_digest": expected_root_digest,
        "expected_canonical_authority_digest": expected_canonical_authority_digest,
        "canonical_effect": _command_canonical_effect(command_kind),
    }
    return _digest(canonical_json_bytes(material))


def _successor_bound_request_payload(
    *,
    project_id: str,
    root_identity: str,
    command_id: str,
    command_kind: str,
    actor: str,
    request: Mapping[str, Any],
    prepared: Sequence[tuple[Any, Any, Any, Any]],
    frozen_auxiliary: Sequence[AuxiliaryWrite],
    evidence_head_advances: Sequence[EvidenceHeadAdvance],
    frozen_result: Mapping[str, Any],
    command_authority: RevisionCommandAuthority,
    expected_project_commit: int,
    expected_root_digest: str,
    expected_canonical_authority_digest: str,
    canonical_effect: str,
) -> Any:
    """Preserve the immutable writer envelope for writes and historical binding."""
    return canonical_payload(
        {
            "project_id": project_id,
            "root_identity": root_identity,
            "command_id": command_id,
            "command_kind": command_kind,
            "actor": actor,
            "request": request,
            "writes": [
                {
                    "object": write.object_id.key,
                    "expected_revision": write.expected_revision,
                    "payload_digest": payload.sha256,
                    "authorization_digest": authorization_payload.sha256,
                    "terminal_history_digest": terminal_payload.sha256,
                    "created_session_id": write.created_session_id,
                    "created_evidence_id": write.created_evidence_id,
                }
                for write, payload, authorization_payload, terminal_payload in prepared
            ],
            "auxiliary_writes": [
                {"table": write.table.value, "values": write.values}
                for write in frozen_auxiliary
            ],
            "evidence_head_advances": [
                {
                    "evidence_id": item.evidence_id,
                    "target_revision": item.target_revision,
                    "target_payload_digest": item.target_payload_digest,
                    "expected_revision": item.expected_revision,
                    "expected_payload_digest": item.expected_payload_digest,
                }
                for item in evidence_head_advances
            ],
            "result": frozen_result,
            "authorization": {},
            "command_authority": {
                "family": command_authority.family.value,
                "source_kind": command_authority.source_kind,
                "source_digest": command_authority.source_digest,
                "envelope_digest": command_authority.envelope_digest,
                "bound_root_identity": (command_authority.bound_root_identity),
                # Preserve the historical command-envelope shape so replay
                # digests for ordinary persisted commands remain stable.
                "card11_capability_digest": None,
                "card11_capability_nonce": None,
            },
            "expected_project_commit": expected_project_commit,
            "expected_root_digest": expected_root_digest,
            "expected_canonical_authority_digest": expected_canonical_authority_digest,
            "canonical_effect": canonical_effect,
        }
    )


def _issue_successor_command_authority(
    *,
    source: _SuccessorStorageCommandSource,
    project_id: str,
    root_identity: str,
    command_id: str,
    actor: str,
    command_kind: str,
    request: Mapping[str, Any],
    writes: Sequence[RevisionWrite],
    result: Mapping[str, Any],
    auxiliary_writes: Sequence[AuxiliaryWrite] = (),
    evidence_head_advances: Sequence[EvidenceHeadAdvance] = (),
    expected_project_commit: int,
    expected_root_digest: str,
    expected_canonical_authority_digest: str,
) -> RevisionCommandAuthority:
    """Issue authority only for one exact successor owner projection."""

    if type(source) is not _SuccessorStorageCommandSource:
        raise TypeError("current storage authority requires an exact successor source")
    family = source.family
    source_kind, source_digest = _typed_command_source_binding(family, source)
    _validate_family_scope(
        family=family,
        source_kind=source_kind,
        command_kind=command_kind,
        writes=writes,
        auxiliary_writes=auxiliary_writes,
        evidence_head_advances=evidence_head_advances,
    )
    _validate_typed_source_command_binding(
        family=family,
        source=source,
        source_digest=source_digest,
        project_id=project_id,
        root_identity=root_identity,
        actor=actor,
        expected_project_commit=expected_project_commit,
        expected_root_digest=expected_root_digest,
        expected_canonical_authority_digest=expected_canonical_authority_digest,
        command_id=command_id,
        command_kind=command_kind,
        request=request,
        authorization=None,
    )
    _validate_source_to_writes(
        family=family,
        source=source,
        command_id=command_id,
        command_kind=command_kind,
        writes=writes,
        auxiliary_writes=auxiliary_writes,
        evidence_head_advances=evidence_head_advances,
    )
    authority = RevisionCommandAuthority(
        family=family,
        source=source,
        source_kind=source_kind,
        source_digest=source_digest,
        envelope_digest=_revision_command_envelope_digest(
            project_id=project_id,
            root_identity=root_identity,
            command_id=command_id,
            actor=actor,
            command_kind=command_kind,
            request=request,
            writes=writes,
            result=result,
            auxiliary_writes=auxiliary_writes,
            evidence_head_advances=evidence_head_advances,
            authorization=None,
            expected_project_commit=expected_project_commit,
            expected_root_digest=expected_root_digest,
            expected_canonical_authority_digest=(
                expected_canonical_authority_digest
            ),
        ),
        required_head_digests=(),
        mission_snapshot_before_digest=None,
        mission_snapshot_before_json=None,
        mission_snapshot_after_digest=None,
        mission_snapshot_after_json=None,
        bound_root_identity=root_identity,
        _seal=_REVISION_COMMAND_AUTHORITY_SEAL,
    )
    object.__setattr__(
        authority,
        "_issuance_tag",
        _revision_command_authority_tag(authority),
    )
    authority.verify_issued()
    return authority


def _row_digest(table: str, values: Mapping[str, Any]) -> str:
    return _digest(canonical_json_bytes({"table": table, "values": values}))


def _applied_migration_set_digest(connection: sqlite3.Connection) -> str:
    rows = tuple(
        connection.execute(
            "SELECT version, name, digest_sha256 FROM schema_migration ORDER BY version"
        )
    )
    return _digest(
        canonical_json_bytes(
            [
                {
                    "version": int(row["version"]),
                    "name": str(row["name"]),
                    "sha256": str(row["digest_sha256"]),
                }
                for row in rows
            ]
        )
    )


def _validated_writer_epoch_chain(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    current_writer_epoch: int | None,
) -> tuple[sqlite3.Row, ...]:
    """Validate the one contiguous Store writer-epoch chain."""

    rows = tuple(connection.execute("SELECT * FROM writer_epoch ORDER BY epoch"))
    active = tuple(row for row in rows if str(row["lifecycle"]) == "active")
    if current_writer_epoch is None:
        if active:
            raise WorkspaceIntegrityError(
                "active writer exists without metadata binding"
            )
    elif len(active) != 1 or int(active[0]["epoch"]) != current_writer_epoch:
        raise WorkspaceIntegrityError("current writer epoch is not uniquely active")
    previous_epoch: int | None = None
    for expected_epoch, row in enumerate(rows, start=1):
        epoch = int(row["epoch"])
        predecessor_epoch = (
            int(row["predecessor_epoch"])
            if row["predecessor_epoch"] is not None
            else None
        )
        writer_values = {column: row[column] for column in _WRITER_DIGEST_COLUMNS}
        if (
            epoch != expected_epoch
            or predecessor_epoch != previous_epoch
            or str(row["project_id"]) != project_id
            or str(row["row_digest"]) != _writer_digest(writer_values)
        ):
            raise WorkspaceIntegrityError("writer epoch chain is not contiguous")
        if row["takeover_evidence_json"] is not None:
            loads_strict_json_object(str(row["takeover_evidence_json"]))
        previous_epoch = epoch
    return rows


def _root_auxiliary_projection_sql(
    connection: sqlite3.Connection,
    *,
    table: AuxiliaryTable,
    spec: _AuxiliarySpec,
    root_digest_version: int,
) -> tuple[str, tuple[str, ...]]:
    """Return the exact physical query for one logical root projection."""

    persisted_columns = spec.columns + (
        ("row_digest",) if spec.stored_row_digest else ()
    )
    if root_digest_version != 3:
        return ", ".join(persisted_columns), persisted_columns

    physical_columns = frozenset(
        str(row["name"])
        for row in connection.execute(f"PRAGMA table_info({table.value})")
    )
    aliases: dict[str, str] = {}
    if table is AuxiliaryTable.ATTEMPT_REFERENCE:
        if "intent_digest" not in physical_columns:
            aliases["intent_digest"] = "intent_sha256"
    elif table is AuxiliaryTable.SESSION_ATTEMPT_BINDING:
        if "prepared_record_digest" not in physical_columns:
            aliases["prepared_record_digest"] = "journal_record_sha256"

    missing = sorted(
        logical
        for logical in persisted_columns
        if aliases.get(logical, logical) not in physical_columns
    )
    if missing:
        raise WorkspaceIntegrityError(
            f"root3 {table.value} projection is missing columns: {', '.join(missing)}"
        )
    select_sql = ", ".join(
        (f"{aliases[logical]} AS {logical}" if logical in aliases else logical)
        for logical in persisted_columns
    )
    return select_sql, persisted_columns


_ROOT5_EXECUTION_CONTRACT = "mission_independent_owners.v1"


def _command_result_transition_fields(
    journal: _ValidatedTransitionJournalRow,
) -> Mapping[str, Any]:
    """Return the exact delta fields written by this transition's result owner."""
    if str(journal.row["command_kind"]) == _ROOT5_AUXILIARY_CUTOVER_COMMAND_KIND:
        # The populated .6 schema8/root4 -> schema9/root5 upgrader owns a
        # frozen four-field envelope. It never wrote the ordinary command's
        # redundant delta fields, including after this history is migrated.
        # Recognize its exact legacy contract, not arbitrary missing fields.
        if journal.changed_head_rows is not None:
            raise WorkspaceIntegrityError("legacy cutover result has a nonlegacy transition")
        cutover = _root5_auxiliary_cutover_project_commit((journal,))
        _root5_cutover_authorization((journal,), cutover_project_commit=cutover)
        return {}
    return {
        "changed_heads": list(journal.changed_heads),
        "auxiliary_writes_digest": str(journal.row["auxiliary_writes_digest"]),
        "evidence_head_advances_digest": str(journal.row["evidence_head_advances_digest"]),
        "auxiliary_write_count": len(journal.auxiliary_writes),
        "canonical_effect": str(journal.row["canonical_effect"]),
    }


def _validated_commit_envelope(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    commit_no: int,
) -> _ValidatedTransitionJournalRow | None:
    """Check an exact commit/result/journal and its immediate predecessor.

    This does not walk the chain or inspect the transition's owner rows. Those
    are distinct checks at the current-delta and operation-consumer boundaries.
    """
    cache_scope = _ACTIVE_COMMIT_ENVELOPE_CACHE.get()
    cache = (
        cache_scope[1]
        if cache_scope is not None and cache_scope[0] is connection
        else None
    )
    cache_key = (project_id, commit_no)
    if cache is not None and cache_key in cache:
        return cache[cache_key]
    commit = connection.execute(
        "SELECT * FROM project_commit WHERE commit_no = ?", (commit_no,),
    ).fetchone()
    if commit is None or str(commit["project_id"]) != project_id or any(
        re.fullmatch(r"[0-9a-f]{64}", str(commit[column])) is None
        for column in ("root_digest", "canonical_authority_digest")
    ):
        raise WorkspaceIntegrityError("exact project commit envelope is invalid")
    if commit_no == 0:
        if commit["command_id"] is not None or commit["transition_head_digest"] is not None:
            raise WorkspaceIntegrityError("genesis commit must be command-free")
        if cache is not None:
            cache[cache_key] = None
        return None
    previous = connection.execute(
        "SELECT * FROM project_commit WHERE commit_no = ?", (commit_no - 1,),
    ).fetchone()
    if previous is None or str(previous["project_id"]) != project_id or any(
        re.fullmatch(r"[0-9a-f]{64}", str(previous[column])) is None
        for column in ("root_digest", "canonical_authority_digest")
    ):
        raise WorkspaceIntegrityError("exact project commit predecessor is invalid")
    journals = tuple(connection.execute(
        "SELECT * FROM transition_journal WHERE project_commit_no = ? LIMIT 2",
        (commit_no,),
    ))
    results = tuple(connection.execute(
        "SELECT * FROM command_result WHERE project_commit_no = ? LIMIT 2",
        (commit_no,),
    ))
    if len(journals) != 1 or len(results) != 1:
        raise WorkspaceIntegrityError("exact commit requires one journal and result")
    journal, result = journals[0], results[0]
    validated = _validated_transition_journal_row(
        journal, project_id=project_id, expected_sequence=commit_no,
        predecessor_digest=previous["transition_head_digest"],
    )
    try:
        document = loads_strict_json_object(str(result["result_json"]))
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise WorkspaceIntegrityError("exact command result is not strict JSON") from exc
    expected_result = {
        "project_commit": commit_no,
        "root_digest": str(commit["root_digest"]),
        "transition_digest": str(journal["digest_sha256"]),
        **_command_result_transition_fields(validated),
    }
    if (
        str(journal["command_id"]) != str(commit["command_id"])
        or str(journal["digest_sha256"]) != str(commit["transition_head_digest"])
        or str(journal["actor"]) != str(commit["created_by"])
        or str(journal["created_at"]) != str(commit["created_at"])
        or any(result[column] != journal[column] for column in (
            "command_id", "actor", "request_digest", "writer_epoch", "project_commit_no", "created_at",
        ))
        or canonical_payload(document).text != str(result["result_json"])
        or canonical_payload(document).sha256 != str(result["result_digest"])
        or set(document) != {"result", *expected_result}
        or any(document.get(key) != value for key, value in expected_result.items())
    ):
        raise WorkspaceIntegrityError("exact command result or commit binding is stale")
    writer = connection.execute(
        "SELECT * FROM writer_epoch WHERE epoch = ?", (int(journal["writer_epoch"]),),
    ).fetchone()
    if writer is None or str(writer["project_id"]) != project_id or (
        _writer_digest({column: writer[column] for column in _WRITER_DIGEST_COLUMNS})
        != str(writer["row_digest"])
    ):
        raise WorkspaceIntegrityError("exact transition writer row is corrupt")
    if cache is not None:
        cache[cache_key] = validated
    return validated


def _root6_commitment(
    *,
    project_id: str,
    schema_contract: Mapping[str, Any],
    project_commit_no: int,
    canonical_authority_digest: str,
    predecessor_project_commit_no: int | None,
    predecessor_root_digest: str | None,
    predecessor_transition_head_digest: str | None,
    transition_head_digest: str | None,
) -> str:
    """Commit one transition and fixed metadata, without an inventory of history."""

    body = {
        "root_digest_version": 6,
        "project_id": project_id,
        "operating_mode": "mission_runtime",
        "schema_contract": dict(schema_contract),
        "project_commit_no": project_commit_no,
        "canonical_authority_digest": canonical_authority_digest,
        "predecessor_project_commit_no": predecessor_project_commit_no,
        "predecessor_root_digest": predecessor_root_digest,
        "predecessor_transition_head_digest": predecessor_transition_head_digest,
        "transition_head_digest": transition_head_digest,
    }
    return _digest(b"mathematical_research.workspace_root.v6\x00" + canonical_json_bytes(body))


def _workspace_root_digest_for_connection(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    canonical_authority_digest: str,
    overrides: Mapping[tuple[IdentityKind, str], tuple[int, str]] | None = None,
    root_digest_version: int | None = None,
    operating_mode: str | None = None,
    schema_contract: Mapping[str, Any] | None = None,
) -> str:
    """Compute one versioned Store root from the caller's exact transaction."""

    if root_digest_version is None or operating_mode is None:
        metadata_exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'workspace_metadata'"
        ).fetchone()
        metadata = (
            connection.execute(
                "SELECT root_digest_version, operating_mode "
                "FROM workspace_metadata WHERE singleton = 1"
            ).fetchone()
            if metadata_exists is not None
            else None
        )
        if metadata is not None:
            if root_digest_version is None:
                root_digest_version = int(metadata["root_digest_version"])
            if operating_mode is None:
                operating_mode = str(metadata["operating_mode"])
    root_digest_version = 1 if root_digest_version is None else root_digest_version
    operating_mode = "inactive_foundation" if operating_mode is None else operating_mode
    if root_digest_version == 6:
        if operating_mode != "mission_runtime":
            raise WorkspaceIntegrityError("root6 requires mission_runtime mode")
        if overrides:
            raise WorkspaceIntegrityError("root6 commits a persisted transition, not head overrides")
        # Writers insert their pending commit before computing its root. The
        # primary-key tail lookup therefore selects both pending and read cuts.
        current = connection.execute(
            "SELECT commit_no, transition_head_digest FROM project_commit "
            "ORDER BY commit_no DESC LIMIT 1"
        ).fetchone()
        commit_no = 0 if current is None else int(current["commit_no"])
        previous = None if commit_no == 0 else connection.execute(
            "SELECT commit_no, root_digest, transition_head_digest FROM project_commit "
            "WHERE commit_no = ?", (commit_no - 1,),
        ).fetchone()
        if commit_no and previous is None:
            raise WorkspaceIntegrityError("root6 predecessor commit is missing")
        return _root6_commitment(
            project_id=project_id,
            schema_contract={
                "schema_version": int(connection.execute("PRAGMA user_version").fetchone()[0]),
                "migration_set_digest": _applied_migration_set_digest(connection),
                "schema_object_digest": schema_object_digest(connection),
            },
            project_commit_no=commit_no,
            canonical_authority_digest=canonical_authority_digest,
            predecessor_project_commit_no=None if previous is None else int(previous["commit_no"]),
            predecessor_root_digest=None if previous is None else str(previous["root_digest"]),
            predecessor_transition_head_digest=None if previous is None else previous["transition_head_digest"],
            transition_head_digest=None if current is None else current["transition_head_digest"],
        )
    heads: dict[tuple[IdentityKind, str], tuple[int, str]] = {}
    for kind, (_revision_table, head_table) in _REVISION_TABLES.items():
        for row in connection.execute(
            f"SELECT object_id, revision, payload_digest FROM {head_table}"
        ):
            heads[(kind, str(row["object_id"]))] = (
                int(row["revision"]), str(row["payload_digest"]),
            )
    heads.update(overrides or {})
    current_mission_snapshot = None
    if root_digest_version in {1, 2, 3, 4}:
        current_mission_snapshot = connection.execute(
            "SELECT project_commit_no, bundle_digest, row_digest "
            "FROM mission_bundle_snapshot ORDER BY project_commit_no DESC LIMIT 1"
        ).fetchone()
    if root_digest_version == 3:
        auxiliary_specs = _ROOT3_AUXILIARY_SPECS
    elif root_digest_version in {1, 2, 4}:
        auxiliary_specs = _ROOT4_AUXILIARY_SPECS
    elif root_digest_version == 5:
        auxiliary_specs = _ROOT5_AUXILIARY_SPECS
    else:
        raise WorkspaceIntegrityError("unsupported workspace root digest version")
    auxiliary_rows: list[dict[str, Any]] = []
    for table, spec in auxiliary_specs.items():
        columns_sql, persisted_columns = _root_auxiliary_projection_sql(
            connection,
            table=table,
            spec=spec,
            root_digest_version=root_digest_version,
        )
        order_sql = ", ".join(spec.primary_key)
        where_sql = ""
        if (
            root_digest_version == 3
            and table is AuxiliaryTable.ATTEMPT_REFERENCE
            and "reference_contract_version"
            in {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(attempt_reference)")
            }
        ):
            # Migration 0007 creates one contract-6 identity for a prepared-only
            # binding.  That identity did not exist in root3 and therefore must
            # not be laundered into the historical projection.  Result-backed
            # contract-6 rows and result-only contract-1 rows are exact copies.
            where_sql = (
                " WHERE reference_contract_version = 1 "
                "OR (reference_contract_version = 6 AND result_digest IS NOT NULL)"
            )
        for row in connection.execute(
            f"SELECT {columns_sql} FROM {table.value}{where_sql} ORDER BY {order_sql}"
        ):
            auxiliary_rows.append(
                {
                    "table": table.value,
                    "values": {column: row[column] for column in persisted_columns},
                }
            )
    payload: dict[str, Any] = {
        "project_id": project_id,
        "canonical_authority_digest": canonical_authority_digest,
        "heads": [
            {
                "kind": kind.value,
                "object_id": object_id,
                "revision": revision,
                "payload_digest": payload_digest,
            }
            for (kind, object_id), (revision, payload_digest) in sorted(
                heads.items(), key=lambda item: (item[0][0].value, item[0][1])
            )
        ],
        "auxiliary_rows": auxiliary_rows,
    }
    if root_digest_version in {1, 2, 3, 4}:
        payload["mission_bundle_snapshot"] = (
            {
                "project_commit_no": int(current_mission_snapshot["project_commit_no"]),
                "bundle_digest": str(current_mission_snapshot["bundle_digest"]),
                "row_digest": str(current_mission_snapshot["row_digest"]),
            }
            if current_mission_snapshot is not None
            else None
        )
    if root_digest_version == 2:
        genesis_rows = tuple(
            {
                "operation_id": str(row["operation_id"]),
                "payload_digest": str(row["payload_digest"]),
                "row_digest": str(row["row_digest"]),
            }
            for row in connection.execute(
                "SELECT operation_id, payload_digest, row_digest "
                "FROM card11_activation_record WHERE record_kind = 'genesis' "
                "ORDER BY operation_id"
            )
        )
        payload.update(
            {
                "root_digest_version": 2,
                "operating_mode": operating_mode,
                "card11_genesis_records": list(genesis_rows),
            }
        )
    elif root_digest_version in {3, 4, 5}:
        if operating_mode != "mission_runtime":
            raise WorkspaceIntegrityError(
                "Mission runtime root digest requires mission_runtime mode"
            )
        payload.update(
            {
                "root_digest_version": root_digest_version,
                "operating_mode": operating_mode,
                "execution_contract": (
                    "mission_session_attempt_evidence.v1"
                    if root_digest_version == 3
                    else (
                        "mission_session_attempt_evidence.v2"
                        if root_digest_version == 4
                        else _ROOT5_EXECUTION_CONTRACT
                    )
                ),
            }
        )
        if root_digest_version in {4, 5}:
            payload["schema_contract"] = dict(schema_contract) if schema_contract is not None else {
                "schema_version": int(
                    connection.execute("PRAGMA user_version").fetchone()[0]
                ),
                "migration_set_digest": _applied_migration_set_digest(connection),
                "schema_object_digest": schema_object_digest(connection),
            }
    return _digest(canonical_json_bytes(payload))


@dataclass(frozen=True, slots=True)
class _SchemaV7RootTransition:
    connection_identity: int
    database: Path
    capability: _MigrationCapability = field(repr=False, compare=False)
    execution: _OfflineMigrationExecution = field(repr=False, compare=False)
    project_id: str
    root_identity: str
    source_metadata: tuple[tuple[str, Any], ...]
    source_lifecycle: str
    canonical_authority_json: str
    canonical_authority_digest: str
    source_project_commit: int
    source_root_digest: str
    source_transition_head_digest: str | None
    source_writer_high_watermark: int
    source_journal_count: int
    source_journals: tuple[_ValidatedTransitionJournalRow, ...]
    source_command_count: int
    source_migration_set_digest: str
    source_schema_object_digest: str
    target_migration_set_digest: str
    target_schema_object_digest: str
    writer_epoch: int
    journal_sequence: int
    transition_id: str
    command_id: str
    actor: str
    created_at: str
    retained_heads: tuple[Mapping[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class _ValidatedSchemaV7RootTransition:
    transition_id: str
    command_id: str
    migration_execution_id: str
    migration_attempt_id: str
    writer_epoch: int
    project_commit_no: int
    root_digest: str
    transition_digest: str
    source_project_commit: int
    source_root_digest: str
    source_transition_head_digest: str | None
    canonical_authority_digest: str
    retained_head_root: str = _RETAINED_HEAD_EMPTY_ROOT
    retained_head_count: int = 0


@dataclass(frozen=True, slots=True)
class _SchemaV8RootRefresh:
    connection_identity: int
    database: Path
    capability: _MigrationCapability = field(repr=False, compare=False)
    execution: _OfflineMigrationExecution = field(repr=False, compare=False)
    project_id: str
    root_identity: str
    source_metadata: tuple[tuple[str, Any], ...]
    canonical_authority_digest: str
    source_project_commit: int
    source_root_digest: str
    source_transition_head_digest: str | None
    source_writer_high_watermark: int
    source_journal_count: int
    source_command_count: int
    source_migration_set_digest: str
    source_schema_object_digest: str
    target_migration_set_digest: str
    target_schema_object_digest: str
    writer_epoch: int
    journal_sequence: int
    command_id: str
    actor: str
    created_at: str


def _connection_database_path(connection: sqlite3.Connection) -> Path:
    rows = tuple(connection.execute("PRAGMA database_list"))
    main = tuple(row for row in rows if str(row[1]) == "main")
    if len(main) != 1 or not str(main[0][2]):
        raise WorkspaceIntegrityError(
            "schema transition requires one file-backed database"
        )
    return Path(str(main[0][2])).resolve(strict=True)


def _registered_schema_state(
    connection: sqlite3.Connection,
    *,
    schema_version: int,
) -> tuple[str, str]:
    migrations = tuple(
        item for item in load_migrations() if item.version <= schema_version
    )
    actual = tuple(
        (
            int(row["version"]),
            str(row["name"]),
            str(row["digest_sha256"]),
        )
        for row in connection.execute(
            "SELECT version, name, digest_sha256 FROM schema_migration ORDER BY version"
        )
    )
    expected = tuple(
        (item.version, item.name, item.digest_sha256) for item in migrations
    )
    if actual != expected:
        raise WorkspaceIntegrityError(
            "schema transition migration history differs from package authority"
        )
    actual_schema_object_digest = schema_object_digest(connection)
    if actual_schema_object_digest != _expected_schema_object_digest_for_version(
        schema_version
    ):
        raise WorkspaceIntegrityError(
            "schema transition object contract differs from package authority"
        )
    return migration_set_digest(migrations), actual_schema_object_digest


def _root_transition_pair(source_schema: int, target_schema: int) -> tuple[int, int, int, int]:
    if (source_schema, target_schema) == (6, 7):
        return (6, 7, 3, 4)
    if (source_schema, target_schema) == (9, 10):
        return (9, 10, 5, 6)
    raise WorkspaceIntegrityError("unsupported exact schema/root transition")


def _issue_schema_root_transition(
    connection: sqlite3.Connection,
    *,
    execution: _OfflineMigrationExecution,
    capability: _MigrationCapability,
) -> _SchemaV7RootTransition:
    """Capture one exact registered root-contract source in the upgrade."""

    if type(execution) is not _OfflineMigrationExecution:
        raise TypeError("schema transition requires exact offline execution authority")
    source_schema, target_schema, source_root, target_root = _root_transition_pair(
        execution.source_schema_version, execution.target_schema_version
    )
    if type(capability) is not _MigrationCapability:
        raise TypeError(
            "schema transition requires exact migration capability authority"
        )
    if (
        capability.purpose != "offline_upgrade"
        or not capability.offline_proof
    ):
        raise WorkspaceIntegrityError(
            "schema transition authority is not an exact offline root-contract upgrade"
        )
    if not connection.in_transaction:
        raise WorkspaceIntegrityError(
            "schema transition capture requires the active exclusive transaction"
        )
    if int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 0:
        raise WorkspaceIntegrityError(
            "schema transition capture requires its FK-suspended rebuild transaction"
        )
    database = _connection_database_path(connection)
    if database != capability.database.resolve(strict=True):
        raise WorkspaceIntegrityError(
            "schema transition capability belongs to another database"
        )
    if int(connection.execute("PRAGMA user_version").fetchone()[0]) != source_schema:
        raise WorkspaceIntegrityError(f"schema transition source user_version is not {source_schema}")
    source_migration_digest, source_schema_digest = _registered_schema_state(
        connection,
        schema_version=source_schema,
    )
    metadata = connection.execute(
        "SELECT * FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    if metadata is None:
        raise WorkspaceIntegrityError("schema transition source metadata is absent")
    if (
        int(metadata["schema_version"]) != source_schema
        or str(metadata["operating_mode"]) != "mission_runtime"
        or int(metadata["root_digest_version"]) != source_root
        or metadata["current_writer_epoch"] is not None
        or str(metadata["root_identity"]) != capability.root_identity
        or str(metadata["lifecycle"]) not in {"offline", "quiesced"}
    ):
        raise WorkspaceIntegrityError(
            f"schema transition source is not the exact quiesced schema-{source_schema}/root-{source_root} Store"
        )
    authority_json = str(metadata["canonical_authority_json"])
    loads_strict_json_object(authority_json)
    authority_digest = str(metadata["canonical_authority_digest"])
    if _digest(authority_json.encode("utf-8")) != authority_digest:
        raise WorkspaceIntegrityError(
            "schema transition source canonical authority is corrupt"
        )
    project_id = str(metadata["project_id"])
    source_writers = _validated_writer_epoch_chain(
        connection,
        project_id=project_id,
        current_writer_epoch=None,
    )
    validated_journals = _validated_transition_journal_chain(
        connection,
        project_id=project_id,
    )
    source_root_digest = _workspace_root_digest_for_connection(
        connection,
        project_id=project_id,
        canonical_authority_digest=authority_digest,
        root_digest_version=source_root,
        operating_mode="mission_runtime",
    )
    if source_root_digest != str(metadata["current_root_digest"]):
        raise WorkspaceIntegrityError(f"schema transition source root{source_root} is stale")
    current_commit = int(metadata["current_project_commit"])
    maximum_commit = int(
        connection.execute(
            "SELECT COALESCE(MAX(commit_no), 0) FROM project_commit"
        ).fetchone()[0]
    )
    project_commit_count = int(
        connection.execute("SELECT COUNT(*) FROM project_commit").fetchone()[0]
    )
    writer_high_watermark = len(source_writers)
    command_count = int(
        connection.execute("SELECT COUNT(*) FROM command_result").fetchone()[0]
    )
    if (
        maximum_commit != current_commit
        or project_commit_count != current_commit + 1
        or len(validated_journals) != current_commit
        or command_count != current_commit
    ):
        raise WorkspaceIntegrityError(
            "schema transition source commit, journal, and result chains are not contiguous"
        )
    target_migrations = tuple(item for item in load_migrations() if item.version <= target_schema)
    retained_heads = []
    if target_root == 6:
        # Source verification and this capture share the exclusive migration
        # snapshot. Persist no derived history beyond the one permitted set.
        source_index = _validated_journal_index(
            connection, project_id=project_id, validated_journals=validated_journals,
        )
        _direct_recovery_facts_from_connection(
            connection, project_id=project_id, cut_project_commit=None, journal_index=source_index,
        )
        for kind, (revision_table, head_table) in _REVISION_TABLES.items():
            for head in connection.execute(f"SELECT * FROM {head_table} WHERE project_commit_no = 0"):
                object_id = TypedWorkspaceId(kind, str(head["object_id"]))
                row = connection.execute(
                    f"SELECT * FROM {revision_table} WHERE object_id = ? AND revision = ?",
                    (object_id.value, head["revision"]),
                ).fetchone()
                if row is None or row["payload_digest"] != head["payload_digest"]:
                    raise WorkspaceIntegrityError("migration retained head differs from its revision")
                _require_retained_genesis_revision(connection, object_id, row, journal_index=source_index)
                retained_heads.append(_retained_head_member(
                    f"workspace-root-contract.{execution.execution_id}", object_id, row,
                ))
    transition = _SchemaV7RootTransition(
        connection_identity=id(connection),
        database=database,
        capability=capability,
        execution=execution,
        project_id=project_id,
        root_identity=str(metadata["root_identity"]),
        source_metadata=tuple((key, metadata[key]) for key in metadata.keys()),
        source_lifecycle=str(metadata["lifecycle"]),
        canonical_authority_json=authority_json,
        canonical_authority_digest=authority_digest,
        source_project_commit=current_commit,
        source_root_digest=source_root_digest,
        source_transition_head_digest=(
            str(metadata["transition_head_digest"])
            if metadata["transition_head_digest"] is not None
            else None
        ),
        source_writer_high_watermark=writer_high_watermark,
        source_journal_count=len(validated_journals),
        source_journals=validated_journals,
        source_command_count=command_count,
        source_migration_set_digest=source_migration_digest,
        source_schema_object_digest=source_schema_digest,
        target_migration_set_digest=migration_set_digest(target_migrations),
        target_schema_object_digest=_expected_schema_object_digest_for_version(target_schema),
        writer_epoch=writer_high_watermark + 1,
        journal_sequence=len(validated_journals) + 1,
        transition_id=f"workspace-root-contract.{execution.execution_id}",
        command_id=f"workspace-schema-root-transition.{execution.attempt_id}",
        actor="workspace_schema.offline_migration",
        created_at=execution.completed_at,
        retained_heads=tuple(MappingProxyType(item) for item in retained_heads),
    )
    return transition


def _schema_v7_fault(
    fault_hook: Callable[[str, Mapping[str, Any]], None] | None,
    point: str,
    transition: _SchemaV7RootTransition,
) -> None:
    if fault_hook is not None:
        fault_hook(
            point.replace("schema_v7", f"schema_v{transition.execution.target_schema_version}"),
            {
                "transition_id": transition.transition_id,
                "command_id": transition.command_id,
                "migration_execution_id": transition.execution.execution_id,
                "migration_attempt_id": transition.execution.attempt_id,
            },
        )


def _apply_schema_root_transition(
    connection: sqlite3.Connection,
    *,
    transition: _SchemaV7RootTransition,
    fault_hook: Callable[[str, Mapping[str, Any]], None] | None = None,
) -> _ValidatedSchemaV7RootTransition:
    """Append one exact nonmathematical root-contract transition before commit."""

    if type(transition) is not _SchemaV7RootTransition:
        raise TypeError("schema transition apply requires its exact private capture")
    source_schema, target_schema, source_root, target_root = _root_transition_pair(
        transition.execution.source_schema_version,
        transition.execution.target_schema_version,
    )
    if (
        type(transition.capability) is not _MigrationCapability
        or type(transition.execution) is not _OfflineMigrationExecution
        or id(connection) != transition.connection_identity
        or _connection_database_path(connection) != transition.database
        or transition.capability.database.resolve(strict=True) != transition.database
        or transition.capability.root_identity != transition.root_identity
    ):
        raise WorkspaceIntegrityError(
            "schema transition apply differs from its captured connection authority"
        )
    if (
        not connection.in_transaction
        or int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 0
    ):
        raise WorkspaceIntegrityError(
            "schema transition apply requires its active exclusive rebuild transaction"
        )
    metadata = connection.execute(
        "SELECT * FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    if (
        metadata is None
        or tuple((key, metadata[key]) for key in metadata.keys())
        != transition.source_metadata
        or (
            str(metadata["project_id"]) != transition.project_id
            or str(metadata["root_identity"]) != transition.root_identity
            or str(metadata["lifecycle"]) != transition.source_lifecycle
            or str(metadata["canonical_authority_json"])
            != transition.canonical_authority_json
            or str(metadata["canonical_authority_digest"])
            != transition.canonical_authority_digest
            or int(metadata["schema_version"]) != source_schema
            or str(metadata["operating_mode"]) != "mission_runtime"
            or int(metadata["root_digest_version"]) != source_root
            or int(metadata["current_project_commit"])
            != transition.source_project_commit
            or str(metadata["current_root_digest"]) != transition.source_root_digest
            or metadata["transition_head_digest"]
            != transition.source_transition_head_digest
            or metadata["current_writer_epoch"] is not None
        )
    ):
        raise WorkspaceIntegrityError(
            "schema transition captured source envelope changed during DDL"
        )
    if int(connection.execute("PRAGMA user_version").fetchone()[0]) != target_schema:
        raise WorkspaceIntegrityError(f"schema transition target user_version is not {target_schema}")
    target_migration_digest, target_schema_digest = _registered_schema_state(
        connection,
        schema_version=target_schema,
    )
    if (
        target_migration_digest != transition.target_migration_set_digest
        or target_schema_digest != transition.target_schema_object_digest
    ):
        raise WorkspaceIntegrityError("schema transition target contract changed")
    projected_source_root = _workspace_root_digest_for_connection(
        connection,
        project_id=transition.project_id,
        canonical_authority_digest=transition.canonical_authority_digest,
        root_digest_version=source_root,
        operating_mode="mission_runtime",
        schema_contract=(
            {
                "schema_version": source_schema,
                "migration_set_digest": transition.source_migration_set_digest,
                "schema_object_digest": transition.source_schema_object_digest,
            }
            if source_root == 5 else None
        ),
    )
    if projected_source_root != transition.source_root_digest:
        raise WorkspaceIntegrityError(
            f"schema transition DDL changed the exact historical root{source_root} projection"
        )
    execution_row = connection.execute(
        "SELECT * FROM migration_execution WHERE execution_id = ?",
        (transition.execution.execution_id,),
    ).fetchone()
    expected_execution = {
        "execution_id": transition.execution.execution_id,
        "attempt_id": transition.execution.attempt_id,
        "source_schema_version": transition.execution.source_schema_version,
        "target_schema_version": transition.execution.target_schema_version,
        "verified_backup_manifest_sha256": (
            transition.execution.verified_backup_manifest_sha256
        ),
        "applied_history_sha256": transition.execution.applied_history_sha256,
        "plan_sha256": transition.execution.plan_sha256,
        "started_at": transition.execution.started_at,
        "completed_at": transition.execution.completed_at,
        "status": "applied",
        "canonical_effect": "none",
    }
    if execution_row is None or any(
        execution_row[key] != value for key, value in expected_execution.items()
    ):
        raise WorkspaceIntegrityError(
            "schema transition migration execution is absent or stale"
        )
    post_ddl_journals = transition.source_journals
    post_ddl_writers = _validated_writer_epoch_chain(
        connection,
        project_id=transition.project_id,
        current_writer_epoch=None,
    )
    source_commit_row = connection.execute(
        "SELECT * FROM project_commit WHERE commit_no = ?",
        (transition.source_project_commit,),
    ).fetchone()
    if source_commit_row is None or (
        str(source_commit_row["project_id"]) != transition.project_id
        or str(source_commit_row["root_digest"]) != transition.source_root_digest
        or str(source_commit_row["canonical_authority_digest"])
        != transition.canonical_authority_digest
        or source_commit_row["transition_head_digest"]
        != transition.source_transition_head_digest
    ):
        raise WorkspaceIntegrityError(
            "schema transition source project commit changed during DDL"
        )
    if (
        int(
            connection.execute(
                "SELECT COUNT(*) FROM workspace_root_contract_transition "
                "WHERE target_schema_version = ?", (target_schema,)
            ).fetchone()[0]
        )
        != 0
        or len(post_ddl_writers) != transition.source_writer_high_watermark
        or int(
            connection.execute("SELECT COUNT(*) FROM transition_journal").fetchone()[0]
        )
        != transition.source_journal_count
        or len(post_ddl_journals) != transition.source_journal_count
        or int(connection.execute("SELECT COUNT(*) FROM command_result").fetchone()[0])
        != transition.source_command_count
        or int(
            connection.execute(
                "SELECT COALESCE(MAX(commit_no), 0) FROM project_commit"
            ).fetchone()[0]
        )
        != transition.source_project_commit
        or int(connection.execute("SELECT COUNT(*) FROM project_commit").fetchone()[0])
        != transition.source_project_commit + 1
    ):
        raise WorkspaceIntegrityError(
            "schema transition target already contains unissued Store effects"
        )

    writer_values = {
        "epoch": transition.writer_epoch,
        "project_id": transition.project_id,
        "owner": transition.actor,
        "lifecycle": "quiesced",
        "creation_basis": transition.transition_id,
        "predecessor_epoch": (transition.source_writer_high_watermark or None),
        "takeover_evidence_json": None,
        "created_at": transition.created_at,
        "closed_at": transition.created_at,
    }
    connection.execute(
        "INSERT INTO writer_epoch("
        "epoch, project_id, owner, lifecycle, creation_basis, predecessor_epoch, "
        "takeover_evidence_json, created_at, closed_at, row_digest) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (*writer_values.values(), _writer_digest(writer_values)),
    )
    _schema_v7_fault(fault_hook, "after_schema_v7_writer_epoch", transition)

    transition_values = {
        "transition_id": transition.transition_id,
        "command_id": transition.command_id,
        "writer_epoch": transition.writer_epoch,
        "migration_execution_id": transition.execution.execution_id,
        "migration_attempt_id": transition.execution.attempt_id,
        "plan_sha256": transition.execution.plan_sha256,
        "verified_backup_manifest_sha256": (
            transition.execution.verified_backup_manifest_sha256
        ),
        "source_project_commit": transition.source_project_commit,
        "source_root_digest": transition.source_root_digest,
        "source_transition_head_digest": transition.source_transition_head_digest,
        "canonical_authority_digest": transition.canonical_authority_digest,
        "source_schema_version": source_schema,
        "target_schema_version": target_schema,
        "source_root_digest_version": source_root,
        "target_root_digest_version": target_root,
        "target_migration_set_digest": transition.target_migration_set_digest,
        "target_schema_object_digest": transition.target_schema_object_digest,
        "canonical_effect": "none",
        "created_at": transition.created_at,
    }
    transition_row_digest = _row_digest(
        AuxiliaryTable.WORKSPACE_ROOT_CONTRACT_TRANSITION.value,
        transition_values,
    )
    connection.execute(
        "INSERT INTO workspace_root_contract_transition("
        + ", ".join((*transition_values, "row_digest"))
        + ") VALUES ("
        + ", ".join("?" for _ in range(len(transition_values) + 1))
        + ")",
        (*transition_values.values(), transition_row_digest),
    )
    _schema_v7_fault(fault_hook, "after_schema_v7_transition_row", transition)

    auxiliary_writes = [
        {
            "table": AuxiliaryTable.WORKSPACE_ROOT_CONTRACT_TRANSITION.value,
            "primary_key": {"transition_id": transition.transition_id},
            "row_digest": transition_row_digest,
        }
    ]
    auxiliary_payload = canonical_payload(auxiliary_writes)
    evidence_payload = canonical_payload([])
    authorization = {
        "authority_kind": "offline_schema_root_transition",
        "migration_execution_id": transition.execution.execution_id,
        "migration_attempt_id": transition.execution.attempt_id,
        "plan_sha256": transition.execution.plan_sha256,
        "migration_started_at": transition.execution.started_at,
        "applied_history_sha256": transition.execution.applied_history_sha256,
        "source_migration_set_digest": transition.source_migration_set_digest,
        "source_schema_object_digest": transition.source_schema_object_digest,
        "verified_backup_manifest_sha256": transition.execution.verified_backup_manifest_sha256,
        "source_root_digest": transition.source_root_digest,
        "target_migration_set_digest": transition.target_migration_set_digest,
        "target_schema_object_digest": transition.target_schema_object_digest,
    }
    if target_root == 6:
        retained_root, retained_rows = _retained_head_set(transition.project_id, transition.retained_heads)
        if connection.execute("SELECT 1 FROM workspace_root_transition_retained_head LIMIT 1").fetchone():
            raise WorkspaceIntegrityError("migration retained-head projection is already populated")
        for binding in retained_rows:
            connection.execute(
                "INSERT INTO workspace_root_transition_retained_head ("
                + ", ".join(binding) + ") VALUES (" + ", ".join("?" for _ in binding) + ")",
                tuple(binding.values()),
            )
        authorization.update(retained_head_root=retained_root, retained_head_count=len(retained_rows))
    authorization_payload = canonical_payload(authorization)
    request_digest = _digest(
        canonical_json_bytes(
            {
                "command_kind": "workspace_schema_root_transition",
                "transition": transition_values,
            }
        )
    )
    commit_no = transition.source_project_commit + 1
    journal_body = {
        "sequence_no": transition.journal_sequence,
        "project_id": transition.project_id,
        "project_commit_no": commit_no,
        "command_id": transition.command_id,
        "command_kind": "workspace_schema_root_transition",
        "request_digest": request_digest,
        "actor": transition.actor,
        "writer_epoch": transition.writer_epoch,
        "changed_heads": [],
        "auxiliary_writes_digest": auxiliary_payload.sha256,
        "evidence_head_advances_digest": evidence_payload.sha256,
        "authorization_digest": authorization_payload.sha256,
        "canonical_effect": "none",
        "predecessor_digest": transition.source_transition_head_digest,
        "created_at": transition.created_at,
    }
    if target_root == 6:
        journal_body["changed_head_rows_digest"] = _digest(canonical_json_bytes([]))
    journal_digest = _digest(canonical_json_bytes(journal_body))
    connection.execute(
        "INSERT INTO project_commit("
        "commit_no, project_id, root_digest, canonical_authority_digest, "
        "transition_head_digest, command_id, created_by, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            commit_no,
            transition.project_id,
            "0" * 64,
            transition.canonical_authority_digest,
            journal_digest,
            transition.command_id,
            transition.actor,
            transition.created_at,
        ),
    )
    _schema_v7_fault(fault_hook, "after_schema_v7_commit_placeholder", transition)
    connection.execute(
        "INSERT INTO transition_journal("
        "sequence_no, project_id, project_commit_no, command_id, command_kind, "
        "request_digest, actor, writer_epoch, changed_heads_json, "
        "auxiliary_writes_json, auxiliary_writes_digest, "
        "evidence_head_advances_json, evidence_head_advances_digest, "
        "authorization_json, canonical_effect, predecessor_digest, created_at, "
        + ("changed_head_rows_json, " if target_root == 6 else "")
        + "digest_sha256) VALUES ("
        + ", ".join("?" for _ in range(19 if target_root == 6 else 18)) + ")",
        (
            transition.journal_sequence,
            transition.project_id,
            commit_no,
            transition.command_id,
            "workspace_schema_root_transition",
            request_digest,
            transition.actor,
            transition.writer_epoch,
            "[]",
            auxiliary_payload.text,
            auxiliary_payload.sha256,
            evidence_payload.text,
            evidence_payload.sha256,
            authorization_payload.text,
            "none",
            transition.source_transition_head_digest,
            transition.created_at,
            *(("[]",) if target_root == 6 else ()),
            journal_digest,
        ),
    )
    _schema_v7_fault(fault_hook, "after_schema_v7_journal", transition)
    root_digest = (
        _root6_commitment(
            project_id=transition.project_id,
            schema_contract={
                "schema_version": target_schema,
                "migration_set_digest": transition.target_migration_set_digest,
                "schema_object_digest": transition.target_schema_object_digest,
            },
            project_commit_no=commit_no,
            canonical_authority_digest=transition.canonical_authority_digest,
            predecessor_project_commit_no=transition.source_project_commit,
            predecessor_root_digest=transition.source_root_digest,
            predecessor_transition_head_digest=transition.source_transition_head_digest,
            transition_head_digest=journal_digest,
        )
        if target_root == 6 else
        _workspace_root_digest_for_connection(
            connection,
            project_id=transition.project_id,
            canonical_authority_digest=transition.canonical_authority_digest,
            root_digest_version=target_root,
            operating_mode="mission_runtime",
        )
    )
    connection.execute(
        "UPDATE project_commit SET root_digest = ? WHERE commit_no = ?",
        (root_digest, commit_no),
    )
    if int(connection.execute("SELECT changes()").fetchone()[0]) != 1:
        raise WorkspaceIntegrityError("schema transition commit placeholder changed")
    _schema_v7_fault(fault_hook, "after_schema_v7_root_computed", transition)
    result_payload = canonical_payload(
        {
            "result": f"schema{target_schema}_root{target_root}_applied",
            "project_commit": commit_no,
            "root_digest": root_digest,
            "transition_digest": journal_digest,
            "changed_heads": [],
            "auxiliary_writes_digest": auxiliary_payload.sha256,
            "evidence_head_advances_digest": evidence_payload.sha256,
            "auxiliary_write_count": 1,
            "canonical_effect": "none",
        }
    )
    connection.execute(
        "INSERT INTO command_result("
        "command_id, actor, request_digest, writer_epoch, result_digest, "
        "result_json, project_commit_no, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            transition.command_id,
            transition.actor,
            request_digest,
            transition.writer_epoch,
            result_payload.sha256,
            result_payload.text,
            commit_no,
            transition.created_at,
        ),
    )
    _schema_v7_fault(fault_hook, "after_schema_v7_command_result", transition)
    connection.execute(
        "UPDATE workspace_metadata SET application_version = ?, schema_version = ?, "
        "current_project_commit = ?, current_root_digest = ?, "
        "transition_head_digest = ?, root_digest_version = ?, updated_at = ? "
        "WHERE singleton = 1",
        (
            APPLICATION_VERSION,
            target_schema,
            commit_no,
            root_digest,
            journal_digest,
            target_root,
            transition.created_at,
        ),
    )
    if int(connection.execute("SELECT changes()").fetchone()[0]) != 1:
        raise WorkspaceIntegrityError("schema transition metadata envelope changed")
    _schema_v7_fault(fault_hook, "after_schema_v7_metadata", transition)
    return _validated_schema_root_transition(
        connection,
        execution=transition.execution,
        target_schema_version=target_schema,
        validated_journals=transition.source_journals + (
            _validated_transition_journal_row(
                connection.execute(
                    "SELECT * FROM transition_journal WHERE sequence_no = ?",
                    (transition.journal_sequence,),
                ).fetchone(),
                project_id=transition.project_id,
                expected_sequence=transition.journal_sequence,
                predecessor_digest=transition.source_transition_head_digest,
            ),
        ),
    )


def _validated_schema_root_transition(
    connection: sqlite3.Connection,
    *,
    execution: _OfflineMigrationExecution | None = None,
    target_schema_version: int,
    validated_journals: tuple[_ValidatedTransitionJournalRow, ...] | None = None,
) -> _ValidatedSchemaV7RootTransition:
    """Validate one exact root-contract transition and its journal origin."""

    source_schema, target_schema, source_root, target_root = _root_transition_pair(
        {7: 6, 10: 9}.get(target_schema_version, -1), target_schema_version
    )

    if execution is not None and type(execution) is not _OfflineMigrationExecution:
        raise TypeError(
            "schema transition validation requires exact execution authority"
        )
    metadata = connection.execute(
        "SELECT * FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    rows = tuple(connection.execute(
        "SELECT * FROM workspace_root_contract_transition WHERE target_schema_version = ?",
        (target_schema,),
    ))
    if metadata is None or len(rows) != 1:
        raise WorkspaceIntegrityError(
            f"schema{target_schema}/root{target_root} requires one root-contract transition"
        )
    row = rows[0]
    spec = _AUXILIARY_SPECS[AuxiliaryTable.WORKSPACE_ROOT_CONTRACT_TRANSITION]
    values = {column: row[column] for column in spec.columns}
    current_authority_json = str(metadata["canonical_authority_json"])
    try:
        loads_strict_json_object(current_authority_json)
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise WorkspaceIntegrityError(
            f"schema{target_schema}/root{target_root} current canonical authority is not strict JSON"
        ) from exc
    current_schema_version = int(metadata["schema_version"])
    current_root_version = int(metadata["root_digest_version"])
    current_user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    historical_under_root5 = (
        (current_schema_version, current_root_version) in {(9, 5), (10, 6)}
        and current_user_version == current_schema_version
        and target_schema == 7
    )
    current_legacy_root4 = (
        ((target_schema == 7 and current_schema_version in {7, 8} and current_root_version == 4)
         or (target_schema == 10 and current_schema_version == 10 and current_root_version == 6))
        and current_user_version == current_schema_version
    )
    if (
        str(row["row_digest"])
        != _row_digest(AuxiliaryTable.WORKSPACE_ROOT_CONTRACT_TRANSITION.value, values)
        or not (current_legacy_root4 or historical_under_root5)
        or str(metadata["application_version"])
        not in {
            LEGACY_MISSION_RUNTIME_APPLICATION_VERSION,
            APPLICATION_VERSION,
        }
        or str(metadata["operating_mode"]) != "mission_runtime"
        or _digest(current_authority_json.encode("utf-8"))
        != str(metadata["canonical_authority_digest"])
        or int(row["source_schema_version"]) != source_schema
        or int(row["target_schema_version"]) != target_schema
        or int(row["source_root_digest_version"]) != source_root
        or int(row["target_root_digest_version"]) != target_root
        or str(row["canonical_effect"]) != "none"
        or str(row["transition_id"])
        != f"workspace-root-contract.{row['migration_execution_id']}"
        or str(row["command_id"])
        != f"workspace-schema-root-transition.{row['migration_attempt_id']}"
        or str(row["target_migration_set_digest"])
        != migration_set_digest(
            tuple(item for item in load_migrations() if item.version <= target_schema)
        )
        or str(row["target_schema_object_digest"])
        != _expected_schema_object_digest_for_version(target_schema)
    ):
        raise WorkspaceIntegrityError(f"schema{target_schema}/root{target_root} transition row is stale")
    migration = connection.execute(
        "SELECT * FROM migration_execution WHERE execution_id = ? AND attempt_id = ?",
        (row["migration_execution_id"], row["migration_attempt_id"]),
    ).fetchone()
    if migration is None or (
        int(migration["source_schema_version"]) != source_schema
        or int(migration["target_schema_version"]) != target_schema
        or str(migration["plan_sha256"]) != str(row["plan_sha256"])
        or str(migration["verified_backup_manifest_sha256"])
        != str(row["verified_backup_manifest_sha256"])
        or str(migration["completed_at"]) != str(row["created_at"])
        or str(migration["status"]) != "applied"
        or str(migration["canonical_effect"]) != "none"
    ):
        raise WorkspaceIntegrityError(f"schema{target_schema}/root{target_root} migration witness is stale")
    source_history = tuple(
        connection.execute(
            "SELECT version, name, digest_sha256, applied_at FROM schema_migration "
            "WHERE version <= ? ORDER BY version", (source_schema,)
        )
    )
    expected_source_history_sha256 = _digest(
        canonical_json_bytes(
            [
                {
                    "version": int(history["version"]),
                    "name": str(history["name"]),
                    "digest_sha256": str(history["digest_sha256"]),
                    "applied_at": str(history["applied_at"]),
                }
                for history in source_history
            ]
        )
    )
    if (
        tuple(int(history["version"]) for history in source_history)
        != tuple(range(1, source_schema + 1))
        or str(migration["applied_history_sha256"]) != expected_source_history_sha256
    ):
        raise WorkspaceIntegrityError(f"schema{target_schema}/root{target_root} source migration history is stale")
    target_history = tuple(
        connection.execute(
            "SELECT version, name, digest_sha256, applied_at FROM schema_migration "
            "WHERE version = ?", (target_schema,)
        )
    )
    registered_target = load_migrations()[target_schema - 1]
    if (
        len(target_history) != 1
        or int(target_history[0]["version"]) != target_schema
        or str(target_history[0]["name"]) != registered_target.name
        or str(target_history[0]["digest_sha256"]) != registered_target.digest_sha256
        or str(target_history[0]["applied_at"]) != str(row["created_at"])
        or str(target_history[0]["applied_at"]) != str(migration["completed_at"])
    ):
        raise WorkspaceIntegrityError(f"schema{target_schema}/root{target_root} target migration history is stale")
    if execution is not None and any(
        migration[key] != value
        for key, value in {
            "execution_id": execution.execution_id,
            "attempt_id": execution.attempt_id,
            "source_schema_version": execution.source_schema_version,
            "target_schema_version": execution.target_schema_version,
            "verified_backup_manifest_sha256": execution.verified_backup_manifest_sha256,
            "applied_history_sha256": execution.applied_history_sha256,
            "plan_sha256": execution.plan_sha256,
            "started_at": execution.started_at,
            "completed_at": execution.completed_at,
        }.items()
    ):
        raise WorkspaceIntegrityError(f"schema{target_schema}/root{target_root} differs from its live execution")
    writer = connection.execute(
        "SELECT * FROM writer_epoch WHERE epoch = ?", (row["writer_epoch"],)
    ).fetchone()
    if writer is None:
        raise WorkspaceIntegrityError(f"schema{target_schema}/root{target_root} migration writer is absent")
    writer_values = {column: writer[column] for column in _WRITER_DIGEST_COLUMNS}
    writer_epoch = int(row["writer_epoch"])
    expected_writer_predecessor = writer_epoch - 1 if writer_epoch > 1 else None
    if (
        str(writer["project_id"]) != str(metadata["project_id"])
        or str(writer["owner"]) != "workspace_schema.offline_migration"
        or str(writer["lifecycle"]) != "quiesced"
        or str(writer["creation_basis"]) != str(row["transition_id"])
        or writer["predecessor_epoch"] != expected_writer_predecessor
        or writer["takeover_evidence_json"] is not None
        or str(writer["created_at"]) != str(row["created_at"])
        or str(writer["closed_at"]) != str(row["created_at"])
        or str(writer["row_digest"]) != _writer_digest(writer_values)
    ):
        raise WorkspaceIntegrityError(f"schema{target_schema}/root{target_root} migration writer is stale")

    source_commit_no = int(row["source_project_commit"])
    transition_commit_no = source_commit_no + 1
    source_commit = connection.execute(
        "SELECT * FROM project_commit WHERE commit_no = ?",
        (source_commit_no,),
    ).fetchone()
    transition_commit = connection.execute(
        "SELECT * FROM project_commit WHERE commit_no = ?",
        (transition_commit_no,),
    ).fetchone()
    if (
        source_commit is None
        or transition_commit is None
        or (
            str(source_commit["project_id"]) != str(metadata["project_id"])
            or str(source_commit["root_digest"]) != str(row["source_root_digest"])
            or str(source_commit["canonical_authority_digest"])
            != str(row["canonical_authority_digest"])
            or source_commit["transition_head_digest"]
            != row["source_transition_head_digest"]
            or str(transition_commit["project_id"]) != str(metadata["project_id"])
            or re.fullmatch(r"[0-9a-f]{64}", str(transition_commit["root_digest"]))
            is None
            or str(transition_commit["canonical_authority_digest"])
            != str(row["canonical_authority_digest"])
            or str(transition_commit["command_id"]) != str(row["command_id"])
            or str(transition_commit["created_by"])
            != "workspace_schema.offline_migration"
            or str(transition_commit["created_at"]) != str(row["created_at"])
        )
    ):
        raise WorkspaceIntegrityError(
            f"schema{target_schema}/root{target_root} source or transition project commit is stale"
        )

    if validated_journals is None:
        if target_root == 6 and execution is None:
            selected = _validated_commit_envelope(
                connection, project_id=str(metadata["project_id"]), commit_no=transition_commit_no,
            )
            validated_journals = () if selected is None else (selected,)
        else:
            validated_journals = _validated_transition_journal_chain(
                connection, project_id=str(metadata["project_id"]),
            )
    transition_journals = tuple(
        item
        for item in validated_journals
        if int(item.row["sequence_no"]) == transition_commit_no
        and str(item.row["command_id"]) == str(row["command_id"])
    )
    if len(transition_journals) != 1:
        raise WorkspaceIntegrityError(
            f"schema{target_schema}/root{target_root} transition journal identity is absent or ambiguous"
        )
    validated_journal = transition_journals[0]
    journal = validated_journal.row
    expected_auxiliary_writes = [
        {
            "table": AuxiliaryTable.WORKSPACE_ROOT_CONTRACT_TRANSITION.value,
            "primary_key": {"transition_id": str(row["transition_id"])},
            "row_digest": str(row["row_digest"]),
        }
    ]
    registered_source_migrations = tuple(
        item for item in load_migrations() if item.version <= source_schema
    )
    expected_authorization = {
        "authority_kind": "offline_schema_root_transition",
        "migration_execution_id": str(row["migration_execution_id"]),
        "migration_attempt_id": str(row["migration_attempt_id"]),
        "plan_sha256": str(row["plan_sha256"]),
        "migration_started_at": str(migration["started_at"]),
        "applied_history_sha256": str(migration["applied_history_sha256"]),
        "source_migration_set_digest": migration_set_digest(
            registered_source_migrations
        ),
        "source_schema_object_digest": _expected_schema_object_digest_for_version(source_schema),
        "verified_backup_manifest_sha256": str(row["verified_backup_manifest_sha256"]),
        "source_root_digest": str(row["source_root_digest"]),
        "target_migration_set_digest": str(row["target_migration_set_digest"]),
        "target_schema_object_digest": str(row["target_schema_object_digest"]),
    }
    retained_root, retained_count = _RETAINED_HEAD_EMPTY_ROOT, 0
    if target_root == 6:
        authorization = loads_strict_json_object(str(journal["authorization_json"]))
        retained_root = authorization.get("retained_head_root")
        retained_count = authorization.get("retained_head_count")
        if (not isinstance(retained_root, str)
            or re.fullmatch(r"[0-9a-f]{64}", retained_root) is None
            or type(retained_count) is not int or not 0 <= retained_count <= 2**63 - 1
            or (retained_count == 0 and retained_root != _RETAINED_HEAD_EMPTY_ROOT)):
            raise WorkspaceIntegrityError("schema10 retained-head set commitment is invalid")
        expected_authorization.update(retained_head_root=retained_root, retained_head_count=retained_count)
    request_digest = _digest(
        canonical_json_bytes(
            {
                "command_kind": "workspace_schema_root_transition",
                "transition": values,
            }
        )
    )
    auxiliary_payload = canonical_payload(expected_auxiliary_writes)
    evidence_payload = canonical_payload([])
    authorization_payload = canonical_payload(expected_authorization)
    expected_journal_body = {
        "sequence_no": transition_commit_no,
        "project_id": str(metadata["project_id"]),
        "project_commit_no": transition_commit_no,
        "command_id": str(row["command_id"]),
        "command_kind": "workspace_schema_root_transition",
        "request_digest": request_digest,
        "actor": "workspace_schema.offline_migration",
        "writer_epoch": writer_epoch,
        "changed_heads": [],
        "auxiliary_writes_digest": auxiliary_payload.sha256,
        "evidence_head_advances_digest": evidence_payload.sha256,
        "authorization_digest": authorization_payload.sha256,
        "canonical_effect": "none",
        "predecessor_digest": row["source_transition_head_digest"],
        "created_at": str(row["created_at"]),
    }
    if target_root == 6:
        expected_journal_body["changed_head_rows_digest"] = _digest(canonical_json_bytes([]))
        if journal["changed_head_rows_json"] != "[]":
            raise WorkspaceIntegrityError("schema10/root6 migration typed-row delta is not empty")
    journal_digest = _digest(canonical_json_bytes(expected_journal_body))
    if (
        int(journal["project_commit_no"]) != transition_commit_no
        or str(journal["project_id"]) != str(metadata["project_id"])
        or str(journal["command_kind"]) != "workspace_schema_root_transition"
        or str(journal["request_digest"]) != request_digest
        or str(journal["actor"]) != "workspace_schema.offline_migration"
        or int(journal["writer_epoch"]) != writer_epoch
        or tuple(validated_journal.changed_heads) != ()
        or tuple(validated_journal.auxiliary_writes) != tuple(expected_auxiliary_writes)
        or tuple(validated_journal.evidence_head_advances) != ()
        or str(journal["authorization_json"]) != authorization_payload.text
        or str(journal["canonical_effect"]) != "none"
        or journal["predecessor_digest"] != row["source_transition_head_digest"]
        or str(journal["created_at"]) != str(row["created_at"])
        or str(journal["digest_sha256"]) != journal_digest
        or str(transition_commit["transition_head_digest"]) != journal_digest
    ):
        raise WorkspaceIntegrityError(
            f"schema{target_schema}/root{target_root} transition journal dependencies are stale"
        )

    result = connection.execute(
        "SELECT * FROM command_result WHERE command_id = ?",
        (row["command_id"],),
    ).fetchone()
    expected_result = canonical_payload(
        {
            "result": f"schema{target_schema}_root{target_root}_applied",
            "project_commit": transition_commit_no,
            "root_digest": str(transition_commit["root_digest"]),
            "transition_digest": journal_digest,
            "changed_heads": [],
            "auxiliary_writes_digest": auxiliary_payload.sha256,
            "evidence_head_advances_digest": evidence_payload.sha256,
            "auxiliary_write_count": 1,
            "canonical_effect": "none",
        }
    )
    if result is None or (
        str(result["actor"]) != "workspace_schema.offline_migration"
        or str(result["request_digest"]) != request_digest
        or int(result["writer_epoch"]) != writer_epoch
        or str(result["result_digest"]) != expected_result.sha256
        or str(result["result_json"]) != expected_result.text
        or int(result["project_commit_no"]) != transition_commit_no
        or str(result["created_at"]) != str(row["created_at"])
    ):
        raise WorkspaceIntegrityError(
            f"schema{target_schema}/root{target_root} transition command result is stale"
        )

    current_project_commit = int(metadata["current_project_commit"])
    if current_legacy_root4 and target_root == 4:
        expected_root = _workspace_root_digest_for_connection(
            connection,
            project_id=str(metadata["project_id"]),
            canonical_authority_digest=str(metadata["canonical_authority_digest"]),
            root_digest_version=4,
            operating_mode="mission_runtime",
        )
        if (
            expected_root != str(metadata["current_root_digest"])
            or current_project_commit < transition_commit_no
            or (
                current_project_commit == transition_commit_no
                and str(transition_commit["root_digest"])
                != str(metadata["current_root_digest"])
            )
        ):
            raise WorkspaceIntegrityError(f"schema{target_schema}/root{target_root} current root is stale")
    elif target_root == 6:
        expected_transition_root = _root6_commitment(
            project_id=str(metadata["project_id"]),
            schema_contract={
                "schema_version": target_schema,
                "migration_set_digest": str(row["target_migration_set_digest"]),
                "schema_object_digest": str(row["target_schema_object_digest"]),
            },
            project_commit_no=transition_commit_no,
            canonical_authority_digest=str(row["canonical_authority_digest"]),
            predecessor_project_commit_no=source_commit_no,
            predecessor_root_digest=str(row["source_root_digest"]),
            predecessor_transition_head_digest=row["source_transition_head_digest"],
            transition_head_digest=journal_digest,
        )
        if (str(transition_commit["root_digest"]) != expected_transition_root
            or current_project_commit < transition_commit_no
            or (current_project_commit == transition_commit_no
                and str(metadata["current_root_digest"]) != expected_transition_root)):
            raise WorkspaceIntegrityError("schema10/root6 transition root is stale")
    elif current_project_commit <= transition_commit_no:
        raise WorkspaceIntegrityError(
            f"schema{target_schema}/root{target_root} provenance was not superseded by the root5 transition"
        )
    validated_transition = _ValidatedSchemaV7RootTransition(
        transition_id=str(row["transition_id"]),
        command_id=str(row["command_id"]),
        migration_execution_id=str(row["migration_execution_id"]),
        migration_attempt_id=str(row["migration_attempt_id"]),
        writer_epoch=writer_epoch,
        project_commit_no=transition_commit_no,
        root_digest=str(transition_commit["root_digest"]),
        transition_digest=journal_digest,
        source_project_commit=int(row["source_project_commit"]),
        source_root_digest=str(row["source_root_digest"]),
        source_transition_head_digest=(
            str(row["source_transition_head_digest"])
            if row["source_transition_head_digest"] is not None
            else None
        ),
        canonical_authority_digest=str(row["canonical_authority_digest"]),
        retained_head_root=retained_root,
        retained_head_count=retained_count,
    )
    if target_root == 6 and execution is not None:
        # Issuance/reconciliation is a full migration boundary. A self-consistent
        # subset commitment must fail here, before an exact migrated image can
        # be accepted. Ordinary selected reads never enter this branch.
        index = _validated_journal_index(
            connection, project_id=str(metadata["project_id"]), validated_journals=validated_journals,
        )
        facts = _direct_recovery_facts_from_connection(
            connection, project_id=index.project_id, cut_project_commit=None, journal_index=index,
        )
        _validate_root6_retained_auxiliary_rows(
            connection, journal_index=index, recovery_facts=facts,
            source_commit_no=source_commit_no,
            root5_cutover_project_commit=_root5_auxiliary_cutover_project_commit(index.journals),
        )
    return validated_transition


def _issue_schema_v7_root_transition(
    connection: sqlite3.Connection, *, execution: _OfflineMigrationExecution,
    capability: _MigrationCapability,
) -> _SchemaV7RootTransition:
    if (execution.source_schema_version, execution.target_schema_version) != (6, 7):
        raise WorkspaceIntegrityError("schema7 transition requires the exact 6-to-7 execution")
    return _issue_schema_root_transition(connection, execution=execution, capability=capability)


def _apply_schema_v7_root_transition(
    connection: sqlite3.Connection, *, transition: _SchemaV7RootTransition,
    fault_hook: Callable[[str, Mapping[str, Any]], None] | None = None,
) -> _ValidatedSchemaV7RootTransition:
    if transition.execution.target_schema_version != 7:
        raise WorkspaceIntegrityError("schema7 transition capture differs")
    return _apply_schema_root_transition(connection, transition=transition, fault_hook=fault_hook)


def _validated_schema_v7_root_transition(
    connection: sqlite3.Connection, *, execution: _OfflineMigrationExecution | None = None,
    validated_journals: tuple[_ValidatedTransitionJournalRow, ...] | None = None,
) -> _ValidatedSchemaV7RootTransition:
    return _validated_schema_root_transition(
        connection, execution=execution, target_schema_version=7,
        validated_journals=validated_journals,
    )


def _issue_schema_v10_root_transition(
    connection: sqlite3.Connection, *, execution: _OfflineMigrationExecution,
    capability: _MigrationCapability,
) -> _SchemaV7RootTransition:
    if (execution.source_schema_version, execution.target_schema_version) != (9, 10):
        raise WorkspaceIntegrityError("schema10 transition requires the exact 9-to-10 execution")
    return _issue_schema_root_transition(connection, execution=execution, capability=capability)


def _apply_schema_v10_root_transition(
    connection: sqlite3.Connection, *, transition: _SchemaV7RootTransition,
    fault_hook: Callable[[str, Mapping[str, Any]], None] | None = None,
) -> _ValidatedSchemaV7RootTransition:
    if transition.execution.target_schema_version != 10:
        raise WorkspaceIntegrityError("schema10 transition capture differs")
    return _apply_schema_root_transition(connection, transition=transition, fault_hook=fault_hook)


def _validated_schema_v10_root_transition(
    connection: sqlite3.Connection, *, execution: _OfflineMigrationExecution | None = None,
    validated_journals: tuple[_ValidatedTransitionJournalRow, ...] | None = None,
) -> _ValidatedSchemaV7RootTransition:
    return _validated_schema_root_transition(
        connection, execution=execution, target_schema_version=10,
        validated_journals=validated_journals,
    )


def _issue_schema_v8_root_refresh(
    connection: sqlite3.Connection,
    *,
    execution: _OfflineMigrationExecution,
    capability: _MigrationCapability,
) -> _SchemaV8RootRefresh:
    """Capture one exact quiesced schema-7/root-4 source before v8 DDL."""

    if (
        type(execution) is not _OfflineMigrationExecution
        or type(capability) is not _MigrationCapability
        or execution.source_schema_version != 7
        or execution.target_schema_version != 8
        or capability.purpose != "offline_upgrade"
        or not capability.offline_proof
        or not connection.in_transaction
        or int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 0
    ):
        raise WorkspaceIntegrityError(
            "schema8 root refresh lacks exact offline 7-to-8 authority"
        )
    database = _connection_database_path(connection)
    if database != capability.database.resolve(strict=True):
        raise WorkspaceIntegrityError("schema8 root refresh database differs")
    metadata = connection.execute(
        "SELECT * FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    if metadata is None or (
        int(connection.execute("PRAGMA user_version").fetchone()[0]) != 7
        or int(metadata["schema_version"]) != 7
        or str(metadata["operating_mode"]) != "mission_runtime"
        or int(metadata["root_digest_version"]) != 4
        or metadata["current_writer_epoch"] is not None
        or str(metadata["lifecycle"]) not in {"offline", "quiesced"}
        or str(metadata["root_identity"]) != capability.root_identity
    ):
        raise WorkspaceIntegrityError(
            "schema8 root refresh source is not quiesced schema7/root4"
        )
    _validated_schema_v7_root_transition(connection)
    project_id = str(metadata["project_id"])
    authority_digest = str(metadata["canonical_authority_digest"])
    source_migration_digest, source_schema_digest = _registered_schema_state(
        connection,
        schema_version=7,
    )
    source_root = _workspace_root_digest_for_connection(
        connection,
        project_id=project_id,
        canonical_authority_digest=authority_digest,
        root_digest_version=4,
        operating_mode="mission_runtime",
    )
    if source_root != str(metadata["current_root_digest"]):
        raise WorkspaceIntegrityError("schema8 root refresh source root is stale")
    writers = _validated_writer_epoch_chain(
        connection,
        project_id=project_id,
        current_writer_epoch=None,
    )
    journals = _validated_transition_journal_chain(
        connection,
        project_id=project_id,
    )
    current_commit = int(metadata["current_project_commit"])
    command_count = int(
        connection.execute("SELECT COUNT(*) FROM command_result").fetchone()[0]
    )
    if len(journals) != current_commit or command_count != current_commit:
        raise WorkspaceIntegrityError("schema8 source command chain is not contiguous")
    target_migrations = tuple(item for item in load_migrations() if item.version <= 8)
    return _SchemaV8RootRefresh(
        connection_identity=id(connection),
        database=database,
        capability=capability,
        execution=execution,
        project_id=project_id,
        root_identity=str(metadata["root_identity"]),
        source_metadata=tuple((key, metadata[key]) for key in metadata.keys()),
        canonical_authority_digest=authority_digest,
        source_project_commit=current_commit,
        source_root_digest=source_root,
        source_transition_head_digest=(
            str(metadata["transition_head_digest"])
            if metadata["transition_head_digest"] is not None
            else None
        ),
        source_writer_high_watermark=len(writers),
        source_journal_count=len(journals),
        source_command_count=command_count,
        source_migration_set_digest=source_migration_digest,
        source_schema_object_digest=source_schema_digest,
        target_migration_set_digest=migration_set_digest(target_migrations),
        target_schema_object_digest=_expected_schema_object_digest_for_version(8),
        writer_epoch=len(writers) + 1,
        journal_sequence=len(journals) + 1,
        command_id=f"workspace-schema-root-refresh.{execution.attempt_id}",
        actor="workspace_schema.offline_migration",
        created_at=execution.completed_at,
    )


def _schema_v8_authorization(refresh: _SchemaV8RootRefresh) -> dict[str, Any]:
    return {
        "authority_kind": "offline_schema_root_refresh",
        "migration_execution_id": refresh.execution.execution_id,
        "migration_attempt_id": refresh.execution.attempt_id,
        "plan_sha256": refresh.execution.plan_sha256,
        "migration_started_at": refresh.execution.started_at,
        "applied_history_sha256": refresh.execution.applied_history_sha256,
        "source_migration_set_digest": refresh.source_migration_set_digest,
        "source_schema_object_digest": refresh.source_schema_object_digest,
        "verified_backup_manifest_sha256": (
            refresh.execution.verified_backup_manifest_sha256
        ),
        "source_root_digest": refresh.source_root_digest,
        "target_migration_set_digest": refresh.target_migration_set_digest,
        "target_schema_object_digest": refresh.target_schema_object_digest,
    }


def _apply_schema_v8_root_refresh(
    connection: sqlite3.Connection,
    *,
    refresh: _SchemaV8RootRefresh,
    fault_hook: Callable[[str, Mapping[str, Any]], None] | None = None,
) -> None:
    """Append the nonsemantic root4 refresh required by schema-contract v8."""

    metadata = connection.execute(
        "SELECT * FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    if (
        type(refresh) is not _SchemaV8RootRefresh
        or id(connection) != refresh.connection_identity
        or _connection_database_path(connection) != refresh.database
        or not connection.in_transaction
        or int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 0
        or metadata is None
        or tuple((key, metadata[key]) for key in metadata.keys())
        != refresh.source_metadata
        or int(connection.execute("PRAGMA user_version").fetchone()[0]) != 8
    ):
        raise WorkspaceIntegrityError("schema8 root refresh capture changed")
    target_migration_digest, target_schema_digest = _registered_schema_state(
        connection,
        schema_version=8,
    )
    if (
        target_migration_digest != refresh.target_migration_set_digest
        or target_schema_digest != refresh.target_schema_object_digest
    ):
        raise WorkspaceIntegrityError("schema8 target contract changed")
    execution_row = connection.execute(
        "SELECT * FROM migration_execution WHERE execution_id = ?",
        (refresh.execution.execution_id,),
    ).fetchone()
    if execution_row is None or any(
        execution_row[key] != value
        for key, value in {
            "attempt_id": refresh.execution.attempt_id,
            "source_schema_version": 7,
            "target_schema_version": 8,
            "plan_sha256": refresh.execution.plan_sha256,
            "status": "applied",
            "canonical_effect": "none",
        }.items()
    ):
        raise WorkspaceIntegrityError("schema8 migration execution is absent or stale")

    writer_values = {
        "epoch": refresh.writer_epoch,
        "project_id": refresh.project_id,
        "owner": refresh.actor,
        "lifecycle": "quiesced",
        "creation_basis": refresh.command_id,
        "predecessor_epoch": refresh.source_writer_high_watermark or None,
        "takeover_evidence_json": None,
        "created_at": refresh.created_at,
        "closed_at": refresh.created_at,
    }
    connection.execute(
        "INSERT INTO writer_epoch(epoch, project_id, owner, lifecycle, "
        "creation_basis, predecessor_epoch, takeover_evidence_json, created_at, "
        "closed_at, row_digest) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (*writer_values.values(), _writer_digest(writer_values)),
    )
    if fault_hook is not None:
        fault_hook("after_schema_v8_writer_epoch", {"command_id": refresh.command_id})

    commit_no = refresh.source_project_commit + 1
    authorization_payload = canonical_payload(_schema_v8_authorization(refresh))
    auxiliary_payload = canonical_payload([])
    evidence_payload = canonical_payload([])
    request_digest = _digest(
        canonical_json_bytes(
            {
                "command_kind": "workspace_schema_root_refresh",
                "source_schema_version": 7,
                "target_schema_version": 8,
                "migration_execution_id": refresh.execution.execution_id,
                "source_root_digest": refresh.source_root_digest,
            }
        )
    )
    journal_body = {
        "sequence_no": refresh.journal_sequence,
        "project_id": refresh.project_id,
        "project_commit_no": commit_no,
        "command_id": refresh.command_id,
        "command_kind": "workspace_schema_root_refresh",
        "request_digest": request_digest,
        "actor": refresh.actor,
        "writer_epoch": refresh.writer_epoch,
        "changed_heads": [],
        "auxiliary_writes_digest": auxiliary_payload.sha256,
        "evidence_head_advances_digest": evidence_payload.sha256,
        "authorization_digest": authorization_payload.sha256,
        "canonical_effect": "none",
        "predecessor_digest": refresh.source_transition_head_digest,
        "created_at": refresh.created_at,
    }
    journal_digest = _digest(canonical_json_bytes(journal_body))
    connection.execute(
        "INSERT INTO project_commit(commit_no, project_id, root_digest, "
        "canonical_authority_digest, transition_head_digest, command_id, "
        "created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            commit_no,
            refresh.project_id,
            "0" * 64,
            refresh.canonical_authority_digest,
            journal_digest,
            refresh.command_id,
            refresh.actor,
            refresh.created_at,
        ),
    )
    connection.execute(
        "INSERT INTO transition_journal(sequence_no, project_id, "
        "project_commit_no, command_id, command_kind, request_digest, actor, "
        "writer_epoch, changed_heads_json, auxiliary_writes_json, "
        "auxiliary_writes_digest, evidence_head_advances_json, "
        "evidence_head_advances_digest, authorization_json, canonical_effect, "
        "predecessor_digest, created_at, digest_sha256) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, '[]', '[]', ?, '[]', ?, ?, 'none', ?, ?, ?)",
        (
            refresh.journal_sequence,
            refresh.project_id,
            commit_no,
            refresh.command_id,
            "workspace_schema_root_refresh",
            request_digest,
            refresh.actor,
            refresh.writer_epoch,
            auxiliary_payload.sha256,
            evidence_payload.sha256,
            authorization_payload.text,
            refresh.source_transition_head_digest,
            refresh.created_at,
            journal_digest,
        ),
    )
    root_digest = _workspace_root_digest_for_connection(
        connection,
        project_id=refresh.project_id,
        canonical_authority_digest=refresh.canonical_authority_digest,
        root_digest_version=4,
        operating_mode="mission_runtime",
    )
    connection.execute(
        "UPDATE project_commit SET root_digest = ? WHERE commit_no = ?",
        (root_digest, commit_no),
    )
    result_payload = canonical_payload(
        {
            "result": "schema8_root4_refreshed",
            "project_commit": commit_no,
            "root_digest": root_digest,
            "transition_digest": journal_digest,
            "changed_heads": [],
            "auxiliary_writes_digest": auxiliary_payload.sha256,
            "evidence_head_advances_digest": evidence_payload.sha256,
            "auxiliary_write_count": 0,
            "canonical_effect": "none",
        }
    )
    connection.execute(
        "INSERT INTO command_result(command_id, actor, request_digest, writer_epoch, "
        "result_digest, result_json, project_commit_no, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            refresh.command_id,
            refresh.actor,
            request_digest,
            refresh.writer_epoch,
            result_payload.sha256,
            result_payload.text,
            commit_no,
            refresh.created_at,
        ),
    )
    connection.execute(
        "UPDATE workspace_metadata SET application_version = ?, schema_version = 8, "
        "current_project_commit = ?, current_root_digest = ?, "
        "transition_head_digest = ?, updated_at = ? WHERE singleton = 1",
        (
            LEGACY_MISSION_RUNTIME_APPLICATION_VERSION,
            commit_no,
            root_digest,
            journal_digest,
            refresh.created_at,
        ),
    )
    _validated_schema_v8_root_refresh(connection, execution=refresh.execution)


def _validated_schema_v8_root_refresh(
    connection: sqlite3.Connection,
    *,
    execution: _OfflineMigrationExecution | None = None,
    validated_journals: tuple[_ValidatedTransitionJournalRow, ...] | None = None,
) -> None:
    """Validate the sole journaled schema7-to8 root4 refresh."""

    metadata = connection.execute(
        "SELECT * FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    migrations = tuple(
        connection.execute(
            "SELECT * FROM migration_execution WHERE target_schema_version = 8"
        )
    )
    current_schema_version = (
        int(metadata["schema_version"]) if metadata is not None else -1
    )
    current_root_version = (
        int(metadata["root_digest_version"]) if metadata is not None else -1
    )
    current_user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    historical_under_root5 = (
        (current_schema_version, current_root_version) in {(9, 5), (10, 6)}
        and current_user_version == current_schema_version
    )
    current_legacy_root4 = (
        current_schema_version == 8
        and current_user_version == 8
        and current_root_version == 4
    )
    if (
        metadata is None
        or not (current_legacy_root4 or historical_under_root5)
        or str(metadata["application_version"])
        not in {
            LEGACY_MISSION_RUNTIME_APPLICATION_VERSION,
            APPLICATION_VERSION,
        }
        or len(migrations) != 1
    ):
        raise WorkspaceIntegrityError("schema8/root4 refresh envelope is absent")
    migration = migrations[0]
    command_id = f"workspace-schema-root-refresh.{migration['attempt_id']}"
    journal = connection.execute(
        "SELECT * FROM transition_journal WHERE command_id = ?", (command_id,)
    ).fetchone()
    result = connection.execute(
        "SELECT * FROM command_result WHERE command_id = ?", (command_id,)
    ).fetchone()
    commit = connection.execute(
        "SELECT * FROM project_commit WHERE command_id = ?", (command_id,)
    ).fetchone()
    writer = (
        None
        if journal is None
        else connection.execute(
            "SELECT * FROM writer_epoch WHERE epoch = ?", (journal["writer_epoch"],)
        ).fetchone()
    )
    if journal is None or result is None or commit is None or writer is None:
        raise WorkspaceIntegrityError("schema8/root4 refresh journal chain is absent")
    source_migrations = tuple(item for item in load_migrations() if item.version <= 7)
    expected_authorization = {
        "authority_kind": "offline_schema_root_refresh",
        "migration_execution_id": str(migration["execution_id"]),
        "migration_attempt_id": str(migration["attempt_id"]),
        "plan_sha256": str(migration["plan_sha256"]),
        "migration_started_at": str(migration["started_at"]),
        "applied_history_sha256": str(migration["applied_history_sha256"]),
        "source_migration_set_digest": migration_set_digest(source_migrations),
        "source_schema_object_digest": _expected_schema_object_digest_for_version(7),
        "verified_backup_manifest_sha256": str(
            migration["verified_backup_manifest_sha256"]
        ),
        "source_root_digest": str(
            connection.execute(
                "SELECT root_digest FROM project_commit WHERE commit_no = ?",
                (int(commit["commit_no"]) - 1,),
            ).fetchone()[0]
        ),
        "target_migration_set_digest": migration_set_digest(
            tuple(item for item in load_migrations() if item.version <= 8)
        ),
        "target_schema_object_digest": _expected_schema_object_digest_for_version(8),
    }
    authorization_payload = canonical_payload(expected_authorization)
    legacy_current_checks_fail = current_legacy_root4 and (
        str(commit["root_digest"]) != str(metadata["current_root_digest"])
        or int(commit["commit_no"]) != int(metadata["current_project_commit"])
        or str(commit["transition_head_digest"])
        != str(metadata["transition_head_digest"])
        or _workspace_root_digest_for_connection(
            connection,
            project_id=str(metadata["project_id"]),
            canonical_authority_digest=str(metadata["canonical_authority_digest"]),
            root_digest_version=4,
            operating_mode="mission_runtime",
        )
        != str(metadata["current_root_digest"])
    )
    historical_checks_fail = historical_under_root5 and (
        int(commit["commit_no"]) >= int(metadata["current_project_commit"])
        or re.fullmatch(r"[0-9a-f]{64}", str(commit["root_digest"])) is None
    )
    if (
        int(migration["source_schema_version"]) != 7
        or int(migration["target_schema_version"]) != 8
        or str(migration["status"]) != "applied"
        or str(migration["canonical_effect"]) != "none"
        or str(journal["command_kind"]) != "workspace_schema_root_refresh"
        or str(journal["authorization_json"]) != authorization_payload.text
        or str(journal["canonical_effect"]) != "none"
        or str(writer["owner"]) != "workspace_schema.offline_migration"
        or str(writer["lifecycle"]) != "quiesced"
        or legacy_current_checks_fail
        or historical_checks_fail
    ):
        raise WorkspaceIntegrityError("schema8/root4 refresh is stale")
    if execution is not None and any(
        migration[key] != value
        for key, value in {
            "execution_id": execution.execution_id,
            "attempt_id": execution.attempt_id,
            "source_schema_version": execution.source_schema_version,
            "target_schema_version": execution.target_schema_version,
            "verified_backup_manifest_sha256": execution.verified_backup_manifest_sha256,
            "applied_history_sha256": execution.applied_history_sha256,
            "plan_sha256": execution.plan_sha256,
            "started_at": execution.started_at,
            "completed_at": execution.completed_at,
        }.items()
    ):
        raise WorkspaceIntegrityError("schema8/root4 differs from its execution")


@dataclass(frozen=True, slots=True)
class _JournaledAuxiliaryOrigin:
    project_commit_no: int
    command_id: str
    command_kind: str
    canonical_authority_digest: str
    canonical_effect: str


@dataclass(frozen=True, slots=True)
class _PersistedClosureAuthorityAtWrite:
    closure_id: str
    closure_digest: str
    project_commit_no: int
    command_id: str
    command_kind: str
    canonical_authority_digest: str
    canonical_effect: str


@dataclass(frozen=True, slots=True)
class _ValidatedTransitionJournalRow:
    row: sqlite3.Row
    changed_heads: tuple[Any, ...]
    changed_head_references: frozenset[str]
    auxiliary_writes: tuple[Any, ...]
    auxiliary_writes_by_identity: Mapping[
        tuple[str, bytes], Mapping[str, Any]
    ]
    evidence_source_ordinals_by_revision: Mapping[
        tuple[str, int], frozenset[int]
    ]
    evidence_head_advances: tuple[Any, ...]
    evidence_head_advances_by_id: Mapping[str, Mapping[str, Any]]
    changed_head_rows: tuple[Mapping[str, Any], ...] | None = None
    changed_head_rows_by_reference: Mapping[str, Mapping[str, Any]] | None = None


_ACTIVE_COMMIT_ENVELOPE_CACHE: ContextVar[
    tuple[
        sqlite3.Connection,
        dict[tuple[str, int], _ValidatedTransitionJournalRow | None],
    ]
    | None
] = ContextVar("workspace_store_active_commit_envelope_cache", default=None)


def _root5_auxiliary_cutover_project_commit(
    validated_journals: Sequence[_ValidatedTransitionJournalRow],
) -> int | None:
    """Return the exact schema8/root4 to schema9/root5 journal boundary.

    Fresh schema9/root5 workspaces have no cutover journal and therefore use
    root5 auxiliary row shapes from genesis.  The specialized populated-store
    upgrade has one exact cutover journal; only commits strictly before it
    retain their root4 row-digest meaning.
    """

    cutovers = tuple(
        item
        for item in validated_journals
        if str(item.row["command_kind"])
        == _ROOT5_AUXILIARY_CUTOVER_COMMAND_KIND
    )
    if not cutovers:
        return None
    if len(cutovers) != 1:
        raise WorkspaceIntegrityError(
            "schema9/root5 auxiliary contract cutover is ambiguous"
        )
    cutover = cutovers[0]
    project_commit = int(cutover.row["project_commit_no"])
    if (
        project_commit <= 0
        or cutover.auxiliary_writes
        or cutover.evidence_head_advances
        or str(cutover.row["canonical_effect"]) != "exact_authorized_delta"
    ):
        raise WorkspaceIntegrityError(
            "schema9/root5 auxiliary contract cutover is invalid"
        )
    return project_commit


def _root5_cutover_authorization(
    validated_journals: Sequence[_ValidatedTransitionJournalRow],
    *,
    cutover_project_commit: int | None,
) -> Mapping[str, Any] | None:
    """Return the exact immutable populated-store cutover authorization."""

    if cutover_project_commit is None:
        return None
    cutover = next(
        (
            item
            for item in validated_journals
            if int(item.row["project_commit_no"]) == cutover_project_commit
            and str(item.row["command_kind"])
            == _ROOT5_AUXILIARY_CUTOVER_COMMAND_KIND
        ),
        None,
    )
    if cutover is None:
        raise WorkspaceIntegrityError(
            "schema9/root5 retired-head cutover is absent"
        )
    try:
        authorization = loads_strict_json_object(
            str(cutover.row["authorization_json"])
        )
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise WorkspaceIntegrityError(
            "schema9/root5 retired-head authorization is invalid"
        ) from exc
    digest_fields = {
        "backup_manifest_sha256",
        "source_digest",
        "target_digest",
        "source_canonical_authority_digest",
        "target_canonical_authority_digest",
    }
    if (
        set(authorization) != _ROOT5_CUTOVER_AUTHORIZATION_KEYS
        or authorization.get("authority_kind") != "dot6_successor_upgrade"
        or authorization.get("contract")
        != "mathematical_research.dot6_successor_upgrade.v1"
        or authorization.get("source_contract")
        != "mission.example.rh.fixture6.source.v1"
        or authorization.get("target_contract")
        != "mission.example.rh.fixture6.successor.v1"
        or any(
            not isinstance(authorization.get(field), str)
            or re.fullmatch(r"[0-9a-f]{64}", str(authorization[field])) is None
            for field in digest_fields
        )
        or any(
            not isinstance(authorization.get(field), str)
            or re.fullmatch(r"[0-9a-f]{40}", str(authorization[field])) is None
            for field in {"source_release", "target_release"}
        )
    ):
        raise WorkspaceIntegrityError(
            "schema9/root5 cutover authorization has the wrong closed binding"
        )
    return MappingProxyType(authorization)


def _root5_cutover_retired_typed_heads(
    cutover_authorization: Mapping[str, Any] | None,
) -> Mapping[tuple[IdentityKind, str], tuple[int, str]]:
    """Return only exact typed heads retired by the populated-store cutover."""

    if cutover_authorization is None:
        return MappingProxyType({})
    retired = cutover_authorization.get("retired_heads")
    if not isinstance(retired, list):
        raise WorkspaceIntegrityError(
            "schema9/root5 retired-head authorization is absent"
        )
    result: dict[tuple[IdentityKind, str], tuple[int, str]] = {}
    for item in retired:
        if not isinstance(item, Mapping) or set(item) != {
            "kind",
            "object_id",
            "revision",
            "payload_digest",
        }:
            raise WorkspaceIntegrityError(
                "schema9/root5 retired head has the wrong closed shape"
            )
        try:
            object_id = TypedWorkspaceId(
                IdentityKind(str(item["kind"])),
                str(item["object_id"]),
            )
        except (TypeError, ValueError) as exc:
            raise WorkspaceIntegrityError(
                "schema9/root5 retired head identity is invalid"
            ) from exc
        revision = item["revision"]
        payload_digest = item["payload_digest"]
        key = (object_id.kind, object_id.value)
        if (
            isinstance(revision, bool)
            or not isinstance(revision, int)
            or revision <= 0
            or not isinstance(payload_digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", payload_digest) is None
            or key in result
        ):
            raise WorkspaceIntegrityError(
                "schema9/root5 retired head reference is invalid or duplicated"
            )
        result[key] = (revision, payload_digest)
    return MappingProxyType(result)


def _validate_root5_cutover_source_binding(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    cutover_project_commit: int | None,
    cutover_authorization: Mapping[str, Any] | None,
    source_root_digest: str | None,
    typed_history: Mapping[
        tuple[IdentityKind, str], Sequence[Mapping[str, int]]
    ],
    typed_revision_digests: Mapping[tuple[IdentityKind, str, int], str],
    typed_source_head_identities: set[tuple[IdentityKind, str]],
    evidence_history: Mapping[str, Sequence[Mapping[str, int]]],
    evidence_digests: Mapping[tuple[str, int], str],
) -> frozenset[str]:
    """Bind inferred legacy owner prefixes to the exact predecessor source."""

    if cutover_project_commit is None:
        if cutover_authorization is not None or source_root_digest is not None:
            raise WorkspaceIntegrityError(
                "schema9/root5 cutover source binding is inconsistent"
            )
        return frozenset()
    if cutover_authorization is None or source_root_digest is None:
        raise WorkspaceIntegrityError(
            "schema9/root5 cutover source binding is absent"
        )

    source_heads: list[dict[str, Any]] = []
    occupied_strategy_ids: set[str] = set()
    for (kind, identity), history in typed_history.items():
        if kind is IdentityKind.STRATEGY and (
            not history
            or any(
                int(item["project_commit"]) < cutover_project_commit
                for item in history
            )
        ):
            occupied_strategy_ids.add(identity)
        if (kind, identity) not in typed_source_head_identities:
            continue
        source_item = next(
            (
                item
                for item in reversed(history)
                if int(item["project_commit"]) < cutover_project_commit
            ),
            None,
        )
        if source_item is None:
            continue
        revision = int(source_item["revision"])
        payload_digest = typed_revision_digests.get((kind, identity, revision))
        if payload_digest is None:
            raise WorkspaceIntegrityError(
                "schema9/root5 cutover source owner lacks its retained digest"
            )
        source_heads.append(
            {
                "kind": kind.value,
                "object_id": identity,
                "revision": revision,
                "payload_digest": payload_digest,
            }
        )
    for evidence_id, history in evidence_history.items():
        source_item = next(
            (
                item
                for item in reversed(history)
                if int(item["project_commit"]) < cutover_project_commit
            ),
            None,
        )
        if source_item is None:
            continue
        revision = int(source_item["revision"])
        payload_digest = evidence_digests.get((evidence_id, revision))
        if payload_digest is None:
            raise WorkspaceIntegrityError(
                "schema9/root5 cutover source Evidence lacks its retained digest"
            )
        source_heads.append(
            {
                "kind": "evidence",
                "object_id": evidence_id,
                "revision": revision,
                "payload_digest": payload_digest,
            }
        )
    source_heads.sort(
        key=lambda item: (
            str(item["kind"]),
            str(item["object_id"]),
            int(item["revision"]),
            str(item["payload_digest"]),
        )
    )
    mission_heads = tuple(
        item for item in source_heads if item["kind"] == IdentityKind.MISSION.value
    )
    if len(mission_heads) != 1:
        raise WorkspaceIntegrityError(
            "schema9/root5 cutover source Mission head is ambiguous"
        )
    mission_head = mission_heads[0]
    mission_row = connection.execute(
        "SELECT payload_json FROM mission_revision "
        "WHERE object_id = ? AND revision = ?",
        (mission_head["object_id"], mission_head["revision"]),
    ).fetchone()
    if mission_row is None:
        raise WorkspaceIntegrityError(
            "schema9/root5 cutover source Mission revision is absent"
        )
    try:
        mission_payload = loads_strict_json_object(str(mission_row["payload_json"]))
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise WorkspaceIntegrityError(
            "schema9/root5 cutover source Mission payload is invalid"
        ) from exc
    if (
        mission_payload.get("mission_id") != mission_head["object_id"]
        or mission_payload.get("project_id") != project_id
        or _digest(str(mission_row["payload_json"]).encode("utf-8"))
        != mission_head["payload_digest"]
    ):
        raise WorkspaceIntegrityError(
            "schema9/root5 cutover source Mission payload differs from its head"
        )
    source_body = {
        "source_contract": cutover_authorization["source_contract"],
        "source_release": cutover_authorization["source_release"],
        "project_id": project_id,
        "mission_id": mission_head["object_id"],
        "source_root_digest": source_root_digest,
        "owner_heads": source_heads,
        "occupied_strategy_ids": sorted(occupied_strategy_ids),
        "mission_payload": mission_payload,
    }
    if _digest(canonical_json_bytes(source_body)) != cutover_authorization[
        "source_digest"
    ]:
        raise WorkspaceIntegrityError(
            "schema9/root5 inferred legacy owners differ from the exact cutover source"
        )
    source_strategy_heads = {
        str(item["object_id"])
        for item in source_heads
        if item["kind"] == IdentityKind.STRATEGY.value
    }
    return frozenset(occupied_strategy_ids - source_strategy_heads)


_ROOT6_AUXILIARY_SPECS: Mapping[AuxiliaryTable, _AuxiliarySpec] = MappingProxyType(
    {
        **_ROOT5_AUXILIARY_SPECS,
        AuxiliaryTable.WORKSPACE_ROOT_CONTRACT_TRANSITION:
            _AUXILIARY_SPECS[AuxiliaryTable.WORKSPACE_ROOT_CONTRACT_TRANSITION],
    }
)


def _auxiliary_specs_for_journal(
    validated_journal: _ValidatedTransitionJournalRow,
    *,
    current_root_digest_version: int,
    current_specs: Mapping[AuxiliaryTable, _AuxiliarySpec],
    root5_cutover_project_commit: int | None,
) -> Mapping[AuxiliaryTable, _AuxiliarySpec]:
    """Resolve immutable auxiliary-row meaning at the journal's write time."""

    if (
        current_root_digest_version in {5, 6}
        and root5_cutover_project_commit is not None
        and int(validated_journal.row["project_commit_no"])
        < root5_cutover_project_commit
    ):
        return _ROOT4_AUXILIARY_SPECS
    return current_specs


def _validated_transition_journal_row(
    row: sqlite3.Row,
    *,
    project_id: str,
    expected_sequence: int,
    predecessor_digest: str | None,
) -> _ValidatedTransitionJournalRow:
    """Validate one exact journal row against its caller-proven predecessor."""

    try:
        changed_heads = loads_strict_json(str(row["changed_heads_json"]))
        auxiliary_writes = loads_strict_json(str(row["auxiliary_writes_json"]))
        evidence_advances = loads_strict_json(
            str(row["evidence_head_advances_json"])
        )
        authorization = loads_strict_json_object(str(row["authorization_json"]))
        has_changed_head_rows = (
            "changed_head_rows_json" in row.keys() and row["changed_head_rows_json"] is not None
        )
        changed_head_rows = (
            loads_strict_json(str(row["changed_head_rows_json"])) if has_changed_head_rows else None
        )
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise WorkspaceIntegrityError(
            "transition journal dependencies are not strict JSON"
        ) from exc
    if (
        int(row["sequence_no"]) != expected_sequence
        or str(row["project_id"]) != project_id
        or row["predecessor_digest"] != predecessor_digest
        or not isinstance(changed_heads, list)
        or not isinstance(auxiliary_writes, list)
        or not isinstance(evidence_advances, list)
        or canonical_json_bytes(changed_heads).decode("utf-8")
        != str(row["changed_heads_json"])
        or canonical_json_bytes(auxiliary_writes).decode("utf-8")
        != str(row["auxiliary_writes_json"])
        or canonical_payload(auxiliary_writes).sha256
        != str(row["auxiliary_writes_digest"])
        or canonical_json_bytes(evidence_advances).decode("utf-8")
        != str(row["evidence_head_advances_json"])
        or canonical_payload(evidence_advances).sha256
        != str(row["evidence_head_advances_digest"])
        or canonical_json_bytes(authorization).decode("utf-8")
        != str(row["authorization_json"])
    ):
        raise WorkspaceIntegrityError(
            "transition journal chain or dependency encoding is stale"
        )
    if has_changed_head_rows:
        if (
            not isinstance(changed_head_rows, list)
            or canonical_json_bytes(changed_head_rows).decode("utf-8") != str(row["changed_head_rows_json"])
            or len(changed_head_rows) != len(changed_heads)
            or any(
                not isinstance(item, Mapping)
                or set(item) != {"reference", "payload_digest", "row_digest"}
                or item.get("reference") != reference
                or any(
                    not isinstance(item.get(column), str)
                    or re.fullmatch(r"[0-9a-f]{64}", item[column]) is None
                    for column in ("payload_digest", "row_digest")
                )
                for item, reference in zip(changed_head_rows, changed_heads)
            )
        ):
            raise WorkspaceIntegrityError("transition journal typed-row bindings are not an exact canonical delta")
    try:
        changed_head_references = tuple(
            _parse_journal_revision_reference(value).key for value in changed_heads
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise WorkspaceIntegrityError(
            "transition journal changed-head reference is malformed"
        ) from exc
    if len(changed_head_references) != len(set(changed_head_references)):
        raise WorkspaceIntegrityError(
            "transition journal changed-head references contain duplicates"
        )

    auxiliary_writes_by_identity: dict[
        tuple[str, bytes], Mapping[str, Any]
    ] = {}
    mutable_source_ordinals: dict[tuple[str, int], set[int]] = {}
    for item in auxiliary_writes:
        if (
            not isinstance(item, Mapping)
            or not isinstance(item.get("table"), str)
            or not item["table"]
            or not isinstance(item.get("primary_key"), Mapping)
            or not isinstance(item.get("row_digest"), str)
            or re.fullmatch(r"[0-9a-f]{64}", item["row_digest"]) is None
        ):
            raise WorkspaceIntegrityError(
                "transition journal auxiliary reference is malformed"
            )
        identity = (
            str(item["table"]),
            canonical_json_bytes(item["primary_key"]),
        )
        if identity in auxiliary_writes_by_identity:
            raise WorkspaceIntegrityError(
                "transition journal auxiliary references contain duplicates"
            )
        auxiliary_writes_by_identity[identity] = item
        if item["table"] == AuxiliaryTable.EVIDENCE_CAPTURE_SOURCE.value:
            primary_key = item["primary_key"]
            try:
                source_key = (
                    str(primary_key["evidence_id"]),
                    int(primary_key["evidence_revision"]),
                )
                source_ordinal = int(primary_key["source_ordinal"])
            except (KeyError, TypeError, ValueError) as exc:
                raise WorkspaceIntegrityError(
                    "transition journal Evidence source reference is malformed"
                ) from exc
            mutable_source_ordinals.setdefault(source_key, set()).add(
                source_ordinal
            )

    evidence_head_advances_by_id: dict[str, Mapping[str, Any]] = {}
    for item in evidence_advances:
        if (
            not isinstance(item, Mapping)
            or not isinstance(item.get("evidence_id"), str)
            or not item["evidence_id"]
        ):
            raise WorkspaceIntegrityError(
                "transition journal Evidence advance is malformed"
            )
        evidence_id = str(item["evidence_id"])
        if evidence_id in evidence_head_advances_by_id:
            raise WorkspaceIntegrityError(
                "transition journal Evidence advances contain duplicates"
            )
        evidence_head_advances_by_id[evidence_id] = item
    body = {
        "sequence_no": int(row["sequence_no"]),
        "project_id": str(row["project_id"]),
        "project_commit_no": int(row["project_commit_no"]),
        "command_id": str(row["command_id"]),
        "command_kind": str(row["command_kind"]),
        "request_digest": str(row["request_digest"]),
        "actor": str(row["actor"]),
        "writer_epoch": int(row["writer_epoch"]),
        "changed_heads": changed_heads,
        "auxiliary_writes_digest": str(row["auxiliary_writes_digest"]),
        "evidence_head_advances_digest": str(row["evidence_head_advances_digest"]),
        "authorization_digest": canonical_payload(authorization).sha256,
        "canonical_effect": str(row["canonical_effect"]),
        "predecessor_digest": predecessor_digest,
        "created_at": str(row["created_at"]),
    }
    if changed_head_rows is not None:
        body["changed_head_rows_digest"] = canonical_payload(changed_head_rows).sha256
    actual = _digest(canonical_json_bytes(body))
    if actual != str(row["digest_sha256"]):
        raise WorkspaceIntegrityError("transition journal digest mismatch")
    return _ValidatedTransitionJournalRow(
        row=row,
        changed_heads=tuple(changed_heads),
        changed_head_references=frozenset(changed_head_references),
        auxiliary_writes=tuple(auxiliary_writes),
        auxiliary_writes_by_identity=MappingProxyType(
            auxiliary_writes_by_identity
        ),
        evidence_source_ordinals_by_revision=MappingProxyType(
            {
                key: frozenset(ordinals)
                for key, ordinals in mutable_source_ordinals.items()
            }
        ),
        evidence_head_advances=tuple(evidence_advances),
        evidence_head_advances_by_id=MappingProxyType(
            evidence_head_advances_by_id
        ),
        changed_head_rows=None if changed_head_rows is None else tuple(changed_head_rows),
        changed_head_rows_by_reference=(
            None
            if changed_head_rows is None
            else MappingProxyType({item["reference"]: item for item in changed_head_rows})
        ),
    )


def _validated_transition_journal_chain(
    connection: sqlite3.Connection,
    *,
    project_id: str,
) -> tuple[_ValidatedTransitionJournalRow, ...]:
    """Validate and return the complete journal chain anchored to the Store tail."""

    metadata = connection.execute(
        "SELECT current_project_commit, current_root_digest, "
        "canonical_authority_digest, transition_head_digest "
        "FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    if metadata is None:
        raise WorkspaceIntegrityError("transition journal lacks workspace metadata")
    current_commit = connection.execute(
        "SELECT commit_no, project_id, root_digest, canonical_authority_digest, "
        "transition_head_digest FROM project_commit WHERE commit_no = ?",
        (int(metadata["current_project_commit"]),),
    ).fetchone()
    if current_commit is None or (
        int(current_commit["commit_no"]) != int(metadata["current_project_commit"])
        or str(current_commit["project_id"]) != project_id
        or str(current_commit["root_digest"]) != str(metadata["current_root_digest"])
        or str(current_commit["canonical_authority_digest"])
        != str(metadata["canonical_authority_digest"])
        or current_commit["transition_head_digest"]
        != metadata["transition_head_digest"]
    ):
        raise WorkspaceIntegrityError(
            "current project commit does not match the workspace envelope"
        )

    predecessor: str | None = None
    validated: list[_ValidatedTransitionJournalRow] = []
    for expected_sequence, row in enumerate(
        connection.execute("SELECT * FROM transition_journal ORDER BY sequence_no"),
        start=1,
    ):
        item = _validated_transition_journal_row(
            row,
            project_id=project_id,
            expected_sequence=expected_sequence,
            predecessor_digest=predecessor,
        )
        validated.append(item)
        predecessor = str(row["digest_sha256"])
    if predecessor != metadata["transition_head_digest"]:
        raise WorkspaceIntegrityError("transition head does not match the journal")
    return tuple(validated)


@dataclass(frozen=True, slots=True)
class _ClosureSecurityScopeIndex:
    directives: Mapping[str, DeletionDirective]
    directive_rows: Mapping[str, sqlite3.Row]
    tombstones: Mapping[str, EvidenceTombstone]
    tombstone_rows: Mapping[str, sqlite3.Row]
    directives_by_blob: Mapping[str, tuple[str, ...]]
    directives_by_evidence: Mapping[tuple[str, int], tuple[str, ...]]
    tombstones_by_evidence: Mapping[tuple[str, int], tuple[str, ...]]


def _closure_security_scope_index(connection: sqlite3.Connection) -> _ClosureSecurityScopeIndex:
    """Parse every retained scope once in the owning audit/read snapshot."""
    directives: dict[str, DeletionDirective] = {}
    directive_rows: dict[str, sqlite3.Row] = {}
    tombstones: dict[str, EvidenceTombstone] = {}
    tombstone_rows: dict[str, sqlite3.Row] = {}
    by_blob: dict[str, list[str]] = {}
    by_evidence: dict[tuple[str, int], list[str]] = {}
    tombstones_by_evidence: dict[tuple[str, int], list[str]] = {}
    for row in connection.execute("SELECT * FROM deletion_directive ORDER BY directive_id"):
        try:
            authorization = loads_strict_json_object(str(row["authorization_json"]))
            scope = loads_strict_json_object(str(row["exact_scope_json"]))
            directive = DeletionDirective(
                directive_id=str(row["directive_id"]),
                authorization_sha256=str(authorization["authorization_sha256"]),
                reason=str(scope["reason"]),
                blob_sha256s=tuple(str(item) for item in scope["blob_sha256s"]),
                evidence_references=tuple(
                    (str(item[0]), int(item[1])) for item in scope["evidence_references"]
                ),
                lifecycle=str(row["lifecycle"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise WorkspaceIntegrityError(
                "committed deletion directive is not an exact typed record"
            ) from exc
        directives[directive.directive_id] = directive
        directive_rows[directive.directive_id] = row
        for digest in directive.blob_sha256s:
            by_blob.setdefault(digest, []).append(directive.directive_id)
        for reference in directive.evidence_references:
            by_evidence.setdefault(reference, []).append(directive.directive_id)
    for row in connection.execute("SELECT * FROM evidence_tombstone ORDER BY tombstone_id"):
        try:
            reason = loads_strict_json_object(str(row["reason_json"]))
            tombstone = EvidenceTombstone(
                tombstone_id=str(row["tombstone_id"]), evidence_id=str(row["evidence_id"]),
                evidence_revision=int(row["evidence_revision"]),
                directive_id=str(row["directive_id"]),
                reason_sha256=str(reason["reason_sha256"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise WorkspaceIntegrityError(
                "committed Evidence tombstone is not an exact typed record"
            ) from exc
        if tombstone.directive_id not in directives:
            raise WorkspaceIntegrityError("tombstone references an absent deletion directive")
        tombstones[tombstone.tombstone_id] = tombstone
        tombstone_rows[tombstone.tombstone_id] = row
        tombstones_by_evidence.setdefault(
            (tombstone.evidence_id, tombstone.evidence_revision), []
        ).append(tombstone.tombstone_id)
    return _ClosureSecurityScopeIndex(
        directives=directives, directive_rows=directive_rows,
        tombstones=tombstones, tombstone_rows=tombstone_rows,
        directives_by_blob={key: tuple(value) for key, value in by_blob.items()},
        directives_by_evidence={key: tuple(value) for key, value in by_evidence.items()},
        tombstones_by_evidence={key: tuple(value) for key, value in tombstones_by_evidence.items()},
    )


def _selected_closure_security_tombstones(
    connection: sqlite3.Connection, *, blob_sha256s: Sequence[str],
    evidence_references: Sequence[tuple[str, int]],
) -> tuple[sqlite3.Row, ...]:
    """Route to exact Evidence and shared-Blob security dependencies only.

    The issued security disposition owns one unavailable Evidence revision and
    all of its Blob roles. Both directions matter: another Evidence revision
    can have disposed of a Blob shared by this closure.
    """
    rows: dict[str, sqlite3.Row] = {}
    for evidence_id, revision in evidence_references:
        for row in connection.execute(
            "SELECT * FROM evidence_tombstone WHERE evidence_id = ? AND evidence_revision = ?",
            (evidence_id, revision),
        ):
            rows[str(row["tombstone_id"])] = row
    for digest in blob_sha256s:
        for row in connection.execute(
            "SELECT t.* FROM evidence_blob AS b JOIN evidence_tombstone AS t "
            "ON t.evidence_id = b.evidence_id AND t.evidence_revision = b.evidence_revision "
            "WHERE b.blob_sha256 = ?",
            (digest,),
        ):
            rows[str(row["tombstone_id"])] = row
    return tuple(rows[key] for key in sorted(rows))


def _closure_security_records(
    connection: sqlite3.Connection, *, project_id: str, root_digest_version: int,
    blob_sha256s: Sequence[str], evidence_references: Sequence[tuple[str, int]],
    journal_index: _ValidatedJournalIndex | None,
    auxiliary_specs: Mapping[AuxiliaryTable, _AuxiliarySpec],
) -> tuple[tuple[DeletionDirective, ...], tuple[EvidenceTombstone, ...]]:
    if journal_index is not None and (
        journal_index.connection is not connection or journal_index.project_id != project_id
    ):
        raise WorkspaceIntegrityError("closure security index belongs to another snapshot")
    if journal_index is None and root_digest_version == 6:
        selected = _selected_closure_security_tombstones(
            connection, blob_sha256s=blob_sha256s, evidence_references=evidence_references,
        )
        if not selected:
            return (), ()
        # These are retained legacy security dependencies, not a current native
        # command family. Their rows have no project-commit column. Reuse one
        # complete origin derivation for exact historical authority; do not infer
        # an origin from timestamp or a guessed position in old journal arrays.
        journal_index = _validated_journal_index(connection, project_id=project_id)
        scope = journal_index.security_scopes
        for row in selected:
            tombstone = scope.tombstones[str(row["tombstone_id"])]
            directive = scope.directives[tombstone.directive_id]
            reference = (tombstone.evidence_id, tombstone.evidence_revision)
            evidence_row = connection.execute(
                "SELECT * FROM evidence_item_revision WHERE evidence_id = ? AND revision = ?",
                reference,
            ).fetchone()
            if evidence_row is None:
                raise WorkspaceIntegrityError("security disposition Evidence revision is absent")
            evidence = _validated_evidence_payload_from_row(connection, evidence_row)
            if (
                directive.evidence_references != (reference,)
                or directive.blob_sha256s != tuple(sorted({item[1] for item in evidence["blob_roles"]}))
                or tombstone.reason_sha256 != _digest(directive.reason.encode("utf-8"))
                or evidence["availability_state"] != "unavailable"
            ):
                raise WorkspaceIntegrityError("security disposition does not bind its exact Evidence scope")
            origins = []
            for table, persisted in (
                (AuxiliaryTable.EVIDENCE_TOMBSTONE, row),
                (AuxiliaryTable.DELETION_DIRECTIVE, scope.directive_rows[tombstone.directive_id]),
                (AuxiliaryTable.EVIDENCE_ITEM_REVISION, evidence_row),
            ):
                spec = auxiliary_specs[table]
                origins.append(_journaled_auxiliary_origin(
                    connection, project_id=project_id, table=table,
                    row_values={column: persisted[column] for column in spec.columns},
                    auxiliary_specs=auxiliary_specs, journal_index=journal_index,
                ))
            if len({origin.project_commit_no for origin in origins}) != 1:
                raise WorkspaceIntegrityError("security disposition rows do not share one exact origin")
            origin_commit = origins[0].project_commit_no
            for blob_row in connection.execute(
                "SELECT * FROM evidence_blob WHERE evidence_id = ? AND evidence_revision = ?",
                reference,
            ):
                spec = auxiliary_specs[AuxiliaryTable.EVIDENCE_BLOB]
                key = {column: blob_row[column] for column in spec.primary_key}
                values = {column: blob_row[column] for column in spec.columns}
                candidates = journal_index.auxiliary_origins.get(
                    (AuxiliaryTable.EVIDENCE_BLOB.value, canonical_json_bytes(key)), ()
                )
                if len(candidates) != 1 or (
                    int(candidates[0][0].row["project_commit_no"]) != origin_commit
                    or candidates[0][1] != {
                        "table": AuxiliaryTable.EVIDENCE_BLOB.value, "primary_key": key,
                        "row_digest": _row_digest(AuxiliaryTable.EVIDENCE_BLOB.value, values),
                    }
                ):
                    raise WorkspaceIntegrityError("security disposition Blob link has no exact origin")
    scope = (
        journal_index.security_scopes if journal_index is not None
        else _closure_security_scope_index(connection)
    )
    directive_ids: set[str] = set()
    tombstone_ids: set[str] = set()
    for digest in blob_sha256s:
        directive_ids.update(scope.directives_by_blob.get(digest, ()))
    for reference in evidence_references:
        directive_ids.update(scope.directives_by_evidence.get(reference, ()))
        tombstone_ids.update(scope.tombstones_by_evidence.get(reference, ()))
    directive_ids.update(scope.tombstones[key].directive_id for key in tombstone_ids)
    return (
        tuple(scope.directives[key] for key in sorted(directive_ids)),
        tuple(scope.tombstones[key] for key in sorted(tombstone_ids)),
    )


@dataclass(slots=True)
class _ValidatedJournalIndex:
    """One audit/recovery snapshot's validated chain and exact row relationships."""

    connection: sqlite3.Connection
    project_id: str
    journals: tuple[_ValidatedTransitionJournalRow, ...]
    commits: Mapping[int, sqlite3.Row]
    results: Mapping[str, sqlite3.Row]
    journals_by_commit: Mapping[int, tuple[_ValidatedTransitionJournalRow, ...]]
    results_by_commit: Mapping[int, tuple[sqlite3.Row, ...]]
    journals_by_command: Mapping[str, _ValidatedTransitionJournalRow]
    journals_by_kind: Mapping[str, tuple[_ValidatedTransitionJournalRow, ...]]
    hold_resolutions: Mapping[str, tuple[sqlite3.Row, ...]]
    annotation_revisions: Mapping[tuple[int, str], tuple[Mapping[str, Any], ...]]
    candidate_revisions: Mapping[tuple[str, str], tuple[sqlite3.Row, ...]]
    security_scopes: _ClosureSecurityScopeIndex
    auxiliary_origins: Mapping[
        tuple[str, bytes],
        tuple[tuple[_ValidatedTransitionJournalRow, Mapping[str, Any]], ...],
    ]
    candidate_a1_routes: Mapping[tuple[str, str], tuple[dict[str, Any], ...]] | None = None
    admitted_results: dict[str, Mapping[str, Any] | None] = field(default_factory=dict)
    annotation_head_projections: dict[tuple[int, str], Mapping[str, Any]] = field(default_factory=dict)
    legacy_prefix_digests: Mapping[tuple[IdentityKind, str, int], str] | None = None
    complete_recovery_facts: Mapping[str, Any] | None = None


def _validated_journal_index(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    validated_journals: tuple[_ValidatedTransitionJournalRow, ...] | None = None,
) -> _ValidatedJournalIndex:
    """Build temporary exact indexes; callers keep the owning snapshot open."""

    journals = (
        _validated_transition_journal_chain(connection, project_id=project_id)
        if validated_journals is None
        else validated_journals
    )
    commits = {
        int(row["commit_no"]): row
        for row in connection.execute("SELECT * FROM project_commit ORDER BY commit_no")
    }
    results = {
        str(row["command_id"]): row
        for row in connection.execute("SELECT * FROM command_result")
    }
    journals_by_commit: dict[int, list[_ValidatedTransitionJournalRow]] = {}
    results_by_commit: dict[int, list[sqlite3.Row]] = {}
    origins: dict[
        tuple[str, bytes],
        list[tuple[_ValidatedTransitionJournalRow, Mapping[str, Any]]],
    ] = {}
    journals_by_kind: dict[str, list[_ValidatedTransitionJournalRow]] = {}
    annotation_revisions: dict[tuple[int, str], list[Mapping[str, Any]]] = {}
    for item in journals:
        journals_by_kind.setdefault(str(item.row["command_kind"]), []).append(item)
        journals_by_commit.setdefault(int(item.row["project_commit_no"]), []).append(item)
        for reference in item.auxiliary_writes:
            if not isinstance(reference, Mapping) or not isinstance(
                reference.get("primary_key"), Mapping
            ) or not isinstance(reference.get("table"), str):
                raise WorkspaceIntegrityError("journaled auxiliary reference is malformed")
            key = (reference["table"], canonical_json_bytes(reference["primary_key"]))
            origins.setdefault(key, []).append((item, reference))
            if reference["table"] == AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_REVISION.value:
                annotation_id = reference["primary_key"].get("annotation_id")
                if not isinstance(annotation_id, str):
                    raise WorkspaceIntegrityError("annotation revision origin has no exact identity")
                annotation_revisions.setdefault((int(item.row["project_commit_no"]), annotation_id), []).append(reference)
    hold_resolutions: dict[str, list[sqlite3.Row]] = {}
    for row in connection.execute("SELECT * FROM hold_resolution ORDER BY resolution_id"):
        hold_resolutions.setdefault(str(row["hold_id"]), []).append(row)
    candidate_revisions: dict[tuple[str, str], list[sqlite3.Row]] = {}
    for row in connection.execute("SELECT * FROM candidate_revision"):
        candidate_revisions.setdefault((str(row["object_id"]), str(row["payload_digest"])), []).append(row)
    for row in results.values():
        results_by_commit.setdefault(int(row["project_commit_no"]), []).append(row)
    return _ValidatedJournalIndex(
        connection=connection,
        project_id=project_id,
        journals=journals,
        commits=MappingProxyType(commits),
        results=MappingProxyType(results),
        journals_by_commit=MappingProxyType({k: tuple(v) for k, v in journals_by_commit.items()}),
        results_by_commit=MappingProxyType({k: tuple(v) for k, v in results_by_commit.items()}),
        journals_by_command=MappingProxyType({str(i.row["command_id"]): i for i in journals}),
        journals_by_kind=MappingProxyType({k: tuple(v) for k, v in journals_by_kind.items()}),
        hold_resolutions=MappingProxyType({k: tuple(v) for k, v in hold_resolutions.items()}),
        annotation_revisions=MappingProxyType({k: tuple(v) for k, v in annotation_revisions.items()}),
        candidate_revisions=MappingProxyType({k: tuple(v) for k, v in candidate_revisions.items()}),
        security_scopes=_closure_security_scope_index(connection),
        auxiliary_origins=MappingProxyType({k: tuple(v) for k, v in origins.items()}),
    )


def _parse_journal_revision_reference(value: Any) -> RevisionRef:
    if not isinstance(value, str):
        raise WorkspaceIntegrityError(
            "transition head change is not a revision reference"
        )
    object_key, separator, revision_text = value.rpartition("@")
    try:
        revision = int(revision_text)
        reference = RevisionRef(TypedWorkspaceId.parse(object_key), revision)
    except (TypeError, ValueError) as exc:
        raise WorkspaceIntegrityError(
            "transition head change has an invalid typed revision reference"
        ) from exc
    if not separator or reference.key != value:
        raise WorkspaceIntegrityError("transition head change is not canonical")
    return reference


def _direct_recovery_facts_from_connection(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    cut_project_commit: int | None,
    journal_index: _ValidatedJournalIndex | None = None,
) -> Mapping[str, Any]:
    """Derive lossless recovery facts from one already-held SQLite snapshot."""

    metadata = connection.execute(
        "SELECT schema_version, root_digest_version, operating_mode, "
        "current_project_commit FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    if (
        metadata is None
        or int(connection.execute("PRAGMA user_version").fetchone()[0])
        != int(metadata["schema_version"])
        or not is_direct_mission_generation(
            int(metadata["schema_version"]),
            int(metadata["root_digest_version"]),
            str(metadata["operating_mode"]),
        )
    ):
        raise WorkspaceIntegrityError(
            "direct recovery facts require a supported direct Mission store"
        )
    observed_commit = int(metadata["current_project_commit"])
    if cut_project_commit is not None and (
        isinstance(cut_project_commit, bool)
        or not isinstance(cut_project_commit, int)
        or cut_project_commit < 0
        or cut_project_commit > observed_commit
    ):
        raise ValueError(
            "cut_project_commit must be an observed non-negative project commit or None"
        )

    if journal_index is None:
        journal_index = _validated_journal_index(connection, project_id=project_id)
    elif journal_index.connection is not connection or journal_index.project_id != project_id:
        raise WorkspaceIntegrityError("recovery journal index belongs to another snapshot")
    if cut_project_commit is None and journal_index.complete_recovery_facts is not None:
        return journal_index.complete_recovery_facts
    validated_journals = journal_index.journals
    root6_start: int | None = None
    if int(metadata["root_digest_version"]) == 6:
        root6_transitions = tuple(connection.execute(
            "SELECT source_project_commit FROM workspace_root_contract_transition WHERE target_schema_version = 10"
        ))
        if len(root6_transitions) > 1:
            raise WorkspaceIntegrityError("direct recovery root6 transition is ambiguous")
        root6_start = 0 if not root6_transitions else int(root6_transitions[0]["source_project_commit"]) + 1
    journaled_row_bindings: dict[tuple[IdentityKind, str, int], Mapping[str, Any]] = {}
    for journal in validated_journals:
        if root6_start is not None and int(journal.row["project_commit_no"]) >= root6_start and journal.changed_head_rows is None:
            raise WorkspaceIntegrityError("root6 transition lacks typed-row digest bindings")
        for binding in journal.changed_head_rows or ():
            reference = _parse_journal_revision_reference(binding["reference"])
            key = (reference.object_id.kind, reference.object_id.value, reference.revision)
            if key in journaled_row_bindings:
                raise WorkspaceIntegrityError("typed revision has multiple journaled digest bindings")
            journaled_row_bindings[key] = binding
    root5_cutover_project_commit = _root5_auxiliary_cutover_project_commit(
        validated_journals
    )
    root5_cutover_authorization = _root5_cutover_authorization(
        validated_journals,
        cutover_project_commit=root5_cutover_project_commit,
    )
    commit_rows = tuple(journal_index.commits.values())
    if (
        tuple(int(row["commit_no"]) for row in commit_rows)
        != tuple(range(observed_commit + 1))
        or cut_project_commit is not None
        and not any(int(row["commit_no"]) == cut_project_commit for row in commit_rows)
        or tuple(int(item.row["project_commit_no"]) for item in validated_journals)
        != tuple(range(1, observed_commit + 1))
    ):
        raise WorkspaceIntegrityError(
            "direct recovery project-commit and journal history are not complete"
        )
    commits_by_number = {int(row["commit_no"]): row for row in commit_rows}

    retired_typed_heads = _root5_cutover_retired_typed_heads(
        root5_cutover_authorization
    )
    retired_head_facts = tuple(
        {
            "kind": kind.value,
            "object_id": identity,
            "revision": revision,
            "payload_digest": payload_digest,
        }
        for (kind, identity), (revision, payload_digest) in sorted(
            retired_typed_heads.items(),
            key=lambda item: (item[0][0].value, item[0][1]),
        )
    )
    journaled_typed_revisions: dict[
        tuple[IdentityKind, str], list[int]
    ] = {}
    for validated in validated_journals:
        for value in validated.changed_heads:
            reference = _parse_journal_revision_reference(value)
            journaled_typed_revisions.setdefault(
                (reference.object_id.kind, reference.object_id.value),
                [],
            ).append(reference.revision)

    typed_history: dict[tuple[IdentityKind, str], list[dict[str, int]]] = {}
    typed_revision_refs: set[tuple[IdentityKind, str, int]] = set()
    for kind, (revision_table, head_table) in _REVISION_TABLES.items():
        persisted_by_identity: dict[str, list[int]] = {}
        for row in connection.execute(
            f"SELECT object_id, revision FROM {revision_table} "
            "ORDER BY object_id, revision"
        ):
            persisted_by_identity.setdefault(str(row["object_id"]), []).append(
                int(row["revision"])
            )
        heads = {
            str(row["object_id"]): row
            for row in connection.execute(
                f"SELECT object_id, revision, payload_digest, project_commit_no "
                f"FROM {head_table}"
            )
        }
        for identity, revisions in persisted_by_identity.items():
            if revisions != list(range(1, len(revisions) + 1)):
                raise WorkspaceIntegrityError(
                    "direct recovery typed-owner persisted prefix is not contiguous"
                )
            key = (kind, identity)
            journaled = journaled_typed_revisions.get(key, [])
            if root5_cutover_project_commit is None:
                genesis_revision = 0
            elif journaled:
                genesis_revision = min(journaled) - 1
            elif key in retired_typed_heads:
                genesis_revision = 1
            elif (
                identity in heads
                and int(heads[identity]["project_commit_no"]) == 0
            ):
                genesis_revision = 1
            else:
                genesis_revision = 0
            if genesis_revision not in {0, 1} or genesis_revision > len(revisions):
                raise WorkspaceIntegrityError(
                    "direct recovery typed-owner genesis must be revision 1 only"
                )
            history = typed_history.setdefault(key, [])
            for revision in range(1, genesis_revision + 1):
                history.append({"revision": revision, "project_commit": 0})
                typed_revision_refs.add((*key, revision))
    evidence_history: dict[str, list[dict[str, int]]] = {}
    evidence_digests: dict[tuple[str, int], str] = {}
    auxiliary_origins: dict[
        tuple[AuxiliaryTable, tuple[tuple[str, Any], ...]], list[int]
    ] = {}
    post_cut_transitions: list[Mapping[str, Any]] = []

    for validated in validated_journals:
        row = validated.row
        project_commit_no = int(row["project_commit_no"])
        commit_row = commits_by_number[project_commit_no]
        if (
            str(commit_row["project_id"]) != project_id
            or str(commit_row["transition_head_digest"]) != str(row["digest_sha256"])
            or str(commit_row["command_id"]) != str(row["command_id"])
        ):
            raise WorkspaceIntegrityError(
                "direct recovery journal entry differs from its project commit"
            )

        transition_head_changes: list[Mapping[str, Any]] = []
        for value in validated.changed_heads:
            reference = _parse_journal_revision_reference(value)
            identity_key = (reference.object_id.kind, reference.object_id.value)
            history = typed_history.setdefault(identity_key, [])
            expected_revision = len(history) + 1
            revision_key = (*identity_key, reference.revision)
            if (
                reference.revision != expected_revision
                or revision_key in typed_revision_refs
            ):
                raise WorkspaceIntegrityError(
                    "direct recovery typed-owner journal history is not contiguous"
                )
            typed_revision_refs.add(revision_key)
            history.append(
                {
                    "revision": reference.revision,
                    "project_commit": project_commit_no,
                }
            )
            transition_head_changes.append(
                {
                    "kind": reference.object_id.kind.value,
                    "identity": reference.object_id.value,
                    "revision": reference.revision,
                }
            )

        transition_evidence_advances: list[Mapping[str, Any]] = []
        for value in validated.evidence_head_advances:
            if not isinstance(value, Mapping) or set(value) != {
                "evidence_id",
                "expected_revision",
                "expected_payload_digest",
                "target_revision",
                "target_payload_digest",
            }:
                raise WorkspaceIntegrityError(
                    "direct recovery Evidence advance has the wrong closed shape"
                )
            evidence_id = _require_text(value["evidence_id"], "evidence_id")
            target_revision = value["target_revision"]
            target_digest = value["target_payload_digest"]
            history = evidence_history.setdefault(evidence_id, [])
            expected_revision = None if not history else history[-1]["revision"]
            expected_digest = (
                None
                if expected_revision is None
                else evidence_digests[(evidence_id, expected_revision)]
            )
            if (
                isinstance(target_revision, bool)
                or not isinstance(target_revision, int)
                or target_revision
                != (1 if expected_revision is None else expected_revision + 1)
                or value["expected_revision"] != expected_revision
                or value["expected_payload_digest"] != expected_digest
                or not isinstance(target_digest, str)
                or re.fullmatch(r"[0-9a-f]{64}", target_digest) is None
                or (evidence_id, target_revision) in evidence_digests
            ):
                raise WorkspaceIntegrityError(
                    "direct recovery Evidence journal history is not contiguous"
                )
            evidence_digests[(evidence_id, target_revision)] = target_digest
            history.append(
                {
                    "revision": target_revision,
                    "project_commit": project_commit_no,
                }
            )
            transition_evidence_advances.append(
                {
                    "kind": "evidence",
                    "identity": evidence_id,
                    "revision": target_revision,
                }
            )

        transition_auxiliary: list[Mapping[str, Any]] = []
        journal_auxiliary_specs = _auxiliary_specs_for_journal(
            validated,
            current_root_digest_version=int(metadata["root_digest_version"]),
            current_specs=(_ROOT6_AUXILIARY_SPECS if int(metadata["root_digest_version"]) == 6 else _ROOT5_AUXILIARY_SPECS),
            root5_cutover_project_commit=root5_cutover_project_commit,
        )
        for value in validated.auxiliary_writes:
            if not isinstance(value, Mapping):
                raise WorkspaceIntegrityError(
                    "direct recovery auxiliary journal reference is not an object"
                )
            try:
                table = AuxiliaryTable(value.get("table"))
            except (TypeError, ValueError) as exc:
                raise WorkspaceIntegrityError(
                    "direct recovery auxiliary journal table is invalid"
                ) from exc
            if table not in journal_auxiliary_specs:
                raise WorkspaceIntegrityError(
                    "direct recovery post-cutover auxiliary table is retired"
                )
            spec = journal_auxiliary_specs[table]
            primary_key = value.get("primary_key")
            allowed_keys = {"table", "primary_key", "row_digest"}
            if table is AuxiliaryTable.RESERVATION:
                allowed_keys.add("history_project_commit")
            if (
                set(value) != allowed_keys
                or not isinstance(primary_key, Mapping)
                or set(primary_key) != set(spec.primary_key)
                or not isinstance(value.get("row_digest"), str)
                or re.fullmatch(r"[0-9a-f]{64}", str(value["row_digest"])) is None
                or (
                    table is AuxiliaryTable.RESERVATION
                    and value.get("history_project_commit") != project_commit_no
                )
            ):
                raise WorkspaceIntegrityError(
                    "direct recovery auxiliary journal reference has the wrong closed shape"
                )
            where = " AND ".join(f"{column} = ?" for column in spec.primary_key)
            selected_columns = spec.columns + (
                ("row_digest",) if spec.stored_row_digest else ()
            )
            persisted = (
                _annotation_head_at_journal(
                    connection, journal_index=journal_index, journal=validated,
                    annotation_id=str(primary_key["annotation_id"]),
                )
                if table is AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_HEAD
                else connection.execute(
                    f"SELECT {', '.join(selected_columns)} FROM {table.value} WHERE {where}",
                    tuple(primary_key[column] for column in spec.primary_key),
                ).fetchone()
            )
            if persisted is None:
                raise WorkspaceIntegrityError(
                    "direct recovery auxiliary journal reference has no persisted row"
                )
            row_values = {column: persisted[column] for column in spec.columns}
            calculated_row_digest = _row_digest(table.value, row_values)
            if calculated_row_digest != str(value["row_digest"]) or (
                spec.stored_row_digest
                and str(persisted["row_digest"]) != calculated_row_digest
            ):
                raise WorkspaceIntegrityError(
                    "direct recovery auxiliary row differs from its journal origin"
                )
            primary_key_items = tuple(
                (column, primary_key[column]) for column in spec.primary_key
            )
            auxiliary_origins.setdefault((table, primary_key_items), []).append(
                project_commit_no
            )
            transition_auxiliary.append(
                {
                    "table": table.value,
                    "primary_key": {
                        column: primary_key[column] for column in spec.primary_key
                    },
                }
            )

        if project_commit_no > (
            0 if cut_project_commit is None else cut_project_commit
        ):
            post_cut_transitions.append(
                {
                    "project_commit": project_commit_no,
                    "command_kind": str(row["command_kind"]),
                    "head_changes": tuple(transition_head_changes),
                    "evidence_head_advances": tuple(transition_evidence_advances),
                    "auxiliary_writes": tuple(transition_auxiliary),
                    "retired_heads": (
                        retired_head_facts
                        if project_commit_no == root5_cutover_project_commit
                        else ()
                    ),
                }
            )

    actual_typed_revisions: set[tuple[IdentityKind, str, int]] = set()
    typed_revision_digests: dict[tuple[IdentityKind, str, int], str] = {}
    current_typed_head_identities: set[tuple[IdentityKind, str]] = set()
    candidate_headless_strategy_ids: set[str] = set()
    head_history: list[Mapping[str, Any]] = []
    for kind, (revision_table, head_table) in _REVISION_TABLES.items():
        previous_by_identity: dict[str, int | None] = {}
        revision_digests: dict[tuple[str, int], str] = {}
        for row in connection.execute(
            f"SELECT * FROM {revision_table} ORDER BY object_id, revision"
        ):
            identity = str(row["object_id"])
            revision = int(row["revision"])
            expected_predecessor = previous_by_identity.get(identity)
            revision_values = {
                column: row[column] for column in _REVISION_DIGEST_COLUMNS
            }
            if (
                _digest(str(row["payload_json"]).encode("utf-8"))
                != str(row["payload_digest"])
                or _row_digest(revision_table, revision_values)
                != str(row["row_digest"])
                or row["predecessor_revision"] != expected_predecessor
                or revision
                != (1 if expected_predecessor is None else expected_predecessor + 1)
            ):
                raise WorkspaceIntegrityError(
                    "direct recovery typed-owner revision history is invalid"
                )
            binding = journaled_row_bindings.get((kind, identity, revision))
            if binding is not None and (
                str(row["payload_digest"]) != binding["payload_digest"]
                or str(row["row_digest"]) != binding["row_digest"]
            ):
                raise WorkspaceIntegrityError("journaled typed revision digest binding mismatch")
            loads_strict_json_object(str(row["payload_json"]))
            previous_by_identity[identity] = revision
            revision_digests[(identity, revision)] = str(row["payload_digest"])
            typed_revision_digests[(kind, identity, revision)] = str(
                row["payload_digest"]
            )
            actual_typed_revisions.add((kind, identity, revision))
        heads = {
            str(row["object_id"]): row
            for row in connection.execute(f"SELECT * FROM {head_table}")
        }
        expected_identities = {
            identity
            for history_kind, identity, _revision in actual_typed_revisions
            if history_kind is kind
        }
        retired_for_kind = {
            identity: reference
            for (retired_kind, identity), reference in retired_typed_heads.items()
            if retired_kind is kind
        }
        current_typed_head_identities.update((kind, identity) for identity in heads)
        headless_identities = expected_identities - set(heads) - set(
            retired_for_kind
        )
        if (
            set(heads) - expected_identities
            or set(heads) & set(retired_for_kind)
            or kind is not IdentityKind.STRATEGY
            and headless_identities
        ):
            raise WorkspaceIntegrityError(
                "direct recovery typed-owner heads differ from current and retired history"
            )
        if kind is IdentityKind.STRATEGY:
            candidate_headless_strategy_ids.update(headless_identities)
        for identity, (retired_revision, retired_digest) in retired_for_kind.items():
            if (
                identity not in expected_identities
                or previous_by_identity.get(identity) != retired_revision
                or revision_digests.get((identity, retired_revision))
                != retired_digest
            ):
                raise WorkspaceIntegrityError(
                    "direct recovery retired typed head differs from its retained history"
                )
        for identity in sorted(heads):
            history = typed_history.get((kind, identity))
            head = heads[identity]
            if not history:
                raise WorkspaceIntegrityError(
                    "direct recovery found a typed-owner revision absent from authoritative journal history"
                )
            if (
                int(head["revision"]) != history[-1]["revision"]
                or int(head["project_commit_no"]) != history[-1]["project_commit"]
                or str(head["payload_digest"])
                != revision_digests[(identity, history[-1]["revision"])]
            ):
                raise WorkspaceIntegrityError(
                    "direct recovery typed-owner current head is not journal-derived"
                )
            at_cut_revision = (
                None
                if cut_project_commit is None
                else next(
                    (
                        item["revision"]
                        for item in reversed(history)
                        if item["project_commit"] <= cut_project_commit
                    ),
                    None,
                )
            )
            head_history.append(
                {
                    "kind": kind.value,
                    "identity": identity,
                    "at_cut_revision": at_cut_revision,
                    "current_revision": history[-1]["revision"],
                    "revisions": tuple(history),
                }
            )

    actual_evidence_revisions: set[tuple[str, int]] = set()
    actual_evidence_digests: dict[tuple[str, int], str] = {}
    for row in connection.execute(
        "SELECT evidence_id, revision, payload_digest FROM evidence_item_revision "
        "ORDER BY evidence_id, revision"
    ):
        key = (str(row["evidence_id"]), int(row["revision"]))
        actual_evidence_revisions.add(key)
        actual_evidence_digests[key] = str(row["payload_digest"])
    if actual_evidence_revisions != set(evidence_digests) or any(
        actual_evidence_digests[key] != digest
        for key, digest in evidence_digests.items()
    ):
        raise WorkspaceIntegrityError(
            "direct recovery found Evidence absent from authoritative journal history"
        )
    evidence_heads = {
        str(row["evidence_id"]): row
        for row in connection.execute("SELECT * FROM evidence_item_head")
    }
    if set(evidence_heads) != set(evidence_history):
        raise WorkspaceIntegrityError(
            "direct recovery Evidence heads differ from journal history"
        )
    for evidence_id in sorted(evidence_history):
        history = evidence_history[evidence_id]
        head = evidence_heads[evidence_id]
        if (
            int(head["revision"]) != history[-1]["revision"]
            or int(head["project_commit_no"]) != history[-1]["project_commit"]
            or str(head["payload_digest"])
            != evidence_digests[(evidence_id, history[-1]["revision"])]
        ):
            raise WorkspaceIntegrityError(
                "direct recovery Evidence current head is not journal-derived"
            )
        at_cut_revision = (
            None
            if cut_project_commit is None
            else next(
                (
                    item["revision"]
                    for item in reversed(history)
                    if item["project_commit"] <= cut_project_commit
                ),
                None,
            )
        )
        head_history.append(
            {
                "kind": "evidence",
                "identity": evidence_id,
                "at_cut_revision": at_cut_revision,
                "current_revision": history[-1]["revision"],
                "revisions": tuple(history),
            }
        )

    authenticated_headless_strategy_ids = _validate_root5_cutover_source_binding(
        connection,
        project_id=project_id,
        cutover_project_commit=root5_cutover_project_commit,
        cutover_authorization=root5_cutover_authorization,
        source_root_digest=(
            None
            if root5_cutover_project_commit is None
            else str(
                commits_by_number[root5_cutover_project_commit - 1]["root_digest"]
            )
        ),
        typed_history=typed_history,
        typed_revision_digests=typed_revision_digests,
        typed_source_head_identities=(
            current_typed_head_identities | set(retired_typed_heads)
        ),
        evidence_history=evidence_history,
        evidence_digests=evidence_digests,
    )
    if (
        candidate_headless_strategy_ids != authenticated_headless_strategy_ids
        or root5_cutover_project_commit is not None
        and any(
            int(item["project_commit"]) >= root5_cutover_project_commit
            for identity in authenticated_headless_strategy_ids
            for item in typed_history[(IdentityKind.STRATEGY, identity)]
        )
    ):
        raise WorkspaceIntegrityError(
            "direct recovery headless Strategy history differs from the exact cutover source"
        )
    inert_retained_revisions = {
        (IdentityKind.STRATEGY, identity, 1)
        for identity in authenticated_headless_strategy_ids
    }
    if actual_typed_revisions != typed_revision_refs | inert_retained_revisions:
        raise WorkspaceIntegrityError(
            "direct recovery found a typed-owner revision absent from authoritative journal history"
        )

    _validate_successor_lifecycle_storage(connection)
    raw_capture_origins: list[Mapping[str, Any]] = []
    for row in connection.execute(
        "SELECT capture_id, mission_id, executive_epoch_id, capture_kind "
        "FROM raw_capture ORDER BY capture_id"
    ):
        capture_id = str(row["capture_id"])
        origins = auxiliary_origins.get(
            (
                AuxiliaryTable.RAW_CAPTURE,
                (("capture_id", capture_id),),
            ),
            [],
        )
        if len(origins) != 1:
            raise WorkspaceIntegrityError(
                "direct recovery raw capture lacks one authoritative journal origin"
            )
        raw_capture_origins.append(
            {
                "capture_id": capture_id,
                "mission_id": str(row["mission_id"]),
                "executive_epoch_id": (
                    None
                    if row["executive_epoch_id"] is None
                    else str(row["executive_epoch_id"])
                ),
                "capture_kind": str(row["capture_kind"]),
                "project_commit": origins[0],
            }
        )

    terminal_epochs: list[Mapping[str, Any]] = []
    for row in connection.execute(
        "SELECT executive_epoch_id, event_ordinal, mission_id, event_kind, "
        "project_commit_no FROM executive_epoch_event "
        "ORDER BY executive_epoch_id, event_ordinal"
    ):
        event_key = (
            ("executive_epoch_id", str(row["executive_epoch_id"])),
            ("event_ordinal", int(row["event_ordinal"])),
        )
        origins = auxiliary_origins.get(
            (AuxiliaryTable.EXECUTIVE_EPOCH_EVENT, event_key),
            [],
        )
        if len(origins) != 1 or origins[0] != int(row["project_commit_no"]):
            raise WorkspaceIntegrityError(
                "direct recovery Executive Epoch event lacks one authoritative journal origin"
            )
        if str(row["event_kind"]) in {
            "checkpointed",
            "failed_before_checkpoint",
        }:
            terminal_epochs.append(
                {
                    "executive_epoch_id": str(row["executive_epoch_id"]),
                    "mission_id": str(row["mission_id"]),
                    "terminal_kind": str(row["event_kind"]),
                    "project_commit": int(row["project_commit_no"]),
                }
            )

    retained_history: list[Mapping[str, Any]] = []
    typed_family = {
        IdentityKind.BRANCH: "branches",
        IdentityKind.CANDIDATE: "candidates",
        IdentityKind.STRATEGY: "strategies",
        IdentityKind.CONTEXT: "contexts",
    }
    for (kind, identity), history in typed_history.items():
        family = typed_family.get(kind)
        if family is None:
            continue
        for item in history:
            revision = int(item["revision"])
            retained_history.append(
                {
                    "source_family": family,
                    "identity": identity,
                    "revision": revision,
                    "project_commit": int(item["project_commit"]),
                    "payload_digest": typed_revision_digests[(kind, identity, revision)],
                }
            )
    for kind, identity, revision in sorted(
        inert_retained_revisions,
        key=lambda item: (item[0].value, item[1], item[2]),
    ):
        family = typed_family.get(kind)
        if family is None:
            raise WorkspaceIntegrityError(
                "direct recovery inert retained revision has no historical family"
            )
        retained_history.append(
            {
                "source_family": family,
                "identity": identity,
                "revision": revision,
                # The authenticated cutover source proves this revision existed
                # before journaled project commits. It remains inert history and
                # is never reintroduced into head_history or current authority.
                "project_commit": 0,
                "payload_digest": typed_revision_digests[(kind, identity, revision)],
            }
        )
    for evidence_id, history in evidence_history.items():
        for item in history:
            revision = int(item["revision"])
            retained_history.append(
                {
                    "source_family": "evidence",
                    "identity": evidence_id,
                    "revision": revision,
                    "project_commit": int(item["project_commit"]),
                    "payload_digest": evidence_digests[(evidence_id, revision)],
                }
            )
    for capture in raw_capture_origins:
        retained_history.append(
            {
                "source_family": "captures",
                "identity": str(capture["capture_id"]),
                "revision": None,
                "project_commit": int(capture["project_commit"]),
                "payload_digest": None,
            }
        )
    auxiliary_history_families = {
        AuxiliaryTable.RAW_CAPTURE_ARTIFACT: (
            "capture_artifacts",
            ("capture_id", "ordinal"),
        ),
        AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_REVISION: (
            "capture_annotations",
            ("annotation_id", "revision"),
        ),
    }
    for (table, primary_key_items), origins in auxiliary_origins.items():
        family_spec = auxiliary_history_families.get(table)
        if family_spec is None:
            continue
        if len(origins) != 1:
            raise WorkspaceIntegrityError(
                "direct recovery retained history has ambiguous journal origins"
            )
        family, required_keys = family_spec
        primary_key = dict(primary_key_items)
        if set(primary_key) != set(required_keys):
            raise WorkspaceIntegrityError(
                "direct recovery retained history primary key has drifted"
            )
        if table is AuxiliaryTable.RAW_CAPTURE_ARTIFACT:
            identity = f"{primary_key['capture_id']}#{int(primary_key['ordinal'])}"
            revision = None
        else:
            identity = str(primary_key["annotation_id"])
            revision = int(primary_key["revision"])
        retained_history.append(
            {
                "source_family": family,
                "identity": identity,
                "revision": revision,
                "project_commit": int(origins[0]),
                "payload_digest": None,
            }
        )

    facts = deep_freeze(
        {
            "observed_project_commit": observed_commit,
            "cut_project_commit": cut_project_commit,
            "head_history": tuple(
                sorted(
                    head_history,
                    key=lambda item: (str(item["kind"]), str(item["identity"])),
                )
            ),
            "retained_history": tuple(
                sorted(
                    retained_history,
                    key=lambda item: (
                        str(item["source_family"]),
                        str(item["identity"]),
                        -1 if item["revision"] is None else int(item["revision"]),
                    ),
                )
            ),
            "raw_capture_origins": tuple(raw_capture_origins),
            "terminal_epochs": tuple(terminal_epochs),
            "post_cut_transitions": tuple(post_cut_transitions),
        }
    )
    legacy_prefix_keys = inert_retained_revisions | {
        (kind, identity, item["revision"])
        for (kind, identity), history in typed_history.items()
        for item in history if item["project_commit"] == 0
    }
    journal_index.legacy_prefix_digests = MappingProxyType({
        key: typed_revision_digests[key] for key in legacy_prefix_keys
    })
    if cut_project_commit is None:
        journal_index.complete_recovery_facts = facts
    return facts


def _annotation_head_at_journal(
    connection: sqlite3.Connection,
    *,
    journal_index: _ValidatedJournalIndex,
    journal: _ValidatedTransitionJournalRow,
    annotation_id: str,
) -> Mapping[str, Any]:
    """Reconstruct a mutable head from its exact immutable revision at that write."""

    key = (int(journal.row["project_commit_no"]), annotation_id)
    if key in journal_index.annotation_head_projections:
        return journal_index.annotation_head_projections[key]
    references = journal_index.annotation_revisions.get(key, ())
    if len(references) != 1:
        raise WorkspaceIntegrityError("annotation head requires one exact journaled revision")
    reference = references[0]
    primary_key = reference["primary_key"]
    if set(primary_key) != {"annotation_id", "revision"} or type(primary_key["revision"]) is not int:
        raise WorkspaceIntegrityError("annotation revision origin has a stale primary key")
    row = connection.execute(
        "SELECT * FROM capture_scope_annotation_revision WHERE annotation_id = ? AND revision = ?",
        (annotation_id, primary_key["revision"]),
    ).fetchone()
    if row is None:
        raise WorkspaceIntegrityError("journaled annotation revision is absent")
    spec = _ROOT6_AUXILIARY_SPECS[AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_REVISION]
    actual_digest = _row_digest(AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_REVISION.value,
        {column: row[column] for column in spec.columns})
    predecessor = row["predecessor_revision"]
    semantic_payload = {
        "annotation_id": str(row["annotation_id"]),
        "capture_id": str(row["capture_id"]),
        "exact_scope": loads_strict_json_object(str(row["exact_scope_json"])),
        "lifecycle": str(row["lifecycle"]),
    }
    if (
        str(row["row_digest"]) != actual_digest or reference.get("row_digest") != actual_digest
        or str(row["payload_digest"]) != canonical_payload(semantic_payload).sha256
        or int(row["revision"]) != (1 if predecessor is None else int(predecessor) + 1)
        or str(row["created_actor"]) != str(journal.row["actor"])
        or str(row["created_at"]) != str(journal.row["created_at"])
    ):
        raise WorkspaceIntegrityError("annotation historical head revision binding mismatch")
    projection = MappingProxyType({
        "annotation_id": annotation_id, "revision": int(row["revision"]),
        "payload_digest": str(row["payload_digest"]), "project_commit_no": key[0],
    })
    journal_index.annotation_head_projections[key] = projection
    return projection


def _validate_root6_retained_auxiliary_rows(
    connection: sqlite3.Connection,
    *,
    journal_index: _ValidatedJournalIndex,
    recovery_facts: Mapping[str, Any],
    source_commit_no: int | None,
    root5_cutover_project_commit: int | None,
) -> None:
    """Audit all current auxiliary bytes and the migrated root5 inventory cut."""

    source_auxiliary: list[dict[str, Any]] = []
    evidence_histories = {
        str(history["identity"]): history["revisions"]
        for history in recovery_facts["head_history"] if history["kind"] == "evidence"
    }
    annotation_heads_seen: set[str] = set()
    for table, spec in _ROOT6_AUXILIARY_SPECS.items():
        columns = spec.columns + (("row_digest",) if spec.stored_row_digest else ())
        for row in connection.execute(
            f"SELECT {', '.join(columns)} FROM {table.value} ORDER BY {', '.join(spec.primary_key)}"
        ):
            if table is AuxiliaryTable.EVIDENCE_ITEM_HEAD:
                evidence_id = str(row["evidence_id"])
                history = evidence_histories.get(evidence_id, ())
                if not history:
                    raise WorkspaceIntegrityError("Evidence head has no journaled advancement history")
                latest = history[-1]
                revision = connection.execute(
                    "SELECT payload_digest FROM evidence_item_revision WHERE evidence_id = ? AND revision = ?",
                    (evidence_id, latest["revision"]),
                ).fetchone()
                if revision is None or dict(row) != {
                    "evidence_id": evidence_id, "revision": int(latest["revision"]),
                    "payload_digest": str(revision["payload_digest"]),
                    "project_commit_no": int(latest["project_commit"]),
                }:
                    raise WorkspaceIntegrityError("Evidence head does not equal its exact latest journal projection")
                at_source = None if source_commit_no is None else next((
                    item for item in reversed(history) if int(item["project_commit"]) <= source_commit_no
                ), None)
                if at_source is not None:
                    source_revision = connection.execute(
                        "SELECT payload_digest FROM evidence_item_revision WHERE evidence_id = ? AND revision = ?",
                        (evidence_id, at_source["revision"]),
                    ).fetchone()
                    if source_revision is None:
                        raise WorkspaceIntegrityError("root6 source Evidence revision is absent")
                    source_auxiliary.append({"table": table.value, "values": {
                        "evidence_id": evidence_id, "revision": int(at_source["revision"]),
                        "payload_digest": str(source_revision["payload_digest"]),
                        "project_commit_no": int(at_source["project_commit"]),
                    }})
                continue
            key = (table.value, canonical_json_bytes({c: row[c] for c in spec.primary_key}))
            origins = journal_index.auxiliary_origins.get(key, ())
            if table is AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_HEAD:
                annotation_id = str(row["annotation_id"])
                annotation_heads_seen.add(annotation_id)
                if not origins:
                    raise WorkspaceIntegrityError("annotation head has no retained journal origin")
                latest_projection = None
                source_projection = None
                for expected_revision, (item, reference) in enumerate(origins, start=1):
                    projection = _annotation_head_at_journal(
                        connection, journal_index=journal_index, journal=item, annotation_id=annotation_id,
                    )
                    if projection["revision"] != expected_revision or reference != {
                        "table": table.value, "primary_key": {"annotation_id": annotation_id},
                        "row_digest": _row_digest(table.value, projection),
                    }:
                        raise WorkspaceIntegrityError("annotation historical head advancement is invalid")
                    latest_projection = projection
                    if source_commit_no is not None and int(projection["project_commit_no"]) <= source_commit_no:
                        source_projection = projection
                if dict(row) != dict(latest_projection):
                    raise WorkspaceIntegrityError("annotation current head differs from its exact latest journal projection")
                if source_projection is not None:
                    source_auxiliary.append({"table": table.value, "values": dict(source_projection)})
                continue
            if not origins and source_commit_no is None:
                raise WorkspaceIntegrityError(f"{table.value} has no retained journal origin")
            for item, reference in origins:
                origin_specs = _auxiliary_specs_for_journal(
                    item, current_root_digest_version=6,
                    current_specs=_ROOT6_AUXILIARY_SPECS,
                    root5_cutover_project_commit=root5_cutover_project_commit,
                )
                origin_spec = origin_specs.get(table)
                if origin_spec is None:
                    raise WorkspaceIntegrityError("retained auxiliary origin names a retired table")
                actual = _row_digest(table.value, {c: row[c] for c in origin_spec.columns})
                if reference.get("row_digest") != actual or (
                    origin_spec.stored_row_digest and str(row["row_digest"]) != actual
                ):
                    raise WorkspaceIntegrityError("retained auxiliary row differs from its journal origin")
            if source_commit_no is not None and table in _ROOT5_AUXILIARY_SPECS and (
                not origins or min(int(item.row["project_commit_no"]) for item, _ in origins) <= source_commit_no
            ):
                source_auxiliary.append({
                    "table": table.value,
                    "values": {column: row[column] for column in columns},
                })
    if (
        annotation_heads_seen != {annotation_id for _, annotation_id in journal_index.annotation_revisions}
        or set(journal_index.annotation_revisions) != set(journal_index.annotation_head_projections)
    ):
        raise WorkspaceIntegrityError("annotation revision and head advancement histories differ")
    if source_commit_no is None:
        if connection.execute("SELECT 1 FROM workspace_root_transition_retained_head LIMIT 1").fetchone():
            raise WorkspaceIntegrityError("fresh root6 genesis has a nonempty retained-head projection")
        return
    source_commit = journal_index.commits.get(source_commit_no)
    if source_commit is None:
        raise WorkspaceIntegrityError("root6 transition source commit is missing")
    source_heads: list[dict[str, Any]] = []
    retained_members = []
    transition_row = connection.execute(
        "SELECT transition_id FROM workspace_root_contract_transition WHERE target_schema_version = 10"
    ).fetchone()
    if transition_row is None:
        raise WorkspaceIntegrityError("retained-head audit has no schema10 transition")
    for history in recovery_facts["head_history"]:
        if history["kind"] == "evidence":
            continue
        at_source = next((
            item for item in reversed(history["revisions"])
            if int(item["project_commit"]) <= source_commit_no
        ), None)
        if at_source is None:
            continue
        kind = IdentityKind(history["kind"])
        row = connection.execute(
            f"SELECT * FROM {_REVISION_TABLES[kind][0]} WHERE object_id = ? AND revision = ?",
            (history["identity"], at_source["revision"]),
        ).fetchone()
        if row is None:
            raise WorkspaceIntegrityError("root6 source owner revision is missing")
        source_heads.append({
            "kind": kind.value, "object_id": history["identity"],
            "revision": int(at_source["revision"]), "payload_digest": str(row["payload_digest"]),
        })
        if int(at_source["project_commit"]) == 0:
            retained_members.append(_retained_head_member(
                str(transition_row["transition_id"]), TypedWorkspaceId(kind, str(history["identity"])), row,
            ))
    source_body = {
        "project_id": journal_index.project_id,
        "canonical_authority_digest": str(source_commit["canonical_authority_digest"]),
        "heads": sorted(source_heads, key=lambda item: (item["kind"], item["object_id"])),
        "auxiliary_rows": source_auxiliary,
        "root_digest_version": 5,
        "operating_mode": "mission_runtime",
        "execution_contract": _ROOT5_EXECUTION_CONTRACT,
        "schema_contract": {
            "schema_version": 9,
            "migration_set_digest": migration_set_digest(tuple(m for m in load_migrations() if m.version <= 9)),
            "schema_object_digest": _expected_schema_object_digest_for_version(9),
        },
    }
    if _digest(canonical_json_bytes(source_body)) != str(source_commit["root_digest"]):
        raise WorkspaceIntegrityError("root6 historical root5 source inventory commitment mismatch")
    # The source reconstruction above is the authority for the exact set,
    # including bindings whose heads have since advanced. Never derive it from
    # the current projection or silently accept a subset of historical heads.
    transition = _validated_schema_v10_root_transition(
        connection, validated_journals=journal_index.journals,
    )
    root, expected = _retained_head_set(journal_index.project_id, retained_members)
    actual = tuple(dict(row) for row in connection.execute(
        "SELECT * FROM workspace_root_transition_retained_head ORDER BY kind, object_id"
    ))
    if (root != transition.retained_head_root or len(expected) != transition.retained_head_count
        or actual != expected):
        raise WorkspaceIntegrityError("retained-head projection differs from the exact root5 migration source")
    for binding in actual:
        _validate_retained_head_proof(journal_index.project_id, binding, root=root, count=len(expected))


def _journaled_auxiliary_origin(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    table: AuxiliaryTable,
    row_values: Mapping[str, Any],
    auxiliary_specs: Mapping[AuxiliaryTable, _AuxiliarySpec] = _AUXILIARY_SPECS,
    journal_index: _ValidatedJournalIndex | None = None,
    project_commit_no: int | None = None,
) -> _JournaledAuxiliaryOrigin:
    """Recover one immutable auxiliary row's exact authority-at-write."""

    spec = auxiliary_specs[table]
    if set(row_values) != set(spec.columns):
        raise WorkspaceIntegrityError(
            f"{table.value} origin lookup does not contain its exact row"
        )
    primary_key = {column: row_values[column] for column in spec.primary_key}
    expected_reference = {
        "table": table.value,
        "primary_key": primary_key,
        "row_digest": _row_digest(table.value, row_values),
    }
    if journal_index is not None and (
        journal_index.connection is not connection or journal_index.project_id != project_id
    ):
        raise WorkspaceIntegrityError("auxiliary origin index belongs to another snapshot")
    if journal_index is None and project_commit_no is None:
        journal_index = _validated_journal_index(connection, project_id=project_id)
    if journal_index is not None:
        candidates = journal_index.auxiliary_origins.get(
            (table.value, canonical_json_bytes(primary_key)), ()
        )
    else:
        rows = tuple(connection.execute(
            "SELECT * FROM transition_journal WHERE project_commit_no = ?",
            (project_commit_no,),
        ))
        if len(rows) != 1:
            raise WorkspaceIntegrityError("auxiliary origin has no exact transition")
        predecessor = connection.execute(
            "SELECT transition_head_digest FROM project_commit WHERE commit_no = ?",
            (int(project_commit_no) - 1,),
        ).fetchone()
        if predecessor is None:
            raise WorkspaceIntegrityError("auxiliary origin transition predecessor is absent")
        item = _validated_transition_journal_row(
            rows[0], project_id=project_id,
            expected_sequence=int(project_commit_no),
            predecessor_digest=predecessor["transition_head_digest"],
        )
        candidates = tuple(
            (item, reference) for reference in item.auxiliary_writes
            if isinstance(reference, Mapping) and reference.get("table") == table.value
            and reference.get("primary_key") == primary_key
        )
    matches: list[_JournaledAuxiliaryOrigin] = []
    for validated_journal, reference in candidates:
        journal = validated_journal.row
        auxiliary = list(validated_journal.auxiliary_writes)
        if reference != expected_reference:
            raise WorkspaceIntegrityError(
                f"{table.value} origin journal does not prove its exact row"
            )
        changed_heads = list(validated_journal.changed_heads)
        if any(not isinstance(item, str) or not item for item in changed_heads):
            raise WorkspaceIntegrityError(
                "auxiliary origin journal dependencies are stale"
            )
        if journal_index is None:
            commit = connection.execute(
                "SELECT project_id, root_digest, canonical_authority_digest, "
                "transition_head_digest, command_id FROM project_commit "
                "WHERE commit_no = ?",
                (int(journal["project_commit_no"]),),
            ).fetchone()
            result = connection.execute(
                "SELECT request_digest, writer_epoch, project_commit_no, "
                "result_json, result_digest FROM command_result WHERE command_id = ?",
                (str(journal["command_id"]),),
            ).fetchone()
        else:
            commit = journal_index.commits.get(int(journal["project_commit_no"]))
            result = journal_index.results.get(str(journal["command_id"]))
        if commit is None or result is None:
            raise WorkspaceIntegrityError(
                "auxiliary origin lacks its exact project commit or command result"
            )
        try:
            result_document = loads_strict_json_object(str(result["result_json"]))
        except (TypeError, ValueError, UnicodeDecodeError) as exc:
            raise WorkspaceIntegrityError(
                "auxiliary origin command result is not strict JSON"
            ) from exc
        authority_digest = str(commit["canonical_authority_digest"])
        if (
            re.fullmatch(r"[0-9a-f]{64}", authority_digest) is None
            or str(commit["project_id"]) != project_id
            or str(commit["transition_head_digest"]) != str(journal["digest_sha256"])
            or str(commit["command_id"]) != str(journal["command_id"])
            or str(result["request_digest"]) != str(journal["request_digest"])
            or int(result["writer_epoch"]) != int(journal["writer_epoch"])
            or int(result["project_commit_no"]) != int(journal["project_commit_no"])
            or _digest(str(result["result_json"]).encode("utf-8"))
            != str(result["result_digest"])
            or set(result_document)
            != {
                "result",
                "project_commit",
                "root_digest",
                "transition_digest",
                "changed_heads",
                "auxiliary_writes_digest",
                "evidence_head_advances_digest",
                "auxiliary_write_count",
                "canonical_effect",
            }
            or result_document["project_commit"] != int(journal["project_commit_no"])
            or result_document["root_digest"] != str(commit["root_digest"])
            or result_document["transition_digest"] != str(journal["digest_sha256"])
            or result_document["changed_heads"] != changed_heads
            or result_document["auxiliary_writes_digest"]
            != str(journal["auxiliary_writes_digest"])
            or result_document["evidence_head_advances_digest"]
            != str(journal["evidence_head_advances_digest"])
            or result_document["auxiliary_write_count"] != len(auxiliary)
            or result_document["canonical_effect"] != str(journal["canonical_effect"])
        ):
            raise WorkspaceIntegrityError(
                "auxiliary origin project commit or command result is stale"
            )
        matches.append(
            _JournaledAuxiliaryOrigin(
                project_commit_no=int(journal["project_commit_no"]),
                command_id=str(journal["command_id"]),
                command_kind=str(journal["command_kind"]),
                canonical_authority_digest=authority_digest,
                canonical_effect=str(journal["canonical_effect"]),
            )
        )
    if len(matches) != 1:
        raise WorkspaceIntegrityError(
            f"{table.value} requires one exact journaled origin"
        )
    return matches[0]


def _validated_persisted_closure_authority_at_write(
    connection: sqlite3.Connection,
    *,
    closure_id: str,
    auxiliary_specs: Mapping[AuxiliaryTable, _AuxiliarySpec] = _AUXILIARY_SPECS,
    journal_index: _ValidatedJournalIndex | None = None,
    project_commit_no: int | None = None,
) -> _PersistedClosureAuthorityAtWrite:
    """Validate one persisted closure and return only its immutable write origin."""

    if not isinstance(closure_id, str) or not closure_id:
        raise WorkspaceIntegrityError("persisted closure identity is required")
    metadata = connection.execute(
        "SELECT * FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    closure_row = connection.execute(
        "SELECT * FROM closure_manifest WHERE closure_id = ?",
        (closure_id,),
    ).fetchone()
    if metadata is None or closure_row is None:
        raise WorkspaceIntegrityError(
            "persisted closure or workspace metadata is absent"
        )
    try:
        contract = loads_strict_json_object(str(closure_row["contract_json"]))
        manifest = closure_manifest_from_payload(contract)
        persisted_members = loads_strict_json(str(closure_row["members_json"]))
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise WorkspaceIntegrityError(
            "persisted closure is not one strict manifest"
        ) from exc
    expected_members = [member.to_payload() for member in manifest.members]
    if (
        manifest.closure_id != closure_id
        or str(closure_row["root_kind"]) != manifest.root.target_kind
        or str(closure_row["root_digest"]) != manifest.manifest_sha256
        or canonical_json_bytes(contract).decode("utf-8")
        != str(closure_row["contract_json"])
        or canonical_json_bytes(persisted_members)
        != canonical_json_bytes(expected_members)
    ):
        raise WorkspaceIntegrityError(
            "persisted closure does not bind its exact manifest"
        )
    closure_values = {
        column: closure_row[column]
        for column in auxiliary_specs[AuxiliaryTable.CLOSURE_MANIFEST].columns
    }
    if (
        project_commit_no is None and journal_index is None
        and "root_digest_version" in metadata.keys()
        and int(metadata["root_digest_version"]) == 6
        and manifest.root.relation == "evidence"
        and manifest.root.target_kind == "evidence"
        and manifest.root.target_id.startswith(_PURPORTED_COMPLETE_EVIDENCE_PREFIX)
    ):
        # The active native closure writer is the immutable Candidate A1
        # projection. Its canonical closure and revision-one Evidence are
        # written together, so its verified head locates the exact origin.
        # Other retained legacy closure families keep their historical lookup.
        package_digest = manifest.root.target_id.removeprefix(_PURPORTED_COMPLETE_EVIDENCE_PREFIX)
        if re.fullmatch(r"[0-9a-f]{64}", package_digest) is None:
            raise WorkspaceIntegrityError("native A1 closure root has no exact package identity")
        route_ids = _candidate_a1_route_ids(package_digest)
        if manifest.root.target_revision != 1 or closure_id != route_ids.closure_id:
            raise WorkspaceIntegrityError("native A1 closure differs from its exact Evidence lineage")
        head = _validated_evidence_head_from_connection(connection, route_ids.evidence_id)
        if head is None or int(head["revision"]) != 1:
            raise WorkspaceIntegrityError("native A1 closure has no exact revision-one Evidence head")
        project_commit_no = int(head["project_commit_no"])
    origin = _journaled_auxiliary_origin(
        connection,
        project_id=str(metadata["project_id"]),
        table=AuxiliaryTable.CLOSURE_MANIFEST,
        row_values=closure_values,
        auxiliary_specs=auxiliary_specs,
        journal_index=journal_index,
        project_commit_no=project_commit_no,
    )
    if (
        origin.canonical_effect != "none"
        or canonical_payload(manifest.canonical_pre_state).sha256
        != origin.canonical_authority_digest
    ):
        raise WorkspaceIntegrityError(
            "persisted closure has no exact authority-at-write"
        )
    return _PersistedClosureAuthorityAtWrite(
        closure_id=closure_id,
        closure_digest=manifest.manifest_sha256,
        project_commit_no=origin.project_commit_no,
        command_id=origin.command_id,
        command_kind=origin.command_kind,
        canonical_authority_digest=origin.canonical_authority_digest,
        canonical_effect=origin.canonical_effect,
    )


def _expected_state(
    metadata: sqlite3.Row,
    *,
    expected_project_commit: int,
    expected_root_digest: str,
    expected_canonical_authority_digest: str,
) -> None:
    if not isinstance(expected_project_commit, int) or isinstance(
        expected_project_commit, bool
    ):
        raise TypeError("expected_project_commit is required and must be an integer")
    if int(metadata["current_project_commit"]) != expected_project_commit:
        raise StaleCommandError("expected project commit is stale")
    if str(metadata["current_root_digest"]) != expected_root_digest:
        raise StaleCommandError("expected project root digest is stale")
    if (
        str(metadata["canonical_authority_digest"])
        != expected_canonical_authority_digest
    ):
        raise StaleCommandError("expected canonical authority digest is stale")


def _reject_nonterminal_canonical_transaction(
    connection: sqlite3.Connection,
    *,
    operation: str,
) -> None:
    row = connection.execute(
        "SELECT transaction_id, lifecycle FROM admission_canonical_transaction "
        "WHERE lifecycle IN ('pending', 'applied') ORDER BY transaction_id LIMIT 1"
    ).fetchone()
    if row is not None:
        raise WorkspaceIntegrityError(
            f"{operation} is fenced by nonterminal canonical Admission transaction "
            f"{row['transaction_id']} ({row['lifecycle']})"
        )


_WRITER_DIGEST_COLUMNS = (
    "epoch",
    "project_id",
    "owner",
    "lifecycle",
    "creation_basis",
    "predecessor_epoch",
    "takeover_evidence_json",
    "created_at",
    "closed_at",
)

_REVISION_DIGEST_COLUMNS = (
    "object_id",
    "revision",
    "payload_json",
    "payload_digest",
    "predecessor_revision",
    "created_actor",
    "created_session_id",
    "created_evidence_id",
    "authorization_json",
    "terminal_history_json",
    "created_at",
)

_MISSION_SNAPSHOT_DIGEST_COLUMNS = (
    "project_commit_no",
    "project_id",
    "bundle_digest",
    "bundle_json",
    "source_kind",
    "created_at",
)


def _verify_historical_schema6_snapshot(
    connection: sqlite3.Connection,
) -> SchemaVerification:
    """Verify the one historical Store generation used by the recovery bridge."""

    if connection.in_transaction:
        raise WorkspaceSchemaError(
            "historical schema6 integrity requires a transaction-free snapshot"
        )
    attached = tuple(connection.execute("PRAGMA database_list"))
    attached_names = tuple(str(row[1]) for row in attached)
    if attached_names not in {("main",), ("main", "temp")}:
        raise WorkspaceSchemaError(
            "historical schema6 integrity forbids attached databases"
        )
    if int(connection.execute("SELECT COUNT(*) FROM sqlite_temp_master").fetchone()[0]):
        raise WorkspaceSchemaError(
            "historical schema6 integrity forbids temporary schema shadows"
        )
    profile = connection_profile(connection)
    if (
        not profile.foreign_keys
        or profile.journal_mode != "delete"
        or profile.synchronous != 2
        or not _has_sealed_compatible_busy_retry_profile(profile)
        or profile.trusted_schema
    ):
        raise WorkspaceSchemaError(
            "historical schema6 sealed-snapshot profile is invalid"
        )
    migrations = tuple(item for item in load_migrations() if item.version <= 6)
    if tuple(item.version for item in migrations) != tuple(range(1, 7)):
        raise WorkspaceSchemaError("historical schema6 authority is not registered")
    expected_history = {
        item.version: (item.name, item.digest_sha256) for item in migrations
    }
    actual_history = {
        int(row["version"]): (str(row["name"]), str(row["digest_sha256"]))
        for row in connection.execute(
            "SELECT version, name, digest_sha256 FROM schema_migration ORDER BY version"
        )
    }
    version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    object_digest = schema_object_digest(connection)
    if (
        version != 6
        or actual_history != expected_history
        or object_digest != _expected_schema_object_digest_for_version(6)
    ):
        raise WorkspaceSchemaError(
            "historical schema6 snapshot differs from registered authority"
        )
    integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
    violations = tuple(
        tuple(row) for row in connection.execute("PRAGMA foreign_key_check")
    )
    if integrity != "ok" or violations:
        raise WorkspaceSchemaError(
            "historical schema6 snapshot failed SQLite integrity"
        )
    return SchemaVerification(
        schema_version=6,
        migration_digest=migration_set_digest(migrations),
        schema_object_digest=object_digest,
        integrity_check=integrity,
        foreign_key_violations=violations,
        connection_profile=profile,
    )


def _verify_historical_schema7_snapshot(
    connection: sqlite3.Connection,
) -> SchemaVerification:
    """Verify retained schema7/root4 bytes without treating them as current."""

    if connection.in_transaction:
        raise WorkspaceSchemaError(
            "historical schema7 integrity requires a transaction-free snapshot"
        )
    attached = tuple(connection.execute("PRAGMA database_list"))
    profile = connection_profile(connection)
    attached_names = tuple(str(row[1]) for row in attached)
    if (
        attached_names not in {("main",), ("main", "temp")}
        or int(
            connection.execute("SELECT COUNT(*) FROM sqlite_temp_master").fetchone()[0]
        )
        or not profile.foreign_keys
        or profile.journal_mode != "delete"
        or profile.synchronous != 2
        or not _has_sealed_compatible_busy_retry_profile(profile)
        or profile.trusted_schema
    ):
        raise WorkspaceSchemaError(
            "historical schema7 sealed-snapshot profile is invalid"
        )
    migrations = tuple(item for item in load_migrations() if item.version <= 7)
    expected_history = {
        item.version: (item.name, item.digest_sha256) for item in migrations
    }
    actual_history = {
        int(row["version"]): (str(row["name"]), str(row["digest_sha256"]))
        for row in connection.execute(
            "SELECT version, name, digest_sha256 FROM schema_migration ORDER BY version"
        )
    }
    version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    object_digest = schema_object_digest(connection)
    integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
    violations = tuple(
        tuple(row) for row in connection.execute("PRAGMA foreign_key_check")
    )
    if (
        tuple(item.version for item in migrations) != tuple(range(1, 8))
        or version != 7
        or actual_history != expected_history
        or object_digest != _expected_schema_object_digest_for_version(7)
        or integrity != "ok"
        or violations
    ):
        raise WorkspaceSchemaError(
            "historical schema7 snapshot differs from registered authority"
        )
    return SchemaVerification(
        schema_version=7,
        migration_digest=migration_set_digest(migrations),
        schema_object_digest=object_digest,
        integrity_check=integrity,
        foreign_key_violations=violations,
        connection_profile=profile,
    )


def _verify_historical_schema8_snapshot(
    connection: sqlite3.Connection,
) -> SchemaVerification:
    """Verify retained schema8/root4 bytes without treating them as current."""

    if connection.in_transaction:
        raise WorkspaceSchemaError(
            "historical schema8 integrity requires a transaction-free snapshot"
        )
    attached = tuple(connection.execute("PRAGMA database_list"))
    profile = connection_profile(connection)
    attached_names = tuple(str(row[1]) for row in attached)
    if (
        attached_names not in {("main",), ("main", "temp")}
        or int(
            connection.execute("SELECT COUNT(*) FROM sqlite_temp_master").fetchone()[0]
        )
        or not profile.foreign_keys
        or profile.journal_mode != "delete"
        or profile.synchronous != 2
        or not _has_sealed_compatible_busy_retry_profile(profile)
        or profile.trusted_schema
    ):
        raise WorkspaceSchemaError(
            "historical schema8 sealed-snapshot profile is invalid"
        )
    migrations = tuple(item for item in load_migrations() if item.version <= 8)
    expected_history = {
        item.version: (item.name, item.digest_sha256) for item in migrations
    }
    actual_history = {
        int(row["version"]): (str(row["name"]), str(row["digest_sha256"]))
        for row in connection.execute(
            "SELECT version, name, digest_sha256 FROM schema_migration ORDER BY version"
        )
    }
    version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    object_digest = schema_object_digest(connection)
    integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
    violations = tuple(
        tuple(row) for row in connection.execute("PRAGMA foreign_key_check")
    )
    if (
        tuple(item.version for item in migrations) != tuple(range(1, 9))
        or version != 8
        or actual_history != expected_history
        or object_digest != _expected_schema_object_digest_for_version(8)
        or integrity != "ok"
        or violations
    ):
        raise WorkspaceSchemaError(
            "historical schema8 snapshot differs from registered authority"
        )
    return SchemaVerification(
        schema_version=8,
        migration_digest=migration_set_digest(migrations),
        schema_object_digest=object_digest,
        integrity_check=integrity,
        foreign_key_violations=violations,
        connection_profile=profile,
    )


def _writer_digest(values: Mapping[str, Any]) -> str:
    return _row_digest(
        "writer_epoch",
        {column: values[column] for column in _WRITER_DIGEST_COLUMNS},
    )


def _validated_writer_epoch_tail(
    connection: sqlite3.Connection,
    *,
    project_id: str,
) -> sqlite3.Row | None:
    """Validate only the writer row whose epoch will become the predecessor."""

    row = connection.execute(
        "SELECT * FROM writer_epoch ORDER BY epoch DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    try:
        epoch = int(row["epoch"])
        predecessor = row["predecessor_epoch"]
        takeover = row["takeover_evidence_json"]
        if takeover is not None:
            decoded_takeover = loads_strict_json(str(takeover))
            if canonical_json_bytes(decoded_takeover).decode("utf-8") != str(takeover):
                raise ValueError("takeover evidence is not canonical")
        values = {column: row[column] for column in _WRITER_DIGEST_COLUMNS}
        if (
            epoch < 1
            or str(row["project_id"]) != project_id
            or not isinstance(row["owner"], str)
            or not row["owner"]
            or str(row["lifecycle"])
            not in {"active", "draining", "quiesced", "revoked"}
            or (predecessor is None) != (epoch == 1)
            or (predecessor is not None and int(predecessor) != epoch - 1)
            or _writer_digest(values) != str(row["row_digest"])
        ):
            raise ValueError("writer tail fields or digest are invalid")
    except (KeyError, TypeError, ValueError, UnicodeDecodeError) as exc:
        raise WorkspaceIntegrityError("writer epoch tail is corrupt") from exc
    return row


class WorkspaceStore:
    """One project-bound, epoch-fenced workspace persistence API."""

    def __init__(
        self,
        paths: WorkspacePaths,
        project_id: str,
        *,
        clock: Callable[[], str] = _utc_now,
        observer: WorkspaceObserver = NOOP_WORKSPACE_OBSERVER,
        observation_environment: ObservationEnvironment = ObservationEnvironment.LOCAL,
    ) -> None:
        self.paths = paths
        self.project_id = _require_text(project_id, "project_id")
        self._clock = clock
        self._observer = observer
        self._observation_environment = ObservationEnvironment(observation_environment)
        self._checkpoint_write_connection: ContextVar[sqlite3.Connection | None] = (
            ContextVar(
                f"workspace-checkpoint-write:{id(self)}",
                default=None,
            )
        )
        self._direct_recovery_read_connection: ContextVar[sqlite3.Connection | None] = (
            ContextVar(
                f"workspace-direct-recovery-read:{id(self)}",
                default=None,
            )
        )

    def _observe_event(
        self,
        kind: EventKind,
        attributes: Mapping[str, Any],
        *,
        level: ObservationLevel = ObservationLevel.INFO,
    ) -> bool:
        return emit_event_safely(
            self._observer,
            kind=kind,
            occurred_at=_utc_now(),
            level=level,
            environment=self._observation_environment,
            attributes=attributes,
        )

    def _observe_metric(
        self,
        kind: MetricKind,
        value: float | int,
        attributes: Mapping[str, Any],
    ) -> bool:
        return observe_metric_safely(
            self._observer,
            kind=kind,
            value=value,
            occurred_at=_utc_now(),
            environment=self._observation_environment,
            attributes=attributes,
        )

    @classmethod
    def initialize(
        cls,
        paths: WorkspacePaths,
        *,
        project_id: str,
        canonical_authority: Mapping[str, Any],
        actor: str,
        clock: Callable[[], str] = _utc_now,
        observer: WorkspaceObserver = NOOP_WORKSPACE_OBSERVER,
        observation_environment: ObservationEnvironment = ObservationEnvironment.LOCAL,
    ) -> "WorkspaceStore":
        """Explicitly initialize one inactive offline workspace."""

        return cls._initialize_offline_store(
            paths,
            project_id=project_id,
            canonical_authority=canonical_authority,
            actor=actor,
            clock=clock,
            observer=observer,
            observation_environment=observation_environment,
            operating_mode="inactive_foundation",
            root_digest_version=1,
        )

    @classmethod
    def _initialize_offline_store(
        cls,
        paths: WorkspacePaths,
        *,
        project_id: str,
        canonical_authority: Mapping[str, Any],
        actor: str,
        clock: Callable[[], str] = _utc_now,
        observer: WorkspaceObserver = NOOP_WORKSPACE_OBSERVER,
        observation_environment: ObservationEnvironment = ObservationEnvironment.LOCAL,
        operating_mode: str,
        root_digest_version: int,
        revalidate_authority: Callable[[], None] | None = None,
    ) -> "WorkspaceStore":
        """Private common genesis core for one validated offline workspace."""

        actor = _require_text(actor, "actor")
        if (operating_mode, root_digest_version) not in {
            ("inactive_foundation", 1),
            ("mission_runtime", 6),
        }:
            raise ValueError("unsupported private workspace operating-mode binding")
        authority = canonical_payload(canonical_authority)
        paths.revalidate_physical()
        if paths.database.exists():
            raise WorkspaceAlreadyInitializedError(
                f"workspace database already exists: {paths.database}"
            )
        paths.root.mkdir(parents=True, exist_ok=True)
        for directory in (
            paths.cas_sha256,
            paths.staging,
            paths.backups,
            paths.recovery,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        # Bind the store to the created directory's physical device/inode, not
        # merely to the pre-creation lexical path.
        paths = WorkspacePaths.from_root(paths.root)
        paths.revalidate_physical(require_root=True)

        store = cls(
            paths,
            project_id,
            clock=clock,
            observer=observer,
            observation_environment=observation_environment,
        )
        now = clock()
        capability = _genesis_migration_capability(
            paths.database,
            root_identity=paths.root_identity,
        )
        paths.revalidate_physical(require_root=True)
        connection = _connect_workspace(paths.database)
        try:
            _apply_migrations(connection, applied_at=now, capability=capability)
            connection.execute("BEGIN IMMEDIATE")
            try:
                if revalidate_authority is not None:
                    revalidate_authority()
                    authority = canonical_payload(canonical_authority)
                root_digest = store._head_root_digest(
                    connection,
                    canonical_authority_digest=authority.sha256,
                    root_digest_version=root_digest_version,
                    operating_mode=operating_mode,
                )
                connection.execute(
                    "INSERT INTO workspace_metadata("
                    "singleton, project_id, application_version, schema_version, root_identity, "
                    "lifecycle, canonical_authority_json, canonical_authority_digest, "
                    "current_writer_epoch, current_project_commit, current_root_digest, "
                    "transition_head_digest, created_at, updated_at, operating_mode, "
                    "root_digest_version"
                    ") VALUES (1, ?, ?, ?, ?, 'offline', ?, ?, NULL, 0, ?, NULL, ?, ?, ?, ?)",
                    (
                        store.project_id,
                        APPLICATION_VERSION,
                        SCHEMA_VERSION,
                        paths.root_identity,
                        authority.text,
                        authority.sha256,
                        root_digest,
                        now,
                        now,
                        operating_mode,
                        root_digest_version,
                    ),
                )
                connection.execute(
                    "INSERT INTO project_commit("
                    "commit_no, project_id, root_digest, canonical_authority_digest, "
                    "transition_head_digest, command_id, created_by, created_at"
                    ") VALUES (0, ?, ?, ?, NULL, NULL, ?, ?)",
                    (store.project_id, root_digest, authority.sha256, actor, now),
                )
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
            verify_schema(connection)
        except BaseException:
            connection.close()
            raise
        connection.close()
        paths.revalidate_physical(require_root=True, require_database=True)
        store.verify_integrity()
        store._observe_event(
            EventKind.PROJECT_COMMITTED,
            {
                "project_id": store.project_id,
                "project_commit": 0,
                "root_digest": root_digest,
                "status": "initialized",
            },
        )
        return store

    @classmethod
    def initialize_direct_mission_workspace(
        cls,
        paths: WorkspacePaths,
        *,
        project_id: str,
        canonical_snapshot: CanonicalStateSnapshot,
        actor: str,
        clock: Callable[[], str] = _utc_now,
        observer: WorkspaceObserver = NOOP_WORKSPACE_OBSERVER,
        observation_environment: ObservationEnvironment = ObservationEnvironment.LOCAL,
    ) -> "WorkspaceStore":
        """Initialize the schema-10/root-6 direct Mission workspace."""

        canonical_authority = _verified_live_canonical_authority(canonical_snapshot)

        def revalidate_authority() -> None:
            current = _verified_live_canonical_authority(canonical_snapshot)
            if (
                canonical_payload(current).sha256
                != canonical_payload(canonical_authority).sha256
            ):
                raise WorkspaceIntegrityError(
                    "direct Mission canonical authority changed during genesis"
                )

        return cls._initialize_offline_store(
            paths,
            project_id=project_id,
            canonical_authority=canonical_authority,
            actor=actor,
            clock=clock,
            observer=observer,
            observation_environment=observation_environment,
            operating_mode="mission_runtime",
            root_digest_version=6,
            revalidate_authority=revalidate_authority,
        )


    @staticmethod
    def validate_direct_mission_genesis_seed(
        seed: Mapping[str, Any],
        *,
        project_id: str,
        mission_id: str,
    ) -> Mapping[str, Any]:
        """Return the exact closed direct-owner seed accepted by fresh genesis."""

        return _validated_direct_mission_genesis_seed(
            seed,
            project_id=project_id,
            mission_id=mission_id,
        )

    def _verify_current_boundary(
        self,
        connection: sqlite3.Connection,
        *,
        schema: SchemaContractVerification | None = None,
    ) -> None:
        """Validate one current boundary with operation-local envelope reuse."""

        cache_scope = _ACTIVE_COMMIT_ENVELOPE_CACHE.get()
        if cache_scope is not None and cache_scope[0] is connection:
            self._verify_current_boundary_cached(connection, schema=schema)
            return
        token = _ACTIVE_COMMIT_ENVELOPE_CACHE.set((connection, {}))
        try:
            self._verify_current_boundary_cached(connection, schema=schema)
        finally:
            _ACTIVE_COMMIT_ENVELOPE_CACHE.reset(token)

    def _verify_current_boundary_cached(
        self,
        connection: sqlite3.Connection,
        *,
        schema: SchemaContractVerification | None = None,
    ) -> None:
        """Validate root6's current envelope and exact delta in this snapshot.

        Unaccessed retained rows are intentionally the explicit full audit's
        responsibility. No successful-open flag authorizes later row reads.
        """
        try:
            if schema is None:
                schema = verify_schema_contract(connection)
            metadata = self._metadata(connection)
            if any(type(metadata[key]) is not int for key in (
                "singleton", "schema_version", "root_digest_version", "current_project_commit",
            )) or (
                metadata["current_writer_epoch"] is not None
                and type(metadata["current_writer_epoch"]) is not int
            ) or any(not isinstance(metadata[key], str) or not metadata[key] for key in (
                "project_id", "application_version", "root_identity", "lifecycle",
                "canonical_authority_json", "canonical_authority_digest", "current_root_digest",
                "created_at", "updated_at", "operating_mode",
            )):
                raise WorkspaceIntegrityError("current metadata is not the strict Store envelope")
            if (
                int(metadata["schema_version"]) != 10
                or int(metadata["root_digest_version"]) != 6
                or str(metadata["operating_mode"]) != "mission_runtime"
                or str(metadata["application_version"]) != APPLICATION_VERSION
                or str(metadata["project_id"]) != self.project_id
                or str(metadata["root_identity"]) != self.paths.root_identity
                or str(metadata["lifecycle"]) not in {
                    "offline", "recovering", "verified_read_only", "takeover_pending",
                    "active", "draining", "quiesced", "blocked_read_only",
                }
            ):
                raise WorkspaceIntegrityError("current root6 metadata contract mismatch")
            authority = _validated_current_canonical_authority_json(
                str(metadata["canonical_authority_json"])
            )
            if canonical_payload(authority).sha256 != str(metadata["canonical_authority_digest"]):
                raise WorkspaceIntegrityError("current canonical authority digest mismatch")
            commit_no = int(metadata["current_project_commit"])
            commit = connection.execute(
                "SELECT * FROM project_commit WHERE commit_no = ?", (commit_no,),
            ).fetchone()
            tail = connection.execute(
                "SELECT commit_no FROM project_commit ORDER BY commit_no DESC LIMIT 1"
            ).fetchone()
            if commit is None or tail is None or int(tail["commit_no"]) != commit_no or (
                str(commit["root_digest"]) != str(metadata["current_root_digest"])
                or str(commit["canonical_authority_digest"]) != str(metadata["canonical_authority_digest"])
                or commit["transition_head_digest"] != metadata["transition_head_digest"]
            ):
                raise WorkspaceIntegrityError("current project commit differs from metadata")
            journal = _validated_commit_envelope(
                connection, project_id=self.project_id, commit_no=commit_no,
            )
            tail_journal = connection.execute(
                "SELECT sequence_no, digest_sha256 FROM transition_journal "
                "ORDER BY sequence_no DESC LIMIT 1"
            ).fetchone()
            if (journal is None and tail_journal is not None) or (
                journal is not None and (
                    tail_journal is None
                    or int(tail_journal["sequence_no"]) != int(journal.row["sequence_no"])
                    or str(tail_journal["digest_sha256"]) != str(journal.row["digest_sha256"])
                )
            ):
                raise WorkspaceIntegrityError("current transition is not the journal tail")
            previous = None if commit_no == 0 else connection.execute(
                "SELECT * FROM project_commit WHERE commit_no = ?", (commit_no - 1,),
            ).fetchone()
            expected_root = _root6_commitment(
                project_id=self.project_id,
                schema_contract={
                    "schema_version": 10,
                    "migration_set_digest": schema.migration_digest,
                    "schema_object_digest": schema.schema_object_digest,
                },
                project_commit_no=commit_no,
                canonical_authority_digest=str(metadata["canonical_authority_digest"]),
                predecessor_project_commit_no=None if previous is None else int(previous["commit_no"]),
                predecessor_root_digest=None if previous is None else str(previous["root_digest"]),
                predecessor_transition_head_digest=None if previous is None else previous["transition_head_digest"],
                transition_head_digest=commit["transition_head_digest"],
            )
            if expected_root != str(metadata["current_root_digest"]):
                raise WorkspaceIntegrityError("current root6 commitment mismatch")
            current_writer = metadata["current_writer_epoch"]
            active_writer = connection.execute(
                "SELECT epoch FROM writer_epoch WHERE project_id = ? AND lifecycle = 'active'",
                (self.project_id,),
            ).fetchone()
            if active_writer is not None and (
                current_writer is None or int(active_writer["epoch"]) != int(current_writer)
            ):
                raise WorkspaceIntegrityError("active writer differs from the current envelope")
            if current_writer is not None:
                writer = connection.execute(
                    "SELECT * FROM writer_epoch WHERE epoch = ?", (int(current_writer),),
                ).fetchone()
                if writer is None or (
                    str(writer["project_id"]) != self.project_id
                    or str(writer["lifecycle"]) != str(metadata["lifecycle"])
                    or str(writer["lifecycle"]) not in {"active", "draining"}
                    or not str(writer["owner"])
                    or _writer_digest({key: writer[key] for key in _WRITER_DIGEST_COLUMNS})
                    != str(writer["row_digest"])
                ):
                    raise WorkspaceIntegrityError("current writer row or lifecycle is corrupt")
            elif str(metadata["lifecycle"]) in {"active", "draining"}:
                raise WorkspaceIntegrityError("active workspace lacks its current writer")
            if journal is None:
                if connection.execute(
                    "SELECT 1 FROM workspace_root_transition_retained_head LIMIT 1"
                ).fetchone():
                    raise WorkspaceIntegrityError("fresh root6 genesis has inherited bindings")
                return
            if journal.changed_head_rows is None:
                raise WorkspaceIntegrityError("current root6 transition lacks typed row commitments")
            bound_head_rows = journal.changed_head_rows_by_reference
            if bound_head_rows is None:
                raise WorkspaceIntegrityError(
                    "current root6 transition lacks typed row commitments"
                )
            seen_heads: set[str] = set()
            for value in journal.changed_heads:
                reference = _parse_journal_revision_reference(value)
                if reference.object_id.key in seen_heads:
                    raise WorkspaceIntegrityError("current transition repeats an owner head")
                seen_heads.add(reference.object_id.key)
                table, head_table = _REVISION_TABLES[reference.object_id.kind]
                row = connection.execute(
                    f"SELECT * FROM {table} WHERE object_id = ? AND revision = ?",
                    (reference.object_id.value, reference.revision),
                ).fetchone()
                head = connection.execute(
                    f"SELECT * FROM {head_table} WHERE object_id = ?", (reference.object_id.value,),
                ).fetchone()
                if row is None or head is None or (
                    int(head["revision"]) != reference.revision
                    or str(head["payload_digest"]) != str(row["payload_digest"])
                    or int(head["project_commit_no"]) != commit_no
                    or canonical_payload(loads_strict_json_object(str(row["payload_json"]))).sha256
                    != str(row["payload_digest"])
                    or _row_digest(table, {key: row[key] for key in _REVISION_DIGEST_COLUMNS})
                    != str(row["row_digest"])
                    or bound_head_rows.get(reference.key) != {
                        "reference": reference.key,
                        "payload_digest": str(row["payload_digest"]),
                        "row_digest": str(row["row_digest"]),
                    }
                    or row["created_actor"] != journal.row["actor"]
                    or row["created_at"] != journal.row["created_at"]
                ):
                    raise WorkspaceIntegrityError("current transition owner row or head is corrupt")
            for reference in journal.auxiliary_writes:
                if not isinstance(reference, Mapping) or set(reference) != {"table", "primary_key", "row_digest"}:
                    raise WorkspaceIntegrityError("current auxiliary reference is malformed")
                table = AuxiliaryTable(reference["table"])
                spec = _AUXILIARY_SPECS[table]
                primary_key = reference["primary_key"]
                if not isinstance(primary_key, Mapping) or set(primary_key) != set(spec.primary_key):
                    raise WorkspaceIntegrityError("current auxiliary key is malformed")
                where = " AND ".join(f"{key} = ?" for key in spec.primary_key)
                row = connection.execute(
                    f"SELECT * FROM {table.value} WHERE {where}",
                    tuple(primary_key[key] for key in spec.primary_key),
                ).fetchone()
                if row is None:
                    raise WorkspaceIntegrityError("current auxiliary row is missing")
                digest = _row_digest(table.value, {key: row[key] for key in spec.columns})
                if digest != reference["row_digest"] or (
                    spec.stored_row_digest and digest != str(row["row_digest"])
                ):
                    raise WorkspaceIntegrityError("current auxiliary row digest mismatch")
                for key in spec.json_columns:
                    if row[key] is not None:
                        decoded = loads_strict_json(str(row[key]))
                        if canonical_json_bytes(decoded).decode("utf-8") != str(row[key]):
                            raise WorkspaceIntegrityError("current auxiliary JSON is not canonical")
                if "payload_json" in spec.columns and "payload_digest" in spec.columns and (
                    _digest(str(row["payload_json"]).encode("utf-8")) != str(row["payload_digest"])
                ):
                    raise WorkspaceIntegrityError("current auxiliary payload digest mismatch")
            for advance in journal.evidence_head_advances:
                if not isinstance(advance, Mapping):
                    raise WorkspaceIntegrityError("current Evidence advance is malformed")
                head = _validated_evidence_head_from_connection(
                    connection, str(advance["evidence_id"]),
                )
                if head is None or (
                    int(head["revision"]) != advance["target_revision"]
                    or str(head["payload_digest"]) != advance["target_payload_digest"]
                    or int(head["project_commit_no"]) != commit_no
                ):
                    raise WorkspaceIntegrityError("current Evidence head or revision is corrupt")
        except WorkspaceIntegrityError:
            raise
        except (WorkspaceSchemaError, sqlite3.Error, KeyError, TypeError, ValueError) as exc:
            raise WorkspaceIntegrityError("current root6 boundary is invalid: " + str(exc)) from exc

    def _verify_current_generation_if_required(
        self,
        connection: sqlite3.Connection,
        metadata: sqlite3.Row,
        *,
        schema: SchemaContractVerification | None = None,
    ) -> bool:
        """Classify the exact physical/metadata generation before routine work."""

        try:
            if schema is None:
                physical_schema_version = int(
                    connection.execute("PRAGMA user_version").fetchone()[0]
                )
                schema = verify_schema_contract(
                    connection,
                    schema_version=physical_schema_version,
                )
            metadata_schema_version = int(metadata["schema_version"])
            root_digest_version = int(metadata["root_digest_version"])
            operating_mode = str(metadata["operating_mode"])
        except (WorkspaceSchemaError, sqlite3.Error, KeyError, TypeError, ValueError) as exc:
            raise WorkspaceIntegrityError(
                "workspace generation contract is invalid: " + str(exc)
            ) from exc
        if metadata_schema_version != schema.schema_version:
            raise WorkspaceIntegrityError(
                "workspace metadata and physical schema generations differ"
            )
        if is_current_store_generation(
            schema.schema_version,
            root_digest_version,
            operating_mode,
        ):
            self._verify_current_boundary(connection, schema=schema)
            return True
        if (
            root_digest_version == 6
            or (
                schema.schema_version == SCHEMA_VERSION
                and operating_mode == "mission_runtime"
            )
        ):
            raise WorkspaceIntegrityError(
                "workspace has an impossible current-generation tuple"
            )
        return False

    @classmethod
    def open(
        cls,
        paths: WorkspacePaths,
        *,
        expected_project_id: str | None = None,
        expected_canonical_authority: Mapping[str, Any] | None = None,
        clock: Callable[[], str] = _utc_now,
        observer: WorkspaceObserver = NOOP_WORKSPACE_OBSERVER,
        observation_environment: ObservationEnvironment = ObservationEnvironment.LOCAL,
    ) -> "WorkspaceStore":
        """Open and verify an existing workspace without migrating it."""

        paths.revalidate_physical(require_root=True, require_database=True)
        if not paths.database.is_file():
            raise WorkspaceNotInitializedError(
                f"workspace database does not exist: {paths.database}"
            )
        connection = open_snapshot_connection(paths.database)
        try:
            connection.execute("BEGIN")
            try:
                schema_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
                schema = verify_schema_contract(connection, schema_version=schema_version)
            except WorkspaceSchemaError as exc:
                raise WorkspaceIntegrityError(str(exc)) from exc
            row = connection.execute(
                "SELECT project_id, root_identity, canonical_authority_digest, "
                "schema_version, root_digest_version, operating_mode "
                "FROM workspace_metadata WHERE singleton = 1"
            ).fetchone()
            if row is None:
                raise WorkspaceIntegrityError("workspace metadata is missing")
            project_id = str(row["project_id"])
            if str(row["root_identity"]) != paths.root_identity:
                raise WorkspaceIntegrityError(
                    "workspace root identity does not match its database"
                )
            if expected_project_id is not None and project_id != expected_project_id:
                raise WorkspaceIntegrityError("workspace project identity mismatch")
            if expected_canonical_authority is not None:
                expected = canonical_payload(expected_canonical_authority).sha256
                if str(row["canonical_authority_digest"]) != expected:
                    raise WorkspaceIntegrityError(
                        "workspace canonical authority binding mismatch"
                    )
            store = cls(
                paths,
                project_id,
                clock=clock,
                observer=observer,
                observation_environment=observation_environment,
            )
            if not store._verify_current_generation_if_required(
                connection,
                row,
                schema=schema,
            ):
                store.verify_integrity(_connection_override=connection)
        finally:
            connection.close()
        return store

    @classmethod
    def open_takeover_target(
        cls,
        paths: WorkspacePaths,
        permit: "TakeoverPermit",
        *,
        expected_project_id: str,
        clock: Callable[[], str] = _utc_now,
        observer: WorkspaceObserver = NOOP_WORKSPACE_OBSERVER,
        observation_environment: ObservationEnvironment = ObservationEnvironment.LOCAL,
    ) -> "WorkspaceStore":
        """Open only a verified restored copy awaiting typed root rebinding."""

        if not (
            permit.__class__.__name__ == "TakeoverPermit"
            and permit.__class__.__module__.endswith(".workspace_recovery")
        ):
            raise TypeError(
                "open_takeover_target requires workspace_recovery.TakeoverPermit"
            )
        permit.verify_issued()
        paths.revalidate_physical(require_root=True, require_database=True)
        plan = permit.plan
        if paths.root_identity != plan.target_root_identity:
            raise WorkspaceIntegrityError("takeover target physical identity changed")
        if Path(plan.restored_root).resolve(strict=True) != paths.root:
            raise WorkspaceIntegrityError("TakeoverPermit names another restored root")
        connection = open_snapshot_connection(paths.database)
        try:
            verify_schema(connection, allow_sealed_delete=True)
            row = connection.execute(
                "SELECT project_id, root_identity FROM workspace_metadata WHERE singleton = 1"
            ).fetchone()
            if row is None or str(row["project_id"]) != expected_project_id:
                raise WorkspaceIntegrityError(
                    "takeover target project identity mismatch"
                )
            if str(row["root_identity"]) != plan.source_root_identity:
                raise WorkspaceIntegrityError("takeover source-root binding mismatch")
        finally:
            connection.close()
        return cls(
            paths,
            expected_project_id,
            clock=clock,
            observer=observer,
            observation_environment=observation_environment,
        )

    @contextmanager
    def _connection(self, *, read_only: bool = False) -> Iterator[sqlite3.Connection]:
        checkpoint_bound = self._checkpoint_write_connection.get()
        recovery_bound = self._direct_recovery_read_connection.get()
        if checkpoint_bound is not None and recovery_bound is not None:
            raise WorkspaceIntegrityError(
                "checkpoint-write and direct-recovery scopes cannot overlap"
            )
        if checkpoint_bound is not None:
            yield checkpoint_bound
            return
        if recovery_bound is not None:
            if not read_only:
                raise WorkspaceIntegrityError(
                    "direct recovery read scope rejects Store writes"
                )
            yield recovery_bound
            return
        self.paths.revalidate_physical(require_root=True, require_database=True)
        connection = (
            open_snapshot_connection(self.paths.database)
            if read_only
            else _connect_workspace(self.paths.database)
        )
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def direct_checkpoint_write_scope(self) -> Iterator[None]:
        """Hold the sole SQLite writer while a direct checkpoint cut is built.

        Reads and the eventual checkpoint command in this context reuse the
        same write transaction, so owner roots, pending material, and the
        project-commit cursor cannot move between construction and commit.
        The command remains responsible for committing; an uncommitted scope
        is rolled back on exit.
        """

        if (
            self._checkpoint_write_connection.get() is not None
            or self._direct_recovery_read_connection.get() is not None
        ):
            raise WorkspaceIntegrityError(
                "direct checkpoint write scope cannot be nested or overlap recovery"
            )
        self.paths.revalidate_physical(require_root=True, require_database=True)
        connection = _connect_workspace(self.paths.database)
        token = None
        try:
            connection.execute("BEGIN IMMEDIATE")
            token = self._checkpoint_write_connection.set(connection)
            yield
        finally:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            if token is not None:
                self._checkpoint_write_connection.reset(token)
            connection.close()

    @contextmanager
    def direct_recovery_read_scope(self) -> Iterator[None]:
        """Hold one immutable SQLite read snapshot for direct recovery assembly.

        Every Store read in the scope reuses this connection.  Writes and
        nesting are rejected; the scope creates no durable row or recovery
        receipt.
        """

        if (
            self._direct_recovery_read_connection.get() is not None
            or self._checkpoint_write_connection.get() is not None
        ):
            raise WorkspaceIntegrityError(
                "direct recovery read scope cannot be nested or overlap checkpoint writing"
            )
        self.paths.revalidate_physical(require_root=True, require_database=True)
        connection = open_snapshot_connection(self.paths.database)
        token = None
        try:
            if connection.in_transaction:
                raise WorkspaceIntegrityError(
                    "direct recovery snapshot opened with an unexpected transaction"
                )
            connection.execute("BEGIN")
            connection.execute(
                "SELECT current_project_commit FROM workspace_metadata WHERE singleton = 1"
            ).fetchone()
            token = self._direct_recovery_read_connection.set(connection)
            yield
        finally:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            if token is not None:
                self._direct_recovery_read_connection.reset(token)
            connection.close()

    def read_direct_recovery_facts(
        self,
        *,
        cut_project_commit: int | None,
    ) -> Mapping[str, Any]:
        """Return factual owner/lifecycle history from the held recovery snapshot."""

        bound = self._direct_recovery_read_connection.get()
        if bound is None:
            raise WorkspaceIntegrityError(
                "direct recovery facts require direct_recovery_read_scope"
            )
        with self._connection(read_only=True) as connection:
            if connection is not bound or not connection.in_transaction:
                raise WorkspaceIntegrityError(
                    "direct recovery facts lost their held SQLite snapshot"
                )
            return _direct_recovery_facts_from_connection(
                connection,
                project_id=self.project_id,
                cut_project_commit=cut_project_commit,
            )

    def read_retained_history_index(
        self,
        *,
        cut_project_commit: int,
    ) -> Mapping[str, Any]:
        """Return the journal-derived retained records eligible at one fixed cut."""

        facts = self.read_direct_recovery_facts(
            cut_project_commit=cut_project_commit,
        )
        return deep_freeze(
            {
                "observed_project_commit": int(facts["observed_project_commit"]),
                "project_commit_cut": cut_project_commit,
                "records": tuple(
                    item
                    for item in facts["retained_history"]
                    if int(item["project_commit"]) <= cut_project_commit
                ),
            }
        )

    @staticmethod
    def issue_historical_read_cursor(
        *,
        grant_id: str,
        scope: Mapping[str, Any],
        position: int,
    ) -> str:
        """Seal a cross-process continuation with its Host-only grant identity."""

        grant_id = _require_text(grant_id, "historical read grant_id")
        if isinstance(position, bool) or not isinstance(position, int) or position < 0:
            raise ValueError("historical read cursor position must be non-negative")
        scope_digest = hashlib.sha256(canonical_json_bytes(scope)).hexdigest()
        payload = canonical_json_bytes(
            {
                "schema_version": "mathematical_research.historical_read_cursor.v1",
                "scope_sha256": scope_digest,
                "position": position,
            }
        )
        key = hashlib.sha256(
            f"mathematical-research:historical-read-cursor:{grant_id}".encode("utf-8")
        ).digest()
        tag = hmac.new(key, payload, hashlib.sha256).digest()
        return base64.urlsafe_b64encode(payload + tag).decode("ascii").rstrip("=")

    @staticmethod
    def read_historical_read_cursor(
        cursor: str,
        *,
        grant_id: str,
        scope: Mapping[str, Any],
    ) -> int:
        """Verify a continuation against the exact caller/grant/query/cut scope."""

        cursor = _require_text(cursor, "historical read cursor")
        grant_id = _require_text(grant_id, "historical read grant_id")
        try:
            padded = cursor + ("=" * (-len(cursor) % 4))
            sealed = base64.urlsafe_b64decode(padded.encode("ascii"))
        except (UnicodeEncodeError, ValueError) as exc:
            raise ValueError("historical read cursor is malformed") from exc
        if len(sealed) <= hashlib.sha256().digest_size:
            raise ValueError("historical read cursor is malformed")
        payload = sealed[: -hashlib.sha256().digest_size]
        supplied_tag = sealed[-hashlib.sha256().digest_size :]
        key = hashlib.sha256(
            f"mathematical-research:historical-read-cursor:{grant_id}".encode("utf-8")
        ).digest()
        expected_tag = hmac.new(key, payload, hashlib.sha256).digest()
        if not hmac.compare_digest(supplied_tag, expected_tag):
            raise ValueError("historical read cursor binding mismatch")
        try:
            document = loads_strict_json_object(payload)
        except (TypeError, UnicodeError, ValueError) as exc:
            raise ValueError("historical read cursor is malformed") from exc
        if set(document) != {"schema_version", "scope_sha256", "position"} or (
            document["schema_version"]
            != "mathematical_research.historical_read_cursor.v1"
        ):
            raise ValueError("historical read cursor has the wrong closed shape")
        expected_scope_digest = hashlib.sha256(canonical_json_bytes(scope)).hexdigest()
        if document["scope_sha256"] != expected_scope_digest:
            raise ValueError("historical read cursor binding mismatch")
        position = document["position"]
        if isinstance(position, bool) or not isinstance(position, int) or position < 0:
            raise ValueError("historical read cursor position is invalid")
        return position

    @staticmethod
    def _reject_retired_observer_workspace(
        connection: sqlite3.Connection,
        *,
        operation: str,
    ) -> None:
        metadata = connection.execute(
            "SELECT operating_mode FROM workspace_metadata WHERE singleton = 1"
        ).fetchone()
        if metadata is not None and str(metadata["operating_mode"]) == (
            "pre_cutover_observer"
        ):
            raise WorkspaceIntegrityError(
                f"retired pre_cutover_observer workspace is history-only; "
                f"ordinary {operation} is unavailable"
            )

    def claim_writer(
        self,
        *,
        owner: str,
        creation_basis: str,
        expected_project_commit: int,
        expected_root_digest: str,
        expected_canonical_authority_digest: str,
        expected_current_epoch: int | None = None,
    ) -> WriterLease:
        """Claim an unowned writer epoch; ordinary claims never replace writers."""

        owner = _require_text(owner, "owner")
        creation_basis = _require_text(creation_basis, "creation_basis")
        now = self._clock()
        with self._connection() as connection:
            self.paths.revalidate_physical(require_root=True, require_database=True)
            connection.execute("BEGIN IMMEDIATE")
            try:
                metadata = self._metadata(connection)
                self._verify_current_generation_if_required(connection, metadata)
                if str(metadata["operating_mode"]) == "pre_cutover_observer":
                    raise WorkspaceIntegrityError(
                        "retired pre_cutover_observer workspaces are history-only"
                    )
                if str(metadata["lifecycle"]) == "blocked_read_only":
                    raise StaleWriterError(
                        "blocked read-only workspace forbids a replacement writer"
                    )
                _expected_state(
                    metadata,
                    expected_project_commit=expected_project_commit,
                    expected_root_digest=expected_root_digest,
                    expected_canonical_authority_digest=expected_canonical_authority_digest,
                )
                current = metadata["current_writer_epoch"]
                current_epoch = int(current) if current is not None else None
                if current_epoch != expected_current_epoch:
                    raise StaleWriterError(
                        f"expected writer epoch {expected_current_epoch}, current is {current_epoch}"
                    )
                if current_epoch is not None:
                    raise StaleWriterError(
                        "an active writer can be replaced only by activate_takeover(TakeoverPermit)"
                    )
                tail = _validated_writer_epoch_tail(
                    connection,
                    project_id=self.project_id,
                )
                if tail is not None and str(tail["lifecycle"]) == "active":
                    raise WorkspaceIntegrityError(
                        "writer epoch tail is active outside the current envelope"
                    )
                last_epoch = 0 if tail is None else int(tail["epoch"])
                next_epoch = last_epoch + 1
                predecessor_epoch = last_epoch or None
                values = {
                    "epoch": next_epoch,
                    "project_id": self.project_id,
                    "owner": owner,
                    "lifecycle": "active",
                    "creation_basis": creation_basis,
                    "predecessor_epoch": predecessor_epoch,
                    "takeover_evidence_json": None,
                    "created_at": now,
                    "closed_at": None,
                }
                connection.execute(
                    "INSERT INTO writer_epoch("
                    "epoch, project_id, owner, lifecycle, creation_basis, predecessor_epoch, "
                    "takeover_evidence_json, created_at, closed_at, row_digest"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        *(values[column] for column in _WRITER_DIGEST_COLUMNS),
                        _writer_digest(values),
                    ),
                )
                connection.execute(
                    "UPDATE workspace_metadata SET current_writer_epoch = ?, lifecycle = 'active', "
                    "updated_at = ? WHERE singleton = 1",
                    (next_epoch, now),
                )
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        self._observe_event(
            EventKind.WRITER_EPOCH_CHANGED,
            {
                "project_id": self.project_id,
                "writer_epoch": next_epoch,
                "status": "active",
            },
        )
        self._observe_event(
            EventKind.WRITER_LIFECYCLE_CHANGED,
            {
                "project_id": self.project_id,
                "writer_epoch": next_epoch,
                "status": "active",
            },
        )
        return _issue_writer_lease(
            project_id=self.project_id,
            epoch=next_epoch,
            owner=owner,
        )

    def reissue_writer_lease(
        self,
        principal_attestation: PrincipalAttestation,
    ) -> WriterLease:
        """Reissue the exact active writer only to its stable OS principal.

        A fresh process cannot reuse or manufacture the prior process-local
        capability.  It must present newly issued OS evidence whose stable
        host/principal binding exactly equals the durable writer owner. Root6
        validates the current boundary while an immediate transaction excludes
        concurrent writer changes; legacy roots retain the full audit.
        """

        owner = stable_principal_owner_binding(principal_attestation)
        self.paths.revalidate_physical(require_root=True, require_database=True)
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                metadata = self._metadata(connection)
                if not self._verify_current_generation_if_required(
                    connection,
                    metadata,
                ):
                    self.verify_integrity(_connection_override=connection)
                if str(metadata["operating_mode"]) == "pre_cutover_observer":
                    raise WorkspaceIntegrityError(
                        "retired pre_cutover_observer workspaces are history-only"
                    )
                current = metadata["current_writer_epoch"]
                if current is None or str(metadata["lifecycle"]) != "active":
                    raise StaleWriterError("workspace has no active writer to reissue")
                epoch = int(current)
                row = connection.execute(
                    "SELECT * FROM writer_epoch WHERE epoch = ?",
                    (epoch,),
                ).fetchone()
                if row is None:
                    raise WorkspaceIntegrityError(
                        "current writer epoch has no durable row"
                    )
                values = {column: row[column] for column in _WRITER_DIGEST_COLUMNS}
                if _writer_digest(values) != str(row["row_digest"]):
                    raise WorkspaceIntegrityError(
                        "current writer epoch full-row digest mismatch"
                    )
                if (
                    str(row["project_id"]) != self.project_id
                    or str(row["lifecycle"]) != "active"
                    or str(row["owner"]) != owner
                ):
                    raise StaleWriterError(
                        "current writer belongs to another stable OS principal"
                    )
                connection.execute("ROLLBACK")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        return _issue_writer_lease(
            project_id=self.project_id,
            epoch=epoch,
            owner=owner,
        )

    def activate_takeover(
        self,
        permit: "TakeoverPermit",
        *,
        creation_basis: str,
        expected_project_commit: int,
        expected_root_digest: str,
        expected_canonical_authority_digest: str,
    ) -> WriterLease:
        """Fail closed until an independently verified external fence exists."""

        if not (
            permit.__class__.__name__ == "TakeoverPermit"
            and permit.__class__.__module__.endswith(".workspace_recovery")
        ):
            raise TypeError(
                "activate_takeover requires workspace_recovery.TakeoverPermit"
            )
        permit.verify_issued()
        del (
            creation_basis,
            expected_project_commit,
            expected_root_digest,
            expected_canonical_authority_digest,
        )
        from .workspace_recovery import RecoveryError

        raise RecoveryError(
            "takeover_external_fence_unavailable",
            "takeover activation requires a future independently verified external "
            "writer fence; Cards 1-10 remain planning-only",
        )

    def release_writer(
        self,
        lease: WriterLease,
        *,
        expected_project_commit: int,
        expected_root_digest: str,
        expected_canonical_authority_digest: str,
        lifecycle: str = "quiesced",
    ) -> None:
        if lifecycle not in {"draining", "quiesced", "revoked"}:
            raise ValueError(
                "writer release lifecycle must be draining, quiesced, or revoked"
            )
        workspace_lifecycle = (
            "blocked_read_only" if lifecycle == "revoked" else lifecycle
        )
        now = self._clock()
        with self._connection() as connection:
            self.paths.revalidate_physical(require_root=True, require_database=True)
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._assert_writer(connection, lease)
                metadata = self._metadata(connection)
                if str(metadata["operating_mode"]) == "pre_cutover_observer":
                    raise WorkspaceIntegrityError(
                        "retired pre_cutover_observer workspaces are history-only"
                    )
                _expected_state(
                    metadata,
                    expected_project_commit=expected_project_commit,
                    expected_root_digest=expected_root_digest,
                    expected_canonical_authority_digest=expected_canonical_authority_digest,
                )
                row = connection.execute(
                    "SELECT * FROM writer_epoch WHERE epoch = ?", (lease.epoch,)
                ).fetchone()
                values = {column: row[column] for column in _WRITER_DIGEST_COLUMNS}
                values.update({"lifecycle": lifecycle, "closed_at": now})
                connection.execute(
                    "UPDATE writer_epoch SET lifecycle = ?, closed_at = ?, row_digest = ? "
                    "WHERE epoch = ?",
                    (lifecycle, now, _writer_digest(values), lease.epoch),
                )
                connection.execute(
                    "UPDATE workspace_metadata SET current_writer_epoch = NULL, lifecycle = ?, "
                    "updated_at = ? WHERE singleton = 1",
                    (workspace_lifecycle, now),
                )
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        self._observe_event(
            EventKind.WRITER_LIFECYCLE_CHANGED,
            {
                "project_id": self.project_id,
                "writer_epoch": lease.epoch,
                "status": lifecycle,
            },
            level=(
                ObservationLevel.WARN
                if lifecycle == "revoked"
                else ObservationLevel.INFO
            ),
        )

    def initialize_direct_mission_genesis(
        self,
        seed: Mapping[str, Any],
        *,
        mission_id: str,
        canonical_snapshot: CanonicalStateSnapshot,
        lease: WriterLease,
        command_id: str,
        actor: str,
    ) -> CommandOutcome:
        """Atomically create the three direct revision-1 Mission owner heads."""

        validated = self.validate_direct_mission_genesis_seed(
            seed,
            project_id=self.project_id,
            mission_id=mission_id,
        )
        canonical_authority = _verified_live_canonical_authority(canonical_snapshot)
        canonical_authority_digest = canonical_payload(canonical_authority).sha256
        mission = validated["mission"]
        branch = validated["opening_branch"]
        strategy = validated["strategy"]
        heads = tuple(
            {
                "kind": kind.value,
                "identity": str(payload[identity_field]),
                "revision": 1,
                "payload_sha256": canonical_payload(payload).sha256,
            }
            for kind, payload, identity_field in (
                (IdentityKind.MISSION, mission, "mission_id"),
                (IdentityKind.BRANCH, branch, "branch_id"),
                (IdentityKind.STRATEGY, strategy, "strategy_id"),
            )
        )
        genesis_digest = canonical_payload(validated).sha256
        writes = tuple(
            RevisionWrite(
                TypedWorkspaceId(kind, str(payload[identity_field])),
                payload,
                expected_revision=None,
            )
            for kind, payload, identity_field in (
                (IdentityKind.MISSION, mission, "mission_id"),
                (IdentityKind.BRANCH, branch, "branch_id"),
                (IdentityKind.STRATEGY, strategy, "strategy_id"),
            )
        )
        return self._apply_successor_storage_command(
            family=RevisionCommandFamily.MISSION,
            lease=lease,
            command_id=command_id,
            actor=actor,
            command_kind="initialize_direct_mission_genesis",
            executive_epoch_id=None,
            request={
                "project_id": self.project_id,
                "mission_id": mission_id,
                "genesis_digest": genesis_digest,
                "heads_digest": canonical_payload(heads).sha256,
            },
            semantic_payload={
                "genesis_digest": genesis_digest,
                "project_id": self.project_id,
                "mission_id": mission_id,
                "authority": validated["authority"],
                "heads": heads,
            },
            writes=writes,
            expected_canonical_authority_digest=canonical_authority_digest,
        )

    def _apply_successor_storage_command(
        self,
        *,
        family: RevisionCommandFamily,
        lease: WriterLease,
        command_id: str,
        actor: str,
        command_kind: str,
        executive_epoch_id: str | None,
        request: Mapping[str, Any],
        semantic_payload: Mapping[str, Any],
        writes: Sequence[RevisionWrite] = (),
        auxiliary_writes: Sequence[AuxiliaryWrite] = (),
        evidence_head_advances: Sequence[EvidenceHeadAdvance] = (),
        target_head_key: str | None = None,
        expected_target_revision: int | None = None,
        expected_target_payload_digest: str | None = None,
        dependency_heads: Mapping[str, tuple[int, str]] | None = None,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        """Use the sole command transaction with direct Mission target-local preconditions."""

        normalized_dependencies = _normalize_successor_dependency_heads(
            dependency_heads
        )
        source = _SuccessorStorageCommandSource(
            family=family,
            command_kind=command_kind,
            request_digest=canonical_payload(request).sha256,
            projection_digest=_successor_projection_digest(
                writes,
                auxiliary_writes,
                evidence_head_advances,
            ),
            semantic_payload=semantic_payload,
            executive_epoch_id=executive_epoch_id,
            target_head_key=target_head_key,
            expected_target_revision=expected_target_revision,
            expected_target_payload_digest=expected_target_payload_digest,
            dependency_heads=normalized_dependencies,
        )
        result = {
            "accepted": True,
            "stage": command_kind,
            "canonical_effect": "none",
            "mathematical_effect": "none",
            "strategy_effect": "none",
        }
        authority = _issue_successor_command_authority(
            source=source,
            project_id=self.project_id,
            root_identity=self.paths.root_identity,
            command_id=command_id,
            actor=actor,
            command_kind=command_kind,
            request=request,
            writes=writes,
            result=result,
            auxiliary_writes=auxiliary_writes,
            evidence_head_advances=evidence_head_advances,
            expected_project_commit=_SUCCESSOR_LOCAL_PROJECT_COMMIT_SENTINEL,
            expected_root_digest=_SUCCESSOR_LOCAL_ROOT_DIGEST_SENTINEL,
            expected_canonical_authority_digest=(expected_canonical_authority_digest),
        )
        return self._apply_successor_storage_transaction(
            lease=lease,
            command_authority=authority,
            command_id=command_id,
            actor=actor,
            command_kind=command_kind,
            request=request,
            writes=writes,
            result=result,
            auxiliary_writes=auxiliary_writes,
            evidence_head_advances=evidence_head_advances,
            expected_project_commit=_SUCCESSOR_LOCAL_PROJECT_COMMIT_SENTINEL,
            expected_root_digest=_SUCCESSOR_LOCAL_ROOT_DIGEST_SENTINEL,
            expected_canonical_authority_digest=(expected_canonical_authority_digest),
        )

    @staticmethod
    def _direct_epoch_event_document(event: object) -> Mapping[str, Any]:
        from .mission_executive import DirectExecutiveEpochEvent

        if type(event) is not DirectExecutiveEpochEvent:
            raise TypeError("direct Executive Epoch event must be an issued event")
        event.verify_integrity()
        return deep_freeze(event.document)

    @staticmethod
    def _direct_checkpoint_document(checkpoint: object) -> Mapping[str, Any]:
        from .mission_executive import DirectContinuationCheckpoint

        if type(checkpoint) is not DirectContinuationCheckpoint:
            raise TypeError(
                "direct continuation checkpoint must be an issued checkpoint"
            )
        checkpoint.verify_integrity()
        return deep_freeze(checkpoint.document)

    def authorize_executive_epoch(
        self,
        *,
        mission_id: str,
        executive_epoch_id: str,
        event: object,
        lease: WriterLease,
        command_id: str,
        actor: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        """Append one proof-neutral direct Executive Epoch authorization fact."""

        mission_id = _require_text(mission_id, "mission_id")
        executive_epoch_id = _require_text(
            executive_epoch_id,
            "executive_epoch_id",
        )
        document = self._direct_epoch_event_document(event)
        _validate_executive_epoch_event_document(
            document,
            event_kind="authorized",
            executive_epoch_id=executive_epoch_id,
            mission_id=mission_id,
        )
        event_digest = canonical_payload(document).sha256
        auxiliary = _prepare_executive_epoch_event_auxiliary(
            executive_epoch_id=executive_epoch_id,
            event_ordinal=1,
            mission_id=mission_id,
            event_kind="authorized",
            event=document,
            predecessor_event_ordinal=None,
            predecessor_event_digest=None,
            created_actor=actor,
        )
        return self._apply_successor_storage_command(
            family=RevisionCommandFamily.HOST,
            lease=lease,
            command_id=command_id,
            actor=actor,
            command_kind="authorize_executive_epoch",
            executive_epoch_id=executive_epoch_id,
            request={
                "mission_id": mission_id,
                "executive_epoch_id": executive_epoch_id,
                "event_digest": event_digest,
            },
            semantic_payload={"event": document},
            auxiliary_writes=(auxiliary,),
            expected_canonical_authority_digest=(expected_canonical_authority_digest),
        )

    def bind_executive_epoch(
        self,
        *,
        mission_id: str,
        executive_epoch_id: str,
        event: object,
        expected_event_ordinal: int,
        expected_event_digest: str,
        lease: WriterLease,
        command_id: str,
        actor: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        """Append the exact Host binding after one authorization event."""

        return self._append_direct_executive_epoch_event(
            mission_id=mission_id,
            executive_epoch_id=executive_epoch_id,
            event=event,
            event_kind="bound",
            command_kind="bind_executive_epoch",
            expected_event_ordinal=expected_event_ordinal,
            expected_event_digest=expected_event_digest,
            lease=lease,
            command_id=command_id,
            actor=actor,
            expected_canonical_authority_digest=(expected_canonical_authority_digest),
        )

    def _append_direct_executive_epoch_event(
        self,
        *,
        mission_id: str,
        executive_epoch_id: str,
        event: object,
        event_kind: str,
        command_kind: str,
        expected_event_ordinal: int,
        expected_event_digest: str,
        lease: WriterLease,
        command_id: str,
        actor: str,
        expected_canonical_authority_digest: str,
        checkpoint_document: object | None = None,
    ) -> CommandOutcome:
        mission_id = _require_text(mission_id, "mission_id")
        executive_epoch_id = _require_text(
            executive_epoch_id,
            "executive_epoch_id",
        )
        if (
            isinstance(expected_event_ordinal, bool)
            or not isinstance(expected_event_ordinal, int)
            or expected_event_ordinal < 1
            or not isinstance(expected_event_digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", expected_event_digest) is None
        ):
            raise ValueError("expected Executive Epoch event predecessor is invalid")
        document = self._direct_epoch_event_document(event)
        _validate_executive_epoch_event_document(
            document,
            event_kind=event_kind,
            executive_epoch_id=executive_epoch_id,
            mission_id=mission_id,
        )
        event_digest = canonical_payload(document).sha256
        event_write = _prepare_executive_epoch_event_auxiliary(
            executive_epoch_id=executive_epoch_id,
            event_ordinal=expected_event_ordinal + 1,
            mission_id=mission_id,
            event_kind=event_kind,
            event=document,
            predecessor_event_ordinal=expected_event_ordinal,
            predecessor_event_digest=expected_event_digest,
            created_actor=actor,
        )
        semantic_payload: dict[str, Any] = {"event": deep_thaw(document)}
        auxiliary: list[AuxiliaryWrite] = [event_write]
        request: dict[str, Any] = {
            "mission_id": mission_id,
            "executive_epoch_id": executive_epoch_id,
            "event_digest": event_digest,
            "expected_event_ordinal": expected_event_ordinal,
            "expected_event_digest": expected_event_digest,
        }
        if checkpoint_document is not None:
            checkpoint = self._direct_checkpoint_document(checkpoint_document)
            checkpoint_id = _require_text(
                checkpoint.get("checkpoint_id"),
                "checkpoint_id",
            )
            checkpoint_digest = canonical_payload(checkpoint).sha256
            auxiliary.append(
                _prepare_continuation_checkpoint_auxiliary(
                    checkpoint_id=checkpoint_id,
                    mission_id=mission_id,
                    executive_epoch_id=executive_epoch_id,
                    document=checkpoint,
                    created_actor=actor,
                )
            )
            semantic_payload["checkpoint_document"] = deep_thaw(checkpoint)
            request.update(
                {
                    "checkpoint_id": checkpoint_id,
                    "checkpoint_payload_digest": checkpoint_digest,
                }
            )
        return self._apply_successor_storage_command(
            family=RevisionCommandFamily.HOST,
            lease=lease,
            command_id=command_id,
            actor=actor,
            command_kind=command_kind,
            executive_epoch_id=executive_epoch_id,
            request=request,
            semantic_payload=semantic_payload,
            auxiliary_writes=tuple(auxiliary),
            expected_canonical_authority_digest=(expected_canonical_authority_digest),
        )

    def commit_direct_continuation_checkpoint(
        self,
        *,
        mission_id: str,
        executive_epoch_id: str,
        checkpoint_document: object,
        event: object,
        expected_event_ordinal: int,
        expected_event_digest: str,
        lease: WriterLease,
        command_id: str,
        actor: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        """Atomically append one checkpoint event and its immutable direct cut."""

        if self._checkpoint_write_connection.get() is None:
            raise WorkspaceIntegrityError(
                "direct checkpoint construction and commit require one active write scope"
            )
        return self._append_direct_executive_epoch_event(
            mission_id=mission_id,
            executive_epoch_id=executive_epoch_id,
            event=event,
            event_kind="checkpointed",
            command_kind="checkpoint_executive_epoch",
            expected_event_ordinal=expected_event_ordinal,
            expected_event_digest=expected_event_digest,
            lease=lease,
            command_id=command_id,
            actor=actor,
            expected_canonical_authority_digest=(expected_canonical_authority_digest),
            checkpoint_document=checkpoint_document,
        )

    def fail_executive_epoch_before_checkpoint(
        self,
        *,
        mission_id: str,
        executive_epoch_id: str,
        event: object,
        expected_event_ordinal: int,
        expected_event_digest: str,
        lease: WriterLease,
        command_id: str,
        actor: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        """Append one factual terminal reconciliation without a checkpoint."""

        return self._append_direct_executive_epoch_event(
            mission_id=mission_id,
            executive_epoch_id=executive_epoch_id,
            event=event,
            event_kind="failed_before_checkpoint",
            command_kind="fail_executive_epoch_before_checkpoint",
            expected_event_ordinal=expected_event_ordinal,
            expected_event_digest=expected_event_digest,
            lease=lease,
            command_id=command_id,
            actor=actor,
            expected_canonical_authority_digest=(expected_canonical_authority_digest),
        )

    @staticmethod
    def _direct_epoch_event_readbacks(
        chain: Sequence[Mapping[str, Any]],
    ) -> tuple[Mapping[str, Any], ...]:
        return tuple(
            deep_freeze(
                {
                    "executive_epoch_id": str(item["executive_epoch_id"]),
                    "event_ordinal": int(item["event_ordinal"]),
                    "mission_id": str(item["mission_id"]),
                    "project_commit_no": int(item["project_commit_no"]),
                    "event_kind": str(item["event_kind"]),
                    "event": item["event"],
                    "event_digest": str(item["event_digest"]),
                    "predecessor_event_ordinal": item["predecessor_event_ordinal"],
                    "predecessor_event_digest": item["predecessor_event_digest"],
                    "created_actor": str(item["created_actor"]),
                    "created_at": str(item["created_at"]),
                    "row_digest": str(item["row_digest"]),
                }
            )
            for item in chain
        )

    def read_executive_epoch_events(
        self,
        *,
        executive_epoch_id: str,
        mission_id: str | None = None,
    ) -> tuple[Mapping[str, Any], ...]:
        """Read one exact direct Executive Epoch event chain."""

        with self._connection(read_only=True) as connection:
            chain = _read_executive_epoch_events_from_connection(
                connection,
                executive_epoch_id=executive_epoch_id,
                mission_id=mission_id,
            )
        return self._direct_epoch_event_readbacks(chain)

    def read_active_executive_epoch(
        self,
        mission_id: str,
    ) -> tuple[Mapping[str, Any], ...] | None:
        """Read the sole nonterminal direct Executive Epoch for one Mission."""

        mission_id = _require_text(mission_id, "mission_id")
        with self._connection(read_only=True) as connection:
            chains = _active_executive_epoch_chains_from_connection(
                connection,
                mission_id,
            )
            if len(chains) > 1:
                raise WorkspaceIntegrityError(
                    f"Mission {mission_id} has ambiguous active Executive Epochs"
                )
            if not chains:
                return None
            _require_current_owner_ref(
                connection,
                _authorized_mission_root(connection, chains[0]),
                expected_kind=IdentityKind.MISSION,
            )
        return self._direct_epoch_event_readbacks(chains[0])

    def read_latest_executive_epoch_events(
        self,
        mission_id: str,
    ) -> tuple[Mapping[str, Any], ...] | None:
        """Read the latest authorized Epoch chain, including a terminal chain."""

        mission_id = _require_text(mission_id, "mission_id")
        with self._connection(read_only=True) as connection:
            row = connection.execute(
                "SELECT executive_epoch_id FROM executive_epoch_event "
                "WHERE mission_id = ? AND event_kind = 'authorized' "
                "ORDER BY project_commit_no DESC, executive_epoch_id DESC LIMIT 1",
                (mission_id,),
            ).fetchone()
            if row is None:
                return None
            chain = _read_executive_epoch_events_from_connection(
                connection,
                executive_epoch_id=str(row["executive_epoch_id"]),
                mission_id=mission_id,
            )
        return self._direct_epoch_event_readbacks(chain)

    def read_executive_epoch_events_by_goal_thread(
        self,
        *,
        mission_id: str,
        goal_thread_id: str,
    ) -> tuple[Mapping[str, Any], ...] | None:
        """Resolve one historical or current Epoch from its exact Host Goal thread."""

        mission_id = _require_text(mission_id, "mission_id")
        goal_thread_id = _require_text(goal_thread_id, "goal_thread_id")
        matches: list[tuple[Mapping[str, Any], ...]] = []
        with self._connection(read_only=True) as connection:
            for row in connection.execute(
                "SELECT executive_epoch_id FROM executive_epoch_event "
                "WHERE mission_id = ? AND event_kind = 'bound' "
                "ORDER BY project_commit_no, executive_epoch_id",
                (mission_id,),
            ):
                chain = _read_executive_epoch_events_from_connection(
                    connection,
                    executive_epoch_id=str(row["executive_epoch_id"]),
                    mission_id=mission_id,
                )
                bound = next(
                    (item for item in chain if str(item["event_kind"]) == "bound"),
                    None,
                )
                if (
                    bound is not None
                    and bound["event"].get("goal_thread_id") == goal_thread_id
                ):
                    matches.append(chain)
        if len(matches) > 1:
            raise WorkspaceIntegrityError(
                "Goal thread ambiguously identifies multiple Executive Epochs"
            )
        return None if not matches else self._direct_epoch_event_readbacks(matches[0])

    def read_continuation_checkpoint(
        self,
        *,
        checkpoint_id: str | None = None,
        executive_epoch_id: str | None = None,
        latest_mission_id: str | None = None,
    ) -> Mapping[str, Any] | None:
        """Read one exact checkpoint by identity, Epoch, or latest Mission cut."""

        if (
            sum(
                value is not None
                for value in (checkpoint_id, executive_epoch_id, latest_mission_id)
            )
            != 1
        ):
            raise ValueError("checkpoint read requires exactly one selector")
        with self._connection(read_only=True) as connection:
            if latest_mission_id is not None:
                return _latest_mission_checkpoint_from_connection(
                    connection,
                    _require_text(latest_mission_id, "latest_mission_id"),
                )
            return _read_continuation_checkpoint_from_connection(
                connection,
                checkpoint_id=checkpoint_id,
                executive_epoch_id=executive_epoch_id,
            )

    def commit_raw_capture(
        self,
        *,
        record: Mapping[str, Any],
        artifacts: Sequence[Mapping[str, Any]],
        blobs: Sequence[BlobRecord],
        lease: WriterLease,
        command_id: str,
        actor: str,
    ) -> CommandOutcome:
        """Persist one immutable assignment/output observation and exact CAS inventory."""

        if not isinstance(record, Mapping):
            raise TypeError("raw capture record must be a mapping")
        material = deep_thaw(record)
        expected_keys = {
            "capture_id",
            "mission_id",
            "executive_epoch_id",
            "capture_kind",
            "observation_id",
            "assignment_id",
            "provenance",
            "completion",
        }
        if set(material) != expected_keys:
            raise ValueError("raw capture record has the wrong closed shape")
        capture_id = _require_text(material["capture_id"], "capture_id")
        mission_id = _require_text(material["mission_id"], "mission_id")
        capture_kind = _require_text(material["capture_kind"], "capture_kind")
        observation_id = _require_text(material["observation_id"], "observation_id")
        assignment_id = _require_text(material["assignment_id"], "assignment_id")
        executive_epoch_id = material["executive_epoch_id"]
        if executive_epoch_id is not None:
            executive_epoch_id = _require_text(
                executive_epoch_id,
                "executive_epoch_id",
            )
        if capture_kind not in {"assignment", "output"}:
            raise ValueError("raw capture kind must be assignment or output")
        if capture_id != canonical_raw_capture_id(
            project_id=self.project_id,
            capture_kind=capture_kind,
            observation_id=observation_id,
        ):
            raise ValueError("raw capture identity is not observation-derived")
        if not isinstance(material["provenance"], Mapping):
            raise TypeError("raw capture provenance must be a JSON object")
        if material["completion"] is not None and not isinstance(
            material["completion"], Mapping
        ):
            raise TypeError("raw capture completion must be a JSON object or None")
        if capture_kind == "assignment" and material["completion"] is not None:
            raise ValueError("assignment capture cannot carry output completion facts")

        artifact_rows = tuple(deep_thaw(item) for item in artifacts)
        if not artifact_rows:
            raise ValueError("raw capture requires at least one exact artifact")
        for item in artifact_rows:
            if not isinstance(item, Mapping) or set(item) != {
                "ordinal",
                "role",
                "logical_name",
                "blob_sha256",
            }:
                raise ValueError("raw capture artifact has the wrong closed shape")
            _require_text(item["role"], "raw capture artifact role")
            _require_text(item["logical_name"], "raw capture artifact logical_name")
            if re.fullmatch(r"[0-9a-f]{64}", str(item["blob_sha256"])) is None:
                raise ValueError("raw capture artifact digest is invalid")
        ordered_artifacts = tuple(
            sorted(artifact_rows, key=lambda item: item["ordinal"])
        )
        if [item["ordinal"] for item in ordered_artifacts] != list(
            range(len(ordered_artifacts))
        ):
            raise ValueError(
                "raw capture artifact ordinals must be contiguous from zero"
            )
        blob_records = tuple(blobs)
        if any(type(item) is not BlobRecord for item in blob_records):
            raise TypeError("raw capture blobs must be exact BlobRecords")
        if any(
            item.integrity_state != "verified"
            or item.availability_state != "verified_available"
            for item in blob_records
        ):
            raise ValueError("raw capture blobs must be verified and durably available")
        if any(
            (item.quarantine_state == "quarantined") != bool(item.quarantine_reason)
            for item in blob_records
        ):
            raise ValueError("raw capture Blob quarantine state and reason must agree")
        blob_by_digest = {item.sha256: item for item in blob_records}
        artifact_digests = {str(item["blob_sha256"]) for item in ordered_artifacts}
        if (
            len(blob_by_digest) != len(blob_records)
            or set(blob_by_digest) != artifact_digests
        ):
            raise ValueError(
                "raw capture Blob records must exactly equal its artifact inventory"
            )
        semantic_record = {
            "capture_id": capture_id,
            "project_id": self.project_id,
            "mission_id": mission_id,
            "executive_epoch_id": executive_epoch_id,
            "capture_kind": capture_kind,
            "observation_id": observation_id,
            "assignment_id": assignment_id,
            "provenance": material["provenance"],
            "completion": material["completion"],
        }
        auxiliary: list[AuxiliaryWrite] = [
            AuxiliaryWrite(
                AuxiliaryTable.BLOB,
                {
                    "sha256": item.sha256,
                    "byte_length": item.length,
                    "media_type": item.media_type,
                    "encoding": item.encoding,
                    "integrity_state": item.integrity_state,
                    "availability_state": item.availability_state,
                    "logical_cas_path": item.logical_path,
                    "quarantine_state": item.quarantine_state,
                    "quarantine_reason": item.quarantine_reason,
                },
            )
            for item in sorted(blob_records, key=lambda value: value.sha256)
        ]
        auxiliary.append(
            AuxiliaryWrite(
                AuxiliaryTable.RAW_CAPTURE,
                {
                    "capture_id": capture_id,
                    "project_id": self.project_id,
                    "mission_id": mission_id,
                    "executive_epoch_id": executive_epoch_id,
                    "capture_kind": capture_kind,
                    "observation_id": observation_id,
                    "assignment_id": assignment_id,
                    "provenance_json": material["provenance"],
                    "completion_json": material["completion"],
                },
            )
        )
        auxiliary.extend(
            AuxiliaryWrite(
                AuxiliaryTable.RAW_CAPTURE_ARTIFACT,
                {
                    "capture_id": capture_id,
                    "ordinal": int(item["ordinal"]),
                    "role": str(item["role"]),
                    "logical_name": str(item["logical_name"]),
                    "blob_sha256": str(item["blob_sha256"]),
                },
            )
            for item in ordered_artifacts
        )
        semantic_payload = {
            "record": semantic_record,
            "artifacts": list(ordered_artifacts),
        }
        return self._apply_successor_storage_command(
            family=RevisionCommandFamily.CAPTURE,
            lease=lease,
            command_id=command_id,
            actor=actor,
            command_kind="commit_raw_capture",
            executive_epoch_id=executive_epoch_id,
            request={
                "capture_id": capture_id,
                "capture_kind": capture_kind,
                "observation_id": observation_id,
                "semantic_payload_digest": canonical_payload(semantic_payload).sha256,
            },
            semantic_payload=semantic_payload,
            auxiliary_writes=tuple(auxiliary),
            expected_canonical_authority_digest=(
                _RAW_CAPTURE_CANONICAL_AUTHORITY_SENTINEL
            ),
        )

    def read_raw_capture(self, capture_id: str) -> Mapping[str, Any]:
        """Read one immutable raw capture and its complete ordered artifact inventory."""

        capture_id = _require_text(capture_id, "capture_id")
        with self._connection(read_only=True) as connection:
            if not connection.in_transaction:
                connection.execute("BEGIN")
            payload = _validated_raw_capture_read_from_connection(
                connection, project_id=self.project_id,
                capture_id=capture_id,
            )
            if payload is None:
                raise StaleCommandError(f"raw capture is absent: {capture_id}")
            row = connection.execute(
                "SELECT created_at FROM raw_capture WHERE capture_id = ?",
                (capture_id,),
            ).fetchone()
        thawed = deep_thaw(payload)
        thawed["record"]["created_at"] = str(row["created_at"])
        return deep_freeze(thawed)

    def read_raw_capture_artifact_bytes(
        self,
        *,
        cas: EvidenceCAS,
        mission_id: str,
        capture_id: str,
        artifact_ordinal: int,
    ) -> tuple[Mapping[str, Any], bytes]:
        """Read one exact committed raw-Capture artifact under its Mission owner."""

        if type(cas) is not EvidenceCAS or cas.root != self.paths.root:
            raise WorkspaceIntegrityError(
                "Evidence CAS is not bound to this workspace root"
            )
        mission_id = _require_text(mission_id, "mission_id")
        capture_id = _require_text(capture_id, "capture_id")
        if (
            isinstance(artifact_ordinal, bool)
            or not isinstance(artifact_ordinal, int)
            or artifact_ordinal < 0
        ):
            raise ValueError("raw Capture artifact ordinal must be nonnegative")

        with self._connection(read_only=True) as connection:
            if not connection.in_transaction:
                connection.execute("BEGIN")
            if _validated_raw_capture_read_from_connection(
                connection, project_id=self.project_id, capture_id=capture_id
            ) is None:
                raise StaleCommandError("requested raw Capture is absent from committed custody")
            row = connection.execute(
                "SELECT c.mission_id, a.ordinal, a.role, a.logical_name, "
                "a.blob_sha256, b.sha256, b.byte_length, b.media_type, "
                "b.encoding, b.integrity_state, b.availability_state, "
                "b.logical_cas_path, b.quarantine_state, b.quarantine_reason, "
                "b.first_verified_at, b.last_verified_at "
                "FROM raw_capture c "
                "JOIN raw_capture_artifact a ON a.capture_id = c.capture_id "
                "LEFT JOIN blob b ON b.sha256 = a.blob_sha256 "
                "WHERE c.capture_id = ? AND a.ordinal = ?",
                (capture_id, artifact_ordinal),
            ).fetchone()
            if row is None:
                raise StaleCommandError(
                    "requested raw Capture artifact is absent from committed custody"
                )
            if str(row["mission_id"]) != mission_id:
                raise StaleCommandError(
                    "requested raw Capture artifact belongs to another Mission"
                )
            if row["sha256"] is None:
                raise WorkspaceIntegrityError(
                    "raw Capture artifact has no committed Blob metadata"
                )
            if str(row["blob_sha256"]) != str(row["sha256"]):
                raise WorkspaceIntegrityError(
                    "raw Capture artifact differs from committed Blob metadata"
                )
            record = BlobRecord(
                sha256=str(row["sha256"]),
                length=int(row["byte_length"]),
                media_type=str(row["media_type"]),
                encoding=(
                    str(row["encoding"]) if row["encoding"] is not None else None
                ),
                logical_path=str(row["logical_cas_path"]),
                integrity_state=str(row["integrity_state"]),
                availability_state=str(row["availability_state"]),
                quarantine_state=str(row["quarantine_state"]),
                quarantine_reason=(
                    str(row["quarantine_reason"])
                    if row["quarantine_reason"] is not None
                    else None
                ),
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
            if record.integrity_state != "verified":
                raise WorkspaceIntegrityError(
                    "raw Capture artifact Blob integrity is not verified"
                )
            if record.quarantine_state == "quarantined":
                raise RawCaptureArtifactUnavailableError(
                    capture_id=capture_id,
                    artifact_ordinal=artifact_ordinal,
                    disposition="quarantined",
                )
            if record.availability_state in {"missing", "unavailable"}:
                raise RawCaptureArtifactUnavailableError(
                    capture_id=capture_id,
                    artifact_ordinal=artifact_ordinal,
                    disposition=record.availability_state,
                )
            if not record.ordinary_available:
                raise WorkspaceIntegrityError(
                    "raw Capture artifact is not verified ordinary-available custody"
                )
            try:
                cas.verify_record(record)
                raw = cas.path_for_digest(record.sha256).read_bytes()
            except (EvidenceStoreError, OSError) as exc:
                raise WorkspaceIntegrityError(
                    "raw Capture artifact CAS bytes are unavailable or corrupt"
                ) from exc
            if len(raw) != record.length or not hmac.compare_digest(
                hashlib.sha256(raw).hexdigest(), record.sha256
            ):
                raise WorkspaceIntegrityError(
                    "raw Capture artifact CAS bytes changed during the committed read"
                )
            descriptor = deep_freeze(
                {
                    "capture_id": capture_id,
                    "mission_id": mission_id,
                    "artifact_ordinal": artifact_ordinal,
                    "role": str(row["role"]),
                    "logical_name": str(row["logical_name"]),
                    "blob_sha256": record.sha256,
                    "media_type": record.media_type,
                    "encoding": record.encoding,
                }
            )
        return descriptor, raw

    def list_mission_raw_captures(
        self,
        mission_id: str,
    ) -> tuple[Mapping[str, Any], ...]:
        """Enumerate immutable raw captures belonging to one Mission."""

        mission_id = _require_text(mission_id, "mission_id")
        with self._connection(read_only=True) as connection:
            capture_ids = tuple(
                str(row["capture_id"])
                for row in connection.execute(
                    "SELECT capture_id FROM raw_capture WHERE mission_id = ? "
                    "ORDER BY capture_id",
                    (mission_id,),
                )
            )
        return tuple(self.read_raw_capture(capture_id) for capture_id in capture_ids)

    def commit_evidence_meaning_revision(
        self,
        *,
        executive_epoch_id: str,
        record: EvidenceItemRevision,
        sources: Sequence[Mapping[str, Any]],
        interpreted_inputs: Sequence[Mapping[str, Any]] = (),
        expected_head_revision: int | None,
        expected_head_payload_digest: str | None,
        expected_dependency_heads: Mapping[str, tuple[int, str]] | None = None,
        lease: WriterLease,
        command_id: str,
        actor: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        """Commit one independently correctable Evidence meaning over exact capture scopes."""

        if type(record) is not EvidenceItemRevision:
            raise TypeError("Evidence meaning requires an exact EvidenceItemRevision")
        if (
            record.subtype == CANDIDATE_A1_TRIAGE_EVIDENCE_SUBTYPE
            or record.evidence_id.startswith(CANDIDATE_A1_TRIAGE_EVIDENCE_ID_PREFIX)
            or record.subtype in ADMISSION_RESERVED_SUBTYPES
            or record.evidence_id.startswith(ADMISSION_RESERVED_PREFIXES)
        ):
            raise ValueError(
                "reserved Candidate/Admission Evidence requires its dedicated role-separated route"
            )
        if record.availability_state != "verified_available" or record.blob_roles:
            raise ValueError(
                "Evidence meaning must be available through exact owner inputs, not private Blob roles"
            )
        if (expected_head_revision is None) != (expected_head_payload_digest is None):
            raise ValueError(
                "Evidence target revision and digest must be supplied together"
            )
        expected_revision = (
            1 if expected_head_revision is None else expected_head_revision + 1
        )
        if record.revision != expected_revision:
            raise ValueError(
                "Evidence meaning revision must be contiguous with its expected head"
            )
        source_rows = tuple(deep_thaw(item) for item in sources)
        input_rows = tuple(deep_thaw(item) for item in interpreted_inputs)
        if source_rows and input_rows:
            raise ValueError(
                "capture interpretation and derived Evidence are separate owner routes"
            )
        if not source_rows and len(input_rows) < 2:
            raise ValueError(
                "derived Evidence requires at least two exact interpreted-owner inputs"
            )
        for item in source_rows:
            if not isinstance(item, Mapping) or set(item) != {
                "source_ordinal",
                "capture_id",
                "artifact_ordinal",
                "exact_scope",
            }:
                raise ValueError("Evidence capture source has the wrong closed shape")
            _require_text(item["capture_id"], "Evidence source capture_id")
            if not isinstance(item["exact_scope"], Mapping) or not item["exact_scope"]:
                raise ValueError(
                    "Evidence source exact_scope must be a non-empty object"
                )
        ordered_sources = tuple(
            sorted(source_rows, key=lambda item: item["source_ordinal"])
        )
        if [item["source_ordinal"] for item in ordered_sources] != list(
            range(len(ordered_sources))
        ) or any(
            isinstance(item["artifact_ordinal"], bool)
            or not isinstance(item["artifact_ordinal"], int)
            or item["artifact_ordinal"] < 0
            for item in ordered_sources
        ):
            raise ValueError(
                "Evidence source ordinals must be contiguous and artifact ordinals non-negative"
            )
        input_keys: list[tuple[str, str, int]] = []
        for item in input_rows:
            if not isinstance(item, Mapping) or set(item) != {
                "kind",
                "identity",
                "revision",
                "payload_sha256",
            }:
                raise ValueError(
                    "interpreted Evidence input has the wrong closed shape"
                )
            kind = _require_text(item["kind"], "interpreted Evidence input kind")
            identity = _require_text(
                item["identity"],
                "interpreted Evidence input identity",
            )
            if kind not in {"candidate", "evidence"}:
                raise ValueError(
                    "derived Evidence accepts only Candidate or Evidence revisions"
                )
            TypedWorkspaceId(
                IdentityKind.CANDIDATE if kind == "candidate" else IdentityKind.CONTEXT,
                identity,
            )
            revision = item["revision"]
            payload_sha256 = item["payload_sha256"]
            if (
                isinstance(revision, bool)
                or not isinstance(revision, int)
                or revision < 1
                or not isinstance(payload_sha256, str)
                or re.fullmatch(r"[0-9a-f]{64}", payload_sha256) is None
            ):
                raise ValueError(
                    "interpreted Evidence input requires an exact revision and payload SHA-256"
                )
            input_keys.append((kind, identity, revision))
        if len(set(input_keys)) != len(input_keys):
            raise ValueError(
                "derived Evidence inputs must be distinct exact owner revisions"
            )
        evidence_payload = record.to_payload()
        evidence_subject = deep_thaw(evidence_payload["subject"])
        embedded_inputs = evidence_subject.get("interpreted_owner_inputs")
        if input_rows:
            if embedded_inputs is not None and canonical_json_bytes(
                embedded_inputs
            ) != canonical_json_bytes(input_rows):
                raise ValueError(
                    "Evidence subject interpreted-owner inputs differ from the command inputs"
                )
            evidence_subject["interpreted_owner_inputs"] = list(input_rows)
        elif embedded_inputs is not None:
            raise ValueError(
                "capture interpretation cannot carry derived interpreted-owner inputs"
            )
        evidence_payload["subject"] = evidence_subject
        evidence_digest = canonical_payload(evidence_payload).sha256
        auxiliary: list[AuxiliaryWrite] = [
            AuxiliaryWrite(
                AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                {
                    "evidence_id": record.evidence_id,
                    "revision": record.revision,
                    "subtype": record.subtype,
                    "subject_json": evidence_subject,
                    "exact_scope_json": {"scope": record.exact_scope},
                    "rigor": record.rigor,
                    "limitations_json": list(record.limitations),
                    "non_inferences_json": list(record.non_inferences),
                    "security_json": {"classification": record.security_classification},
                    "retention_json": {"policy": record.retention},
                    "availability_state": record.availability_state,
                    "payload_digest": evidence_digest,
                },
            )
        ]
        auxiliary.extend(
            AuxiliaryWrite(
                AuxiliaryTable.EVIDENCE_CAPTURE_SOURCE,
                {
                    "evidence_id": record.evidence_id,
                    "evidence_revision": record.revision,
                    "source_ordinal": int(item["source_ordinal"]),
                    "capture_id": str(item["capture_id"]),
                    "artifact_ordinal": int(item["artifact_ordinal"]),
                    "exact_scope_json": item["exact_scope"],
                },
            )
            for item in ordered_sources
        )
        semantic_record = dict(evidence_payload)
        semantic_record.pop("revision")
        semantic_payload = {
            "record": semantic_record,
            "sources": list(ordered_sources),
            "interpreted_inputs": list(input_rows),
        }
        advance = EvidenceHeadAdvance(
            evidence_id=record.evidence_id,
            target_revision=record.revision,
            target_payload_digest=evidence_digest,
            expected_revision=expected_head_revision,
            expected_payload_digest=expected_head_payload_digest,
        )
        return self._apply_successor_storage_command(
            family=RevisionCommandFamily.EVIDENCE,
            lease=lease,
            command_id=command_id,
            actor=actor,
            command_kind=_EVIDENCE_MEANING_COMMAND_KIND,
            executive_epoch_id=executive_epoch_id,
            request={
                "evidence_id": record.evidence_id,
                "semantic_payload_digest": canonical_payload(semantic_payload).sha256,
            },
            semantic_payload=semantic_payload,
            auxiliary_writes=tuple(auxiliary),
            evidence_head_advances=(advance,),
            target_head_key=f"evidence:{record.evidence_id}",
            expected_target_revision=expected_head_revision,
            expected_target_payload_digest=expected_head_payload_digest,
            dependency_heads=expected_dependency_heads,
            expected_canonical_authority_digest=(expected_canonical_authority_digest),
        )

    def commit_candidate_a1_triage_revision(
        self,
        *,
        executive_epoch_id: str,
        record: CandidateA1TriageRecord,
        source: Mapping[str, Any],
        lease: WriterLease,
        command_id: str,
        actor: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        """Commit one immutable independent triage finding for one exact A1."""

        if type(record) is not CandidateA1TriageRecord:
            raise TypeError(
                "Candidate A1 triage requires an exact CandidateA1TriageRecord"
            )
        record.verify_prepared()
        evidence = record.evidence
        if (
            evidence.revision != 1
            or evidence.subtype != CANDIDATE_A1_TRIAGE_EVIDENCE_SUBTYPE
            or not evidence.evidence_id.startswith(
                CANDIDATE_A1_TRIAGE_EVIDENCE_ID_PREFIX
            )
            or evidence.blob_roles
            or evidence.availability_state != "verified_available"
        ):
            raise ValueError(
                "Candidate A1 triage Evidence is not the exact immutable reserved subtype"
            )
        if not isinstance(source, Mapping) or set(source) != {
            "capture_id",
            "artifact_ordinal",
            "exact_scope",
        }:
            raise ValueError(
                "Candidate A1 triage requires one exact captured submission source"
            )
        capture_id = _require_text(source["capture_id"], "triage source capture_id")
        artifact_ordinal = source["artifact_ordinal"]
        exact_scope = source["exact_scope"]
        if (
            isinstance(artifact_ordinal, bool)
            or not isinstance(artifact_ordinal, int)
            or artifact_ordinal != 0
            or not isinstance(exact_scope, Mapping)
            or set(exact_scope)
            != {
                "kind",
                "candidate_id",
                "candidate_revision",
                "candidate_digest",
                "grant_id",
            }
            or exact_scope
            != {
                "kind": "candidate_a1_triage_submission",
                "candidate_id": record.candidate_ref.candidate_id,
                "candidate_revision": record.candidate_ref.revision,
                "candidate_digest": record.candidate_ref.digest_sha256,
                "grant_id": record.reviewer.grant_id,
            }
        ):
            raise ValueError(
                "Candidate A1 triage source scope differs from the frozen review"
            )
        evidence_payload = evidence.to_payload()
        evidence_digest = canonical_payload(evidence_payload).sha256
        if evidence_digest != record.payload_digest:
            raise ValueError("Candidate A1 triage Evidence digest is stale")
        evidence_subject = deep_thaw(evidence_payload["subject"])
        auxiliary = (
            AuxiliaryWrite(
                AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                {
                    "evidence_id": evidence.evidence_id,
                    "revision": 1,
                    "subtype": evidence.subtype,
                    "subject_json": evidence_subject,
                    "exact_scope_json": {"scope": evidence.exact_scope},
                    "rigor": evidence.rigor,
                    "limitations_json": list(evidence.limitations),
                    "non_inferences_json": list(evidence.non_inferences),
                    "security_json": {
                        "classification": evidence.security_classification
                    },
                    "retention_json": {"policy": evidence.retention},
                    "availability_state": evidence.availability_state,
                    "payload_digest": evidence_digest,
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.EVIDENCE_CAPTURE_SOURCE,
                {
                    "evidence_id": evidence.evidence_id,
                    "evidence_revision": 1,
                    "source_ordinal": 0,
                    "capture_id": capture_id,
                    "artifact_ordinal": artifact_ordinal,
                    "exact_scope_json": deep_thaw(exact_scope),
                },
            ),
        )
        semantic_record = dict(evidence_payload)
        semantic_record.pop("revision")
        semantic_sources = [
            {
                "source_ordinal": 0,
                "capture_id": capture_id,
                "artifact_ordinal": artifact_ordinal,
                "exact_scope": deep_thaw(exact_scope),
            }
        ]
        semantic_payload = {
            "record": semantic_record,
            "sources": semantic_sources,
            "interpreted_inputs": [],
        }
        return self._apply_successor_storage_command(
            family=RevisionCommandFamily.EVIDENCE,
            lease=lease,
            command_id=_require_text(command_id, "command_id"),
            actor=_require_text(actor, "actor"),
            command_kind=_CANDIDATE_A1_TRIAGE_COMMAND_KIND,
            executive_epoch_id=_require_text(
                executive_epoch_id,
                "executive_epoch_id",
            ),
            request={
                "evidence_id": evidence.evidence_id,
                "semantic_payload_digest": canonical_payload(semantic_payload).sha256,
            },
            semantic_payload=semantic_payload,
            auxiliary_writes=auxiliary,
            evidence_head_advances=(
                EvidenceHeadAdvance(
                    evidence_id=evidence.evidence_id,
                    target_revision=1,
                    target_payload_digest=evidence_digest,
                ),
            ),
            target_head_key=f"evidence:{evidence.evidence_id}",
            expected_target_revision=None,
            expected_target_payload_digest=None,
            dependency_heads=None,
            expected_canonical_authority_digest=(expected_canonical_authority_digest),
        )

    def _commit_complete_claim_admission_record(
        self,
        *,
        executive_epoch_id: str,
        record: AdmissionCaseRecord | AdmissionReviewRecord | AdmissionDecisionRecord,
        source: Mapping[str, Any] | None,
        lease: WriterLease,
        command_id: str,
        actor: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        if type(record) not in {
            AdmissionCaseRecord,
            AdmissionReviewRecord,
            AdmissionDecisionRecord,
        }:
            raise TypeError("complete-claim Admission requires one exact typed record")
        record.verify_prepared()
        evidence = record.evidence
        command_kind = {
            AdmissionCaseRecord: _ADMISSION_CASE_COMMAND_KIND,
            AdmissionReviewRecord: _ADMISSION_REVIEW_COMMAND_KIND,
            AdmissionDecisionRecord: _ADMISSION_DECISION_COMMAND_KIND,
        }[type(record)]
        expected_subtype = {
            AdmissionCaseRecord: ADMISSION_CASE_EVIDENCE_SUBTYPE,
            AdmissionReviewRecord: ADMISSION_REVIEW_EVIDENCE_SUBTYPE,
            AdmissionDecisionRecord: ADMISSION_DECISION_EVIDENCE_SUBTYPE,
        }[type(record)]
        if (
            evidence.revision != 1
            or evidence.subtype != expected_subtype
            or evidence.blob_roles
            or evidence.availability_state != "verified_available"
            or evidence.canonical_effect != "none"
        ):
            raise ValueError("complete-claim Admission Evidence boundary is invalid")
        sources: list[Mapping[str, Any]] = []
        auxiliary: list[AuxiliaryWrite] = [
            AuxiliaryWrite(
                AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                {
                    "evidence_id": evidence.evidence_id,
                    "revision": 1,
                    "subtype": evidence.subtype,
                    "subject_json": deep_thaw(evidence.subject),
                    "exact_scope_json": {"scope": evidence.exact_scope},
                    "rigor": evidence.rigor,
                    "limitations_json": list(evidence.limitations),
                    "non_inferences_json": list(evidence.non_inferences),
                    "security_json": {"classification": evidence.security_classification},
                    "retention_json": {"policy": evidence.retention},
                    "availability_state": evidence.availability_state,
                    "payload_digest": record.payload_digest,
                },
            )
        ]
        if type(record) is AdmissionCaseRecord:
            if source is not None:
                raise ValueError("Admission Case is mechanically derived and accepts no bytes")
        else:
            if not isinstance(source, Mapping) or set(source) != {
                "capture_id",
                "artifact_ordinal",
                "exact_scope",
            }:
                raise ValueError("Admission submission requires one exact captured source")
            actor_provenance = (
                record.reviewer if type(record) is AdmissionReviewRecord else record.admitter
            )
            expected_scope: dict[str, Any] = {
                "kind": (
                    "complete_claim_admission_review_submission"
                    if type(record) is AdmissionReviewRecord
                    else "complete_claim_admission_decision_submission"
                ),
                "candidate_id": record.candidate_ref.candidate_id,
                "candidate_revision": record.candidate_ref.revision,
                "candidate_digest": record.candidate_ref.digest_sha256,
                "case_id": record.case_ref.evidence_id,
                "case_digest": record.case_ref.payload_sha256,
                "grant_id": actor_provenance.grant_id,
            }
            if type(record) is AdmissionDecisionRecord:
                expected_scope.update(
                    {
                        "review_id": record.review_ref.evidence_id,
                        "review_digest": record.review_ref.payload_sha256,
                    }
                )
            if (
                source["artifact_ordinal"] != 0
                or source["exact_scope"] != expected_scope
            ):
                raise ValueError("Admission submission scope differs from its exact record")
            source_row = {
                "source_ordinal": 0,
                "capture_id": _require_text(source["capture_id"], "Admission capture_id"),
                "artifact_ordinal": 0,
                "exact_scope": expected_scope,
            }
            sources.append(source_row)
            auxiliary.append(
                AuxiliaryWrite(
                    AuxiliaryTable.EVIDENCE_CAPTURE_SOURCE,
                    {
                        "evidence_id": evidence.evidence_id,
                        "evidence_revision": 1,
                        "source_ordinal": 0,
                        "capture_id": source_row["capture_id"],
                        "artifact_ordinal": 0,
                        "exact_scope_json": expected_scope,
                    },
                )
            )
        evidence_payload = evidence.to_payload()
        if canonical_payload(evidence_payload).sha256 != record.payload_digest:
            raise ValueError("complete-claim Admission payload digest is stale")
        semantic_record = dict(evidence_payload)
        semantic_record.pop("revision")
        semantic_payload = {
            "record": semantic_record,
            "sources": sources,
            "interpreted_inputs": [],
        }
        return self._apply_successor_storage_command(
            family=RevisionCommandFamily.EVIDENCE,
            lease=lease,
            command_id=_require_text(command_id, "command_id"),
            actor=_require_text(actor, "actor"),
            command_kind=command_kind,
            executive_epoch_id=_require_text(executive_epoch_id, "executive_epoch_id"),
            request={
                "evidence_id": evidence.evidence_id,
                "semantic_payload_digest": canonical_payload(semantic_payload).sha256,
            },
            semantic_payload=semantic_payload,
            auxiliary_writes=tuple(auxiliary),
            evidence_head_advances=(
                EvidenceHeadAdvance(
                    evidence_id=evidence.evidence_id,
                    target_revision=1,
                    target_payload_digest=record.payload_digest,
                ),
            ),
            target_head_key=f"evidence:{evidence.evidence_id}",
            expected_target_revision=None,
            expected_target_payload_digest=None,
            dependency_heads=None,
            expected_canonical_authority_digest=expected_canonical_authority_digest,
        )

    def commit_complete_claim_admission_case(
        self,
        *,
        executive_epoch_id: str,
        record: AdmissionCaseRecord,
        lease: WriterLease,
        command_id: str,
        actor: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        return self._commit_complete_claim_admission_record(
            executive_epoch_id=executive_epoch_id,
            record=record,
            source=None,
            lease=lease,
            command_id=command_id,
            actor=actor,
            expected_canonical_authority_digest=expected_canonical_authority_digest,
        )

    def commit_complete_claim_admission_review(
        self,
        *,
        executive_epoch_id: str,
        record: AdmissionReviewRecord,
        source: Mapping[str, Any],
        lease: WriterLease,
        command_id: str,
        actor: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        return self._commit_complete_claim_admission_record(
            executive_epoch_id=executive_epoch_id,
            record=record,
            source=source,
            lease=lease,
            command_id=command_id,
            actor=actor,
            expected_canonical_authority_digest=expected_canonical_authority_digest,
        )

    def commit_complete_claim_admission_decision(
        self,
        *,
        executive_epoch_id: str,
        record: AdmissionDecisionRecord,
        source: Mapping[str, Any],
        lease: WriterLease,
        command_id: str,
        actor: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        return self._commit_complete_claim_admission_record(
            executive_epoch_id=executive_epoch_id,
            record=record,
            source=source,
            lease=lease,
            command_id=command_id,
            actor=actor,
            expected_canonical_authority_digest=expected_canonical_authority_digest,
        )

    def read_complete_claim_admission_case(
        self,
        case_ref: AdmissionEvidenceRef,
    ) -> AdmissionCaseRecord:
        with self._connection(read_only=True) as connection:
            return _admission_case_from_connection(connection, case_ref)

    def read_complete_claim_admission_review(
        self,
        review_ref: AdmissionEvidenceRef,
    ) -> AdmissionReviewRecord:
        with self._connection(read_only=True) as connection:
            return _admission_review_from_connection(connection, review_ref)

    def read_complete_claim_admission_decision(
        self,
        decision_ref: AdmissionEvidenceRef,
    ) -> AdmissionDecisionRecord:
        with self._connection(read_only=True) as connection:
            evidence = _admission_evidence_from_connection(
                connection,
                evidence_id=decision_ref.evidence_id,
                subtype=ADMISSION_DECISION_EVIDENCE_SUBTYPE,
            )
            if evidence is None:
                raise StaleCommandError("Admission Decision is absent")
            record = admission_decision_from_evidence(evidence)
            if record.payload_digest != decision_ref.payload_sha256 or decision_ref.revision != 1:
                raise StaleCommandError("Admission Decision ref is stale")
            return record

    def rebind_admitted_result(
        self,
        *,
        mission_id: str,
        admission_decision_ref: AdmissionEvidenceRef,
        source_canonical_authority_digest: str,
        target_canonical_snapshot: CanonicalStateSnapshot,
        selected_release_sha: str,
        dry_run: bool = False,
    ) -> AdmittedResultRebindResult:
        """Bind one admitted result while the Mission is inactive at checkpoint.

        This is the sole Mathematical-Research Store mutation used by the
        operator-owned canonical writer.  It does not decide mathematics,
        alter owner heads, admit a successor, or publish anything.  It only
        advances the Workspace's canonical authority to the exact selected
        release whose Research State already contains the Decision-derived
        admitted result.
        """

        mission_id = _require_text(mission_id, "mission_id")
        if type(dry_run) is not bool:
            raise TypeError("dry_run must be bool")
        if type(admission_decision_ref) is not AdmissionEvidenceRef:
            raise TypeError(
                "admitted-result rebind requires an exact AdmissionEvidenceRef"
            )
        if (
            not isinstance(source_canonical_authority_digest, str)
            or re.fullmatch(
                r"[0-9a-f]{64}", source_canonical_authority_digest
            )
            is None
        ):
            raise ValueError(
                "source_canonical_authority_digest must be lowercase SHA-256"
            )
        if (
            not isinstance(selected_release_sha, str)
            or re.fullmatch(r"[0-9a-f]{40}", selected_release_sha) is None
        ):
            raise ValueError("selected_release_sha must be one full Git SHA")

        target_authority = _verified_live_canonical_authority(
            target_canonical_snapshot
        )
        target_authority_payload = canonical_payload(target_authority)
        if target_authority["source_commit"] != selected_release_sha:
            raise StaleCommandError(
                "selected release differs from the target canonical snapshot"
            )

        request = {
            "contract": _ADMITTED_RESULT_REBIND_CONTRACT,
            "project_id": self.project_id,
            "mission_id": mission_id,
            "admission_decision_ref": admission_decision_ref.to_payload(),
            "source_canonical_authority_digest": (
                source_canonical_authority_digest
            ),
            "target_canonical_authority_digest": target_authority_payload.sha256,
            "selected_release_sha": selected_release_sha,
        }
        command_material = canonical_payload(request)
        command_id = f"admitted-result-rebind:{command_material.sha256}"
        bound_request = canonical_payload(
            {
                "project_id": self.project_id,
                "root_identity": self.paths.root_identity,
                "command_id": command_id,
                "command_kind": _ADMITTED_RESULT_REBIND_COMMAND_KIND,
                "actor": _ADMITTED_RESULT_REBIND_ACTOR,
                "request": request,
                "canonical_effect": "exact_authorized_delta",
            }
        )
        now = self._clock()
        outcome: CommandOutcome

        with self._connection() as connection:
            self.paths.revalidate_physical(
                require_root=True, require_database=True
            )
            connection.execute("BEGIN IMMEDIATE")
            try:
                replay = self._replay_if_present(
                    connection,
                    command_id=command_id,
                    actor=_ADMITTED_RESULT_REBIND_ACTOR,
                    request_digest=bound_request.sha256,
                )
                if replay is not None:
                    connection.execute("ROLLBACK")
                    outcome = replay
                else:
                    metadata = self._metadata(connection)
                    if int(metadata["root_digest_version"]) == 6:
                        self._verify_current_boundary(connection)
                    source_authority = _validated_current_canonical_authority_json(
                        str(metadata["canonical_authority_json"])
                    )
                    if not is_direct_mission_generation(
                        int(metadata["schema_version"]),
                        int(metadata["root_digest_version"]),
                        str(metadata["operating_mode"]),
                    ):
                        raise WorkspaceIntegrityError(
                            "admitted-result rebind requires a supported direct Mission store"
                        )
                    if (
                        metadata["current_writer_epoch"] is not None
                        or str(metadata["lifecycle"]) != "quiesced"
                    ):
                        raise StaleWriterError(
                            "admitted-result rebind requires one inactive quiesced Mission"
                        )
                    if (
                        str(metadata["canonical_authority_digest"])
                        != source_canonical_authority_digest
                        or canonical_payload(source_authority).sha256
                        != source_canonical_authority_digest
                    ):
                        raise StaleCommandError(
                            "admitted-result rebind source canonical authority is stale"
                        )
                    if source_canonical_authority_digest == (
                        target_authority_payload.sha256
                    ):
                        raise StaleCommandError(
                            "canonical authority already equals the selected target without the exact rebind"
                        )

                    active_epochs = _active_executive_epoch_chains_from_connection(
                        connection,
                        mission_id,
                    )
                    checkpoint = _latest_mission_checkpoint_from_connection(
                        connection,
                        mission_id,
                    )
                    latest_epoch_event = connection.execute(
                        "SELECT executive_epoch_id, event_kind, project_commit_no "
                        "FROM executive_epoch_event WHERE mission_id = ? "
                        "ORDER BY project_commit_no DESC, event_ordinal DESC LIMIT 1",
                        (mission_id,),
                    ).fetchone()
                    if (
                        active_epochs
                        or checkpoint is None
                        or latest_epoch_event is None
                        or str(latest_epoch_event["event_kind"]) != "checkpointed"
                        or str(latest_epoch_event["executive_epoch_id"])
                        != checkpoint["executive_epoch_id"]
                        or int(latest_epoch_event["project_commit_no"])
                        != int(checkpoint["project_commit_no"])
                    ):
                        raise StaleCommandError(
                            "admitted-result rebind requires the exact natural checkpoint boundary"
                        )

                    evidence = _admission_evidence_from_connection(
                        connection,
                        evidence_id=admission_decision_ref.evidence_id,
                        subtype=ADMISSION_DECISION_EVIDENCE_SUBTYPE,
                    )
                    if evidence is None:
                        raise StaleCommandError(
                            "admitted-result rebind Admission Decision is absent"
                        )
                    decision = admission_decision_from_evidence(evidence)
                    if (
                        admission_decision_ref.revision != 1
                        or decision.payload_digest
                        != admission_decision_ref.payload_sha256
                        or decision.disposition != ADMISSION_DECISION_AUTHORIZE
                        or decision.candidate_ref.mission_id != mission_id
                    ):
                        raise StaleCommandError(
                            "admitted-result rebind requires one exact authorizing Decision"
                        )

                    candidate_ref = decision.candidate_ref
                    candidate_row = connection.execute(
                        "SELECT payload_json, payload_digest FROM candidate_revision "
                        "WHERE object_id = ? AND revision = ?",
                        (candidate_ref.candidate_id, candidate_ref.revision),
                    ).fetchone()
                    if (
                        candidate_row is None
                        or str(candidate_row["payload_digest"])
                        != candidate_ref.digest_sha256
                    ):
                        raise StaleCommandError(
                            "admitted-result rebind Candidate is absent or stale"
                        )
                    candidate = loads_strict_json_object(
                        str(candidate_row["payload_json"])
                    )
                    a1 = _candidate_a1_material(
                        self,
                        connection,
                        candidate=candidate,
                        candidate_revision=candidate_ref.revision,
                        candidate_digest=candidate_ref.digest_sha256,
                        metadata=metadata,
                        require_open=True,
                    )
                    if a1["triage_disposition"] != (
                        CANDIDATE_A1_TRIAGE_ADMISSION_READY
                    ):
                        raise StaleCommandError(
                            "admitted-result rebind requires admission_ready A1 triage"
                        )

                    from .canonical_admission import admitted_result_from_decision

                    admitted_result = admitted_result_from_decision(decision)
                    target_project = target_canonical_snapshot.state.get("project")
                    if (
                        not isinstance(target_project, Mapping)
                        or target_project.get("id") != self.project_id
                        or target_project.get("proof_status")
                        != admitted_result["disposition"]
                        or deep_thaw(target_project.get("admitted_result"))
                        != admitted_result
                        or "active_target" in target_project
                    ):
                        raise StaleCommandError(
                            "selected release does not contain the exact admitted result"
                        )

                    checkpoint_ref = {
                        "checkpoint_id": checkpoint["checkpoint_id"],
                        "payload_sha256": checkpoint["payload_digest"],
                    }
                    authorization = {
                        "authority_kind": "admitted_result_rebind",
                        "contract": _ADMITTED_RESULT_REBIND_CONTRACT,
                        "project_id": self.project_id,
                        "mission_id": mission_id,
                        "admitted_result": admitted_result,
                        "source_canonical_authority": deep_thaw(source_authority),
                        "source_canonical_authority_digest": (
                            source_canonical_authority_digest
                        ),
                        "target_canonical_authority": deep_thaw(target_authority),
                        "target_canonical_authority_digest": (
                            target_authority_payload.sha256
                        ),
                        "selected_release_sha": selected_release_sha,
                        "predecessor_checkpoint_ref": checkpoint_ref,
                    }
                    authorization_payload = canonical_payload(authorization)
                    current_commit = int(metadata["current_project_commit"])
                    commit_no = current_commit + 1
                    sequence_no = int(
                        connection.execute(
                            "SELECT COALESCE(MAX(sequence_no), 0) + 1 "
                            "FROM transition_journal"
                        ).fetchone()[0]
                    )
                    predecessor_digest = metadata["transition_head_digest"]
                    last_epoch = int(
                        connection.execute(
                            "SELECT COALESCE(MAX(epoch), 0) FROM writer_epoch"
                        ).fetchone()[0]
                    )
                    writer_epoch = last_epoch + 1
                    writer_values = {
                        "epoch": writer_epoch,
                        "project_id": self.project_id,
                        "owner": _ADMITTED_RESULT_REBIND_ACTOR,
                        "lifecycle": "quiesced",
                        "creation_basis": command_id,
                        "predecessor_epoch": last_epoch or None,
                        "takeover_evidence_json": None,
                        "created_at": now,
                        "closed_at": now,
                    }
                    connection.execute(
                        "INSERT INTO writer_epoch("
                        "epoch, project_id, owner, lifecycle, creation_basis, "
                        "predecessor_epoch, takeover_evidence_json, created_at, "
                        "closed_at, row_digest) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            *(
                                writer_values[column]
                                for column in _WRITER_DIGEST_COLUMNS
                            ),
                            _writer_digest(writer_values),
                        ),
                    )

                    changed_heads = canonical_payload([])
                    auxiliary_writes = canonical_payload([])
                    evidence_advances = canonical_payload([])
                    transition_body = {
                        "sequence_no": sequence_no,
                        "project_id": self.project_id,
                        "project_commit_no": commit_no,
                        "command_id": command_id,
                        "command_kind": _ADMITTED_RESULT_REBIND_COMMAND_KIND,
                        "request_digest": bound_request.sha256,
                        "actor": _ADMITTED_RESULT_REBIND_ACTOR,
                        "writer_epoch": writer_epoch,
                        "changed_heads": [],
                        "auxiliary_writes_digest": auxiliary_writes.sha256,
                        "evidence_head_advances_digest": evidence_advances.sha256,
                        "authorization_digest": authorization_payload.sha256,
                        "canonical_effect": "exact_authorized_delta",
                        "predecessor_digest": predecessor_digest,
                        "created_at": now,
                    }
                    if int(metadata["root_digest_version"]) == 6:
                        transition_body["changed_head_rows_digest"] = changed_heads.sha256
                    transition_digest = _digest(
                        canonical_json_bytes(transition_body)
                    )
                    connection.execute(
                        "INSERT INTO project_commit("
                        "commit_no, project_id, root_digest, canonical_authority_digest, "
                        "transition_head_digest, command_id, created_by, created_at"
                        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            commit_no,
                            self.project_id,
                            "0" * 64,
                            target_authority_payload.sha256,
                            transition_digest,
                            command_id,
                            _ADMITTED_RESULT_REBIND_ACTOR,
                            now,
                        ),
                    )
                    root_digest = self._head_root_digest(
                        connection,
                        canonical_authority_digest=target_authority_payload.sha256,
                    )
                    connection.execute(
                        "UPDATE project_commit SET root_digest = ? WHERE commit_no = ?",
                        (root_digest, commit_no),
                    )
                    connection.execute(
                        "INSERT INTO transition_journal("
                        "sequence_no, project_id, project_commit_no, command_id, "
                        "command_kind, request_digest, actor, writer_epoch, "
                        "changed_heads_json, auxiliary_writes_json, "
                        "auxiliary_writes_digest, authorization_json, "
                        "evidence_head_advances_json, evidence_head_advances_digest, "
                        "canonical_effect, predecessor_digest, digest_sha256, created_at"
                        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            sequence_no,
                            self.project_id,
                            commit_no,
                            command_id,
                            _ADMITTED_RESULT_REBIND_COMMAND_KIND,
                            bound_request.sha256,
                            _ADMITTED_RESULT_REBIND_ACTOR,
                            writer_epoch,
                            changed_heads.text,
                            auxiliary_writes.text,
                            auxiliary_writes.sha256,
                            authorization_payload.text,
                            evidence_advances.text,
                            evidence_advances.sha256,
                            "exact_authorized_delta",
                            predecessor_digest,
                            transition_digest,
                            now,
                        ),
                    )
                    if int(metadata["root_digest_version"]) == 6:
                        connection.execute(
                            "UPDATE transition_journal SET changed_head_rows_json = ? WHERE command_id = ?",
                            (changed_heads.text, command_id),
                        )
                    inner_result = {
                        "schema_version": (
                            "mathematical_research.admitted_result_rebind_result.v1"
                        ),
                        "mission_id": mission_id,
                        "project_id": self.project_id,
                        "workspace_root": str(self.paths.root),
                        "selected_release_sha": selected_release_sha,
                        "admission_decision_ref": {
                            "id": admission_decision_ref.evidence_id,
                            "digest_sha256": admission_decision_ref.payload_sha256,
                        },
                        "source_canonical_authority_digest": (
                            source_canonical_authority_digest
                        ),
                        "target_canonical_authority_digest": (
                            target_authority_payload.sha256
                        ),
                        "predecessor_checkpoint_ref": checkpoint["checkpoint_id"],
                        "successor_admitted": False,
                    }
                    result_payload = canonical_payload(
                        {
                            "result": inner_result,
                            "project_commit": commit_no,
                            "root_digest": root_digest,
                            "transition_digest": transition_digest,
                            "changed_heads": [],
                            "auxiliary_writes_digest": auxiliary_writes.sha256,
                            "evidence_head_advances_digest": (
                                evidence_advances.sha256
                            ),
                            "auxiliary_write_count": 0,
                            "canonical_effect": "exact_authorized_delta",
                        }
                    )
                    self._insert_command_result(
                        connection,
                        command_id=command_id,
                        actor=_ADMITTED_RESULT_REBIND_ACTOR,
                        request_digest=bound_request.sha256,
                        writer_epoch=writer_epoch,
                        result_payload=result_payload,
                        project_commit_no=commit_no,
                        created_at=now,
                    )
                    connection.execute(
                        "UPDATE workspace_metadata SET canonical_authority_json = ?, "
                        "canonical_authority_digest = ?, current_project_commit = ?, "
                        "current_root_digest = ?, transition_head_digest = ?, "
                        "updated_at = ? WHERE singleton = 1",
                        (
                            target_authority_payload.text,
                            target_authority_payload.sha256,
                            commit_no,
                            root_digest,
                            transition_digest,
                            now,
                        ),
                    )
                    persisted_journal = connection.execute(
                        "SELECT * FROM transition_journal WHERE command_id = ?",
                        (command_id,),
                    ).fetchone()
                    if persisted_journal is None:
                        raise WorkspaceIntegrityError(
                            "admitted-result rebind journal was not persisted"
                        )
                    _admitted_result_rebind_authorization(
                        connection,
                        project_id=self.project_id,
                        journal=persisted_journal,
                        expected_source_authority_digest=(
                            source_canonical_authority_digest
                        ),
                        expected_target_authority_digest=(
                            target_authority_payload.sha256
                        ),
                    )
                    if int(metadata["root_digest_version"]) == 6:
                        self._verify_current_boundary(connection)
                    connection.execute("ROLLBACK" if dry_run else "COMMIT")
                    outcome = CommandOutcome(
                        command_id=command_id,
                        writer_epoch=writer_epoch,
                        replayed=False,
                        project_commit=commit_no,
                        root_digest=root_digest,
                        transition_digest=transition_digest,
                        changed_heads=(),
                        result=_object_from_json(result_payload.text),
                    )
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

        stored = outcome.result.get("result")
        if not isinstance(stored, Mapping):
            raise WorkspaceIntegrityError(
                "admitted-result rebind result envelope is invalid"
            )
        return AdmittedResultRebindResult(
            mission_id=str(stored["mission_id"]),
            project_id=str(stored["project_id"]),
            workspace_root=str(stored["workspace_root"]),
            selected_release_sha=str(stored["selected_release_sha"]),
            admission_decision_id=str(stored["admission_decision_ref"]["id"]),
            admission_decision_digest=str(
                stored["admission_decision_ref"]["digest_sha256"]
            ),
            source_canonical_authority_digest=str(
                stored["source_canonical_authority_digest"]
            ),
            target_canonical_authority_digest=str(
                stored["target_canonical_authority_digest"]
            ),
            predecessor_checkpoint_ref=str(
                stored["predecessor_checkpoint_ref"]
            ),
            project_commit=outcome.project_commit,
            root_digest=outcome.root_digest,
            transition_digest=outcome.transition_digest,
            idempotent=outcome.replayed,
            successor_admitted=bool(stored["successor_admitted"]),
        )

    def read_admitted_result(self, mission_id: str) -> Mapping[str, Any] | None:
        """Read canonical RH truth only from the exact current rebind boundary."""

        mission_id = _require_text(mission_id, "mission_id")
        with self._connection(read_only=True) as connection:
            terminal = _current_admitted_result_from_connection(
                connection,
                project_id=self.project_id,
                mission_id=mission_id,
            )
        return (
            None
            if terminal is None
            else deep_freeze(deep_thaw(terminal["admitted_result"]))
        )

    def read_evidence_meaning_revision(
        self,
        evidence_id: str,
        revision: int | None = None,
    ) -> Mapping[str, Any]:
        """Read one Evidence meaning directly from its owner revision and capture sources."""

        evidence_id = _require_text(evidence_id, "evidence_id")
        if revision is not None and (
            isinstance(revision, bool) or not isinstance(revision, int) or revision < 1
        ):
            raise ValueError("Evidence revision must be positive or None")
        with self._connection(read_only=True) as connection:
            if not connection.in_transaction:
                connection.execute("BEGIN")
            head = _validated_evidence_head_from_connection(connection, evidence_id)
            selected_revision = revision
            if selected_revision is None:
                if head is None:
                    raise StaleCommandError(
                        f"Evidence meaning is absent: {evidence_id}"
                    )
                selected_revision = int(head["revision"])
            payload = _successor_evidence_payload_from_connection(
                connection,
                evidence_id=evidence_id,
                revision=selected_revision,
            )
            if payload is None:
                raise StaleCommandError(
                    f"Evidence meaning revision is absent: {evidence_id}@{selected_revision}"
                )
            row = connection.execute(
                "SELECT * FROM evidence_item_revision "
                "WHERE evidence_id = ? AND revision = ?",
                (evidence_id, selected_revision),
            ).fetchone()
            if head is None or selected_revision != int(head["revision"]):
                journal_index = _validated_journal_index(connection, project_id=self.project_id)
                spec = _AUXILIARY_SPECS[AuxiliaryTable.EVIDENCE_ITEM_REVISION]
                origin = _journaled_auxiliary_origin(
                    connection, project_id=self.project_id,
                    table=AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                    row_values={column: row[column] for column in spec.columns},
                    journal_index=journal_index,
                )
                journal = journal_index.journals_by_commit[origin.project_commit_no][0]
                _validated_evidence_payload_from_row(connection, row, journal=journal)
                _require_evidence_source_references(connection, row, journal)
        thawed = deep_thaw(payload)
        thawed["record"]["revision"] = selected_revision
        thawed["payload_digest"] = str(row["payload_digest"])
        thawed["created_at"] = str(row["created_at"])
        return deep_freeze(thawed)

    def read_candidate_a1_triage_revision(
        self,
        *,
        mission_id: str,
        candidate_id: str,
        candidate_revision: int,
        candidate_digest: str,
    ) -> CandidateA1TriageRecord | None:
        """Read the sole proof-neutral triage finding for one exact Candidate A1."""

        mission_id = _require_text(mission_id, "mission_id")
        candidate_id = _require_text(candidate_id, "candidate_id")
        if (
            isinstance(candidate_revision, bool)
            or not isinstance(candidate_revision, int)
            or candidate_revision < 1
        ):
            raise ValueError("candidate_revision must be positive")
        if (
            not isinstance(candidate_digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", candidate_digest) is None
        ):
            raise ValueError("candidate_digest must be lowercase SHA-256")
        with self._connection(read_only=True) as connection:
            connection.execute("BEGIN")
            if int(self._metadata(connection)["root_digest_version"]) == 6:
                self._verify_current_boundary(connection)
            material = _candidate_a1_triage_from_connection(
                connection,
                mission_id=mission_id,
                candidate_id=candidate_id,
                candidate_revision=candidate_revision,
                candidate_digest=candidate_digest,
            )
        return None if material is None else material[0]

    def list_mission_evidence_meaning_heads(
        self,
        mission_id: str,
    ) -> tuple[Mapping[str, Any], ...]:
        """Enumerate current Evidence-meaning heads belonging to one Mission."""

        mission_id = _require_text(mission_id, "mission_id")
        with self._connection(read_only=True) as connection:
            heads = tuple(
                (str(row["evidence_id"]), int(row["revision"]))
                for row in connection.execute(
                    "SELECT h.evidence_id, h.revision FROM evidence_item_head h "
                    "JOIN evidence_item_revision r ON r.evidence_id = h.evidence_id "
                    "AND r.revision = h.revision "
                    "WHERE r.subtype != ? "
                    "AND substr(h.evidence_id, 1, ?) != ? "
                    "ORDER BY h.evidence_id",
                    (
                        CANDIDATE_A1_TRIAGE_EVIDENCE_SUBTYPE,
                        len(CANDIDATE_A1_TRIAGE_EVIDENCE_ID_PREFIX),
                        CANDIDATE_A1_TRIAGE_EVIDENCE_ID_PREFIX,
                    ),
                )
            )
        result: list[Mapping[str, Any]] = []
        for evidence_id, revision in heads:
            item = self.read_evidence_meaning_revision(evidence_id, revision)
            subject = item["record"].get("subject")
            if isinstance(subject, Mapping) and subject.get("mission_id") == mission_id:
                result.append(item)
        return tuple(result)

    def commit_capture_scope_annotation_revision(
        self,
        *,
        executive_epoch_id: str,
        annotation_id: str,
        capture_id: str,
        exact_scope: Mapping[str, Any],
        lifecycle: str,
        created_epoch_id: str,
        expected_head_revision: int | None,
        expected_head_payload_digest: str | None,
        dependency_heads: Mapping[str, tuple[int, str]] | None = None,
        lease: WriterLease,
        command_id: str,
        actor: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        """Revise the optional exact-scope neutral-material resurfacing annotation."""

        annotation_id = _require_text(annotation_id, "annotation_id")
        capture_id = _require_text(capture_id, "capture_id")
        created_epoch_id = _require_text(created_epoch_id, "created_epoch_id")
        if _require_text(executive_epoch_id, "executive_epoch_id") != created_epoch_id:
            raise ValueError(
                "capture annotation created_epoch_id differs from its active Executive Epoch"
            )
        if not isinstance(exact_scope, Mapping) or not exact_scope:
            raise ValueError(
                "capture annotation exact_scope must be a non-empty object"
            )
        if lifecycle not in {"active", "removed"}:
            raise ValueError("capture annotation lifecycle must be active or removed")
        if (expected_head_revision is None) != (expected_head_payload_digest is None):
            raise ValueError(
                "annotation target revision and digest must be supplied together"
            )
        revision = 1 if expected_head_revision is None else expected_head_revision + 1
        semantic_payload = {
            "annotation_id": annotation_id,
            "capture_id": capture_id,
            "exact_scope": deep_thaw(exact_scope),
            "lifecycle": lifecycle,
        }
        payload_digest = canonical_payload(semantic_payload).sha256
        auxiliary = (
            AuxiliaryWrite(
                AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_REVISION,
                {
                    "annotation_id": annotation_id,
                    "revision": revision,
                    "capture_id": capture_id,
                    "exact_scope_json": exact_scope,
                    "lifecycle": lifecycle,
                    "predecessor_revision": expected_head_revision,
                    "created_actor": actor,
                    "created_epoch_id": created_epoch_id,
                    "payload_digest": payload_digest,
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_HEAD,
                {
                    "annotation_id": annotation_id,
                    "revision": revision,
                    "payload_digest": payload_digest,
                },
            ),
        )
        return self._apply_successor_storage_command(
            family=RevisionCommandFamily.CAPTURE,
            lease=lease,
            command_id=command_id,
            actor=actor,
            command_kind="commit_capture_scope_annotation_revision",
            executive_epoch_id=executive_epoch_id,
            request={
                "annotation_id": annotation_id,
                "semantic_payload_digest": payload_digest,
            },
            semantic_payload=semantic_payload,
            auxiliary_writes=auxiliary,
            target_head_key=f"capture_annotation:{annotation_id}",
            expected_target_revision=expected_head_revision,
            expected_target_payload_digest=expected_head_payload_digest,
            dependency_heads=dependency_heads,
            expected_canonical_authority_digest=(expected_canonical_authority_digest),
        )

    def read_capture_scope_annotation(
        self,
        annotation_id: str,
        revision: int | None = None,
    ) -> Mapping[str, Any]:
        """Read one current or historical exact-scope capture annotation."""

        annotation_id = _require_text(annotation_id, "annotation_id")
        with self._connection(read_only=True) as connection:
            selected_revision = revision
            if selected_revision is None:
                head = _successor_head_from_connection(
                    connection,
                    f"capture_annotation:{annotation_id}",
                )
                if head is None:
                    raise StaleCommandError(
                        f"capture annotation is absent: {annotation_id}"
                    )
                selected_revision = head[0]
            if (
                isinstance(selected_revision, bool)
                or not isinstance(selected_revision, int)
                or selected_revision < 1
            ):
                raise ValueError("annotation revision must be positive or None")
            payload = _successor_annotation_payload_from_connection(
                connection,
                annotation_id=annotation_id,
                revision=selected_revision,
            )
            if payload is None:
                raise StaleCommandError(
                    f"capture annotation revision is absent: {annotation_id}@{selected_revision}"
                )
            row = connection.execute(
                "SELECT annotation_kind, created_actor, created_epoch_id, created_at, "
                "payload_digest FROM capture_scope_annotation_revision "
                "WHERE annotation_id = ? AND revision = ?",
                (annotation_id, selected_revision),
            ).fetchone()
        return deep_freeze(
            {
                **deep_thaw(payload),
                "revision": selected_revision,
                "annotation_kind": str(row["annotation_kind"]),
                "created_actor": str(row["created_actor"]),
                "created_epoch_id": str(row["created_epoch_id"]),
                "created_at": str(row["created_at"]),
                "payload_digest": str(row["payload_digest"]),
            }
        )

    def list_mission_capture_scope_annotation_heads(
        self,
        mission_id: str,
    ) -> tuple[Mapping[str, Any], ...]:
        """Enumerate current capture-scope annotations for one Mission."""

        mission_id = _require_text(mission_id, "mission_id")
        with self._connection(read_only=True) as connection:
            rows = tuple(
                connection.execute(
                    "SELECT h.annotation_id, c.mission_id "
                    "FROM capture_scope_annotation_head h "
                    "JOIN capture_scope_annotation_revision r "
                    "ON r.annotation_id = h.annotation_id "
                    "AND r.revision = h.revision "
                    "JOIN raw_capture c ON c.capture_id = r.capture_id "
                    "ORDER BY h.annotation_id"
                )
            )
        return tuple(
            self.read_capture_scope_annotation(str(row["annotation_id"]))
            for row in rows
            if str(row["mission_id"]) == mission_id
        )

    def commit_context_revision(
        self,
        *,
        executive_epoch_id: str,
        context_id: str,
        payload: Mapping[str, Any],
        expected_head_revision: int | None,
        expected_head_payload_digest: str | None,
        dependency_heads: Mapping[str, tuple[int, str]] | None = None,
        lease: WriterLease,
        command_id: str,
        actor: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        """Commit one first-class Context revision with only adopted head dependencies."""

        context_id = _require_text(context_id, "context_id")
        if not isinstance(payload, Mapping) or not payload:
            raise ValueError("Context payload must be a non-empty semantic object")
        if (expected_head_revision is None) != (expected_head_payload_digest is None):
            raise ValueError(
                "Context target revision and digest must be supplied together"
            )
        write = RevisionWrite(
            object_id=TypedWorkspaceId(IdentityKind.CONTEXT, context_id),
            payload=payload,
            expected_revision=expected_head_revision,
        )
        semantic_payload = deep_thaw(payload)
        return self._apply_successor_storage_command(
            family=RevisionCommandFamily.CONTEXT,
            lease=lease,
            command_id=command_id,
            actor=actor,
            command_kind="commit_context_revision",
            executive_epoch_id=executive_epoch_id,
            request={
                "context_id": context_id,
                "semantic_payload_digest": canonical_payload(semantic_payload).sha256,
            },
            semantic_payload=semantic_payload,
            writes=(write,),
            target_head_key=write.object_id.key,
            expected_target_revision=expected_head_revision,
            expected_target_payload_digest=expected_head_payload_digest,
            dependency_heads=dependency_heads,
            expected_canonical_authority_digest=(expected_canonical_authority_digest),
        )

    def read_context_revision(
        self,
        context_id: str,
        revision: int | None = None,
    ) -> Mapping[str, Any]:
        """Read one current or historical first-class Context revision."""

        object_id = TypedWorkspaceId(IdentityKind.CONTEXT, context_id)
        stored = (
            self.get_head(object_id)
            if revision is None
            else self.get_revision(RevisionRef(object_id, revision))
        )
        if stored is None:
            suffix = "" if revision is None else f"@{revision}"
            raise StaleCommandError(f"Context revision is absent: {context_id}{suffix}")
        return deep_freeze(
            {
                "context_id": context_id,
                "revision": stored.reference.revision,
                "payload": stored.payload,
                "payload_digest": stored.payload_digest,
                "predecessor_revision": stored.predecessor_revision,
                "created_actor": stored.created_actor,
                "created_at": stored.created_at,
            }
        )

    def list_mission_context_heads(
        self,
        mission_id: str,
    ) -> tuple[Mapping[str, Any], ...]:
        """Enumerate current first-class Context heads belonging to one Mission."""

        mission_id = _require_text(mission_id, "mission_id")
        with self._connection(read_only=True) as connection:
            context_ids = tuple(
                str(row["object_id"])
                for row in connection.execute(
                    "SELECT object_id FROM context_head ORDER BY object_id"
                )
            )
        result: list[Mapping[str, Any]] = []
        for context_id in context_ids:
            item = self.read_context_revision(context_id)
            if item["payload"].get("mission_id") == mission_id:
                result.append(item)
        return tuple(result)

    def _commit_successor_direct_owner_revision(
        self,
        *,
        executive_epoch_id: str,
        kind: IdentityKind,
        mission_id: str,
        identity: str,
        payload: Mapping[str, Any],
        expected_head_revision: int | None,
        expected_head_payload_digest: str | None,
        dependency_heads: Mapping[str, tuple[int, str]] | None,
        lease: WriterLease,
        command_id: str,
        actor: str,
        expected_canonical_authority_digest: str,
        request_extension: Mapping[str, Any] | None = None,
        auxiliary_writes: Sequence[AuxiliaryWrite] = (),
        evidence_head_advances: Sequence[EvidenceHeadAdvance] = (),
    ) -> CommandOutcome:
        family, command_kind, identity_field = _SUCCESSOR_DIRECT_OWNER_SPECS[kind]
        mission_id = _require_text(mission_id, "mission_id")
        identity = _require_text(identity, identity_field)
        if not isinstance(payload, Mapping) or not payload:
            raise ValueError(
                f"{kind.value.title()} payload must be a non-empty semantic object"
            )
        semantic_payload = deep_thaw(payload)
        if semantic_payload.get("mission_id") != mission_id:
            raise ValueError(
                f"{kind.value.title()} payload mission_id differs from its Mission query"
            )
        if semantic_payload.get(identity_field) != identity:
            raise ValueError(
                f"{kind.value.title()} payload {identity_field} differs from its owner identity"
            )
        if (expected_head_revision is None) != (expected_head_payload_digest is None):
            raise ValueError(
                f"{kind.value.title()} target revision and digest must be supplied together"
            )
        write = RevisionWrite(
            object_id=TypedWorkspaceId(kind, identity),
            payload=semantic_payload,
            expected_revision=expected_head_revision,
        )
        request = {
            "mission_id": mission_id,
            identity_field: identity,
            "semantic_payload_digest": canonical_payload(semantic_payload).sha256,
        }
        if request_extension is not None:
            request.update(deep_thaw(request_extension))
        return self._apply_successor_storage_command(
            family=family,
            lease=lease,
            command_id=command_id,
            actor=actor,
            command_kind=command_kind,
            executive_epoch_id=executive_epoch_id,
            request=request,
            semantic_payload=semantic_payload,
            writes=(write,),
            auxiliary_writes=auxiliary_writes,
            evidence_head_advances=evidence_head_advances,
            target_head_key=write.object_id.key,
            expected_target_revision=expected_head_revision,
            expected_target_payload_digest=expected_head_payload_digest,
            dependency_heads=dependency_heads,
            expected_canonical_authority_digest=(expected_canonical_authority_digest),
        )

    def _prepare_successor_candidate_a1_projection(
        self,
        *,
        candidate_id: str,
        candidate_payload: Mapping[str, Any],
        candidate_digest: str,
        actor: str,
        expected_canonical_authority_digest: str,
    ) -> tuple[tuple[AuxiliaryWrite, ...], tuple[EvidenceHeadAdvance, ...]]:
        """Install bytes and prepare the exact preservation-first A1 projection."""

        from .evidence_store import (
            ClosureMember,
            ClosureReference,
            build_closure_manifest,
        )

        candidate_bytes = canonical_json_bytes(candidate_payload)
        if _digest(candidate_bytes) != candidate_digest:
            raise WorkspaceIntegrityError(
                "Candidate canonical bytes changed before atomic A1 preparation"
            )
        metadata = self.read_metadata()
        if not is_direct_mission_generation(
            int(metadata["schema_version"]),
            int(metadata["root_digest_version"]),
            str(metadata["operating_mode"]),
        ):
            raise WorkspaceIntegrityError(
                "atomic direct-owner Candidate A1 requires a supported direct Mission store"
            )
        if (
            str(metadata["canonical_authority_digest"])
            != expected_canonical_authority_digest
        ):
            raise StaleCommandError(
                "Candidate A1 canonical authority is stale before CAS installation"
            )

        claimed_scope = ("claim.rh.complete",)
        package_body = {
            "kind": "purported_complete_route_package",
            "project_id": self.project_id,
            "canonical_authority_digest": expected_canonical_authority_digest,
            "artifact_digest": candidate_digest,
            "artifact_byte_length": len(candidate_bytes),
            "media_type": "application/octet-stream",
            "claimed_scope": list(claimed_scope),
            "candidate_id": candidate_id,
            "uncertainty_code": "unverified_candidate",
            "security_classification": "sensitive",
            "packaging_validated": True,
            "truth_validated": False,
            "canonical_effect": "none",
        }
        package_digest = _digest(canonical_json_bytes(package_body))
        ids = _candidate_a1_route_ids(package_digest)
        evidence_subject = {
            "kind": "purported_complete_route",
            "package_digest": package_digest,
            "intake_id": ids.intake_id,
            "candidate_id": candidate_id,
            "claimed_scope": list(claimed_scope),
            "artifact_digest": candidate_digest,
            "expected_alert_id": ids.alert_id,
            "expected_hold_id": ids.hold_id,
            "expected_delivery_intent_id": ids.delivery_intent_id,
        }

        cas = EvidenceCAS(self.paths)
        installed = cas.ingest_bytes(
            candidate_bytes,
            original_name=f"{candidate_id}.json",
            media_type="application/octet-stream",
            encoding=None,
        )
        with self._connection(read_only=True) as connection:
            existing_blob = connection.execute(
                "SELECT first_verified_at, last_verified_at FROM blob WHERE sha256 = ?",
                (candidate_digest,),
            ).fetchone()
        first_verified_at = (
            str(existing_blob["first_verified_at"])
            if existing_blob is not None
            else installed.record.first_verified_at
        )
        last_verified_at = (
            str(existing_blob["last_verified_at"])
            if existing_blob is not None
            else installed.record.last_verified_at
        )
        blob = BlobRecord(
            sha256=installed.record.sha256,
            length=installed.record.length,
            media_type=installed.record.media_type,
            encoding=installed.record.encoding,
            logical_path=installed.record.logical_path,
            integrity_state="verified",
            availability_state="verified_available",
            quarantine_state="clear",
            first_verified_at=first_verified_at,
            last_verified_at=last_verified_at,
        )
        evidence = EvidenceItemRevision(
            evidence_id=ids.evidence_id,
            revision=1,
            subtype="purported_complete_route",
            subject=evidence_subject,
            exact_scope="unverified purported-complete Candidate preservation",
            rigor="unverified_claim",
            limitations=("not independently admitted",),
            non_inferences=("does not establish or canonically admit RH",),
            security_classification="sensitive",
            retention="retain",
            blob_roles=((_PURPORTED_COMPLETE_ARTIFACT_ROLE, blob.sha256),),
            availability_state="verified_available",
        )
        evidence_digest = _digest(canonical_json_bytes(evidence.to_payload()))
        provenance_id = f"provenance:purported-complete:{package_digest}"
        provenance = {
            "provenance_id": provenance_id,
            "evidence_id": evidence.evidence_id,
            "evidence_revision": 1,
            "origin": {
                "source": (
                    f"issued_candidate_revision_v{candidate_payload['schema_version']}"
                )
            },
            "activity": {"kind": "preserve_before_atomic_a1"},
            "agent": {"id": actor},
            "tool": {"id": "workspace-store"},
            "input": {"digest": candidate_digest},
            "transformation": {"kind": "canonical_json_bytes"},
            "custody": {"state": "sealed"},
        }
        disclosure_id = f"independence:purported-complete:{package_digest}"
        disclosure = {
            "disclosure_id": disclosure_id,
            "evidence_id": evidence.evidence_id,
            "evidence_revision": 1,
            "model": {"model": "candidate-author"},
            "exposure": {"context": "producing-executive-epoch"},
            "method": {"method": "exact-candidate-preservation"},
            "sources": [],
            "implementation": {"shared": True},
            "environment": {"kind": "mission-workspace"},
            "correlation": {"known": ["candidate-author"]},
        }
        dependency_id = f"dependency:purported-complete:{package_digest}"
        members = (
            ClosureMember(
                "evidence",
                evidence.evidence_id,
                1,
                evidence_digest,
                references=(
                    ClosureReference("blob", "blob", blob.sha256),
                    ClosureReference("provenance", "provenance", provenance_id, 1),
                    ClosureReference(
                        "independence_disclosure",
                        "independence_disclosure",
                        disclosure_id,
                        1,
                    ),
                    ClosureReference("dependency", "dependency", dependency_id, 1),
                ),
            ),
            ClosureMember("blob", blob.sha256, None, blob.sha256),
            ClosureMember(
                "provenance",
                provenance_id,
                1,
                _digest(canonical_json_bytes(provenance)),
            ),
            ClosureMember(
                "independence_disclosure",
                disclosure_id,
                1,
                _digest(canonical_json_bytes(disclosure)),
            ),
            ClosureMember(
                "dependency",
                dependency_id,
                1,
                _digest(dependency_id.encode("utf-8")),
            ),
        )
        closure = build_closure_manifest(
            closure_id=ids.closure_id,
            root=ClosureReference("evidence", "evidence", evidence.evidence_id, 1),
            members=members,
            blobs={blob.sha256: blob},
            cas=cas,
            canonical_pre_state=loads_strict_json_object(
                str(metadata["canonical_authority_json"])
            ),
        )

        scope = tuple(
            sorted(
                {
                    ids.intake_id,
                    ids.evidence_id,
                    *claimed_scope,
                    candidate_id,
                }
            )
        )

        auxiliary_writes = (
            AuxiliaryWrite(
                AuxiliaryTable.BLOB,
                {
                    "sha256": blob.sha256,
                    "byte_length": blob.length,
                    "media_type": blob.media_type,
                    "encoding": blob.encoding,
                    "integrity_state": "verified",
                    "availability_state": "verified_available",
                    "logical_cas_path": blob.logical_path,
                    "first_verified_at": blob.first_verified_at,
                    "last_verified_at": blob.last_verified_at,
                    "quarantine_state": "clear",
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                {
                    "evidence_id": evidence.evidence_id,
                    "revision": 1,
                    "subtype": evidence.subtype,
                    "subject_json": dict(evidence.subject),
                    "exact_scope_json": {"scope": evidence.exact_scope},
                    "rigor": evidence.rigor,
                    "limitations_json": list(evidence.limitations),
                    "non_inferences_json": list(evidence.non_inferences),
                    "security_json": {
                        "classification": evidence.security_classification
                    },
                    "retention_json": {"policy": evidence.retention},
                    "availability_state": "verified_available",
                    "payload_digest": evidence_digest,
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.EVIDENCE_BLOB,
                {
                    "evidence_id": evidence.evidence_id,
                    "evidence_revision": 1,
                    "ordinal": 0,
                    "role": _PURPORTED_COMPLETE_ARTIFACT_ROLE,
                    "blob_sha256": blob.sha256,
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.PROVENANCE_EVENT,
                {
                    "provenance_id": provenance_id,
                    "evidence_id": evidence.evidence_id,
                    "evidence_revision": 1,
                    **{
                        f"{key}_json": value
                        for key, value in provenance.items()
                        if key
                        not in {
                            "provenance_id",
                            "evidence_id",
                            "evidence_revision",
                        }
                    },
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.INDEPENDENCE_DISCLOSURE,
                {
                    "disclosure_id": disclosure_id,
                    "evidence_id": evidence.evidence_id,
                    "evidence_revision": 1,
                    **{
                        f"{key}_json": value
                        for key, value in disclosure.items()
                        if key
                        not in {
                            "disclosure_id",
                            "evidence_id",
                            "evidence_revision",
                        }
                    },
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.CLOSURE_MANIFEST,
                {
                    "closure_id": closure.closure_id,
                    "root_kind": closure.root.target_kind,
                    "root_digest": closure.manifest_sha256,
                    "members_json": [member.to_payload() for member in closure.members],
                    "contract_json": closure.to_payload(),
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.ALERT_EVENT,
                {
                    "alert_id": ids.alert_id,
                    "severity": "A1",
                    "summary_json": {
                        "summary_code": "candidate_review_required",
                        "trigger_digest": package_digest,
                        "closure_digest": closure.manifest_sha256,
                    },
                },
            ),
            *(
                AuxiliaryWrite(
                    AuxiliaryTable.ALERT_SCOPE,
                    {
                        "alert_id": ids.alert_id,
                        "ordinal": ordinal,
                        "scope_kind": "typed_reference",
                        "scope_id": scope_id,
                    },
                )
                for ordinal, scope_id in enumerate(scope)
            ),
            AuxiliaryWrite(
                AuxiliaryTable.ALERT_DELIVERY_INTENT,
                {
                    "delivery_intent_id": ids.delivery_intent_id,
                    "alert_id": ids.alert_id,
                    "transport_kind": "task_only",
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.HOLD,
                {
                    "hold_id": ids.hold_id,
                    "alert_id": ids.alert_id,
                    "exact_scope_json": list(scope),
                    "lifecycle": "open",
                },
            ),
        )
        return (
            auxiliary_writes,
            (
                EvidenceHeadAdvance(
                    evidence.evidence_id,
                    1,
                    evidence_digest,
                ),
            ),
        )

    def migrate_mission_model_policy(
        self,
        *,
        mission_id: str,
        expected_head_revision: int,
        expected_head_payload_digest: str,
        lease: WriterLease,
        command_id: str,
        actor: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        """Append the sole stopped-owner Sol/ultra to Astra/ultra revision.

        Read the supplied immutable predecessor, not the current head, so an
        exact command replay reconstructs its original envelope even after
        later owner or Epoch work. Currentness and absence of an active Epoch
        are checked atomically by the existing writer transaction.
        """

        mission_id = _require_text(mission_id, "mission_id")
        if (
            isinstance(expected_head_revision, bool)
            or not isinstance(expected_head_revision, int)
            or expected_head_revision < 1
        ):
            raise ValueError("model migration requires one positive predecessor revision")
        object_id = TypedWorkspaceId(IdentityKind.MISSION, mission_id)
        before = self.get_revision(RevisionRef(object_id, expected_head_revision))
        if (
            before is None
            or before.payload_digest != expected_head_payload_digest
            or before.payload.get("mission_id") != mission_id
        ):
            raise StaleCommandError("model migration predecessor is absent or changed")
        payload = direct_mission_astra_successor(before.payload)
        return self._apply_successor_storage_command(
            family=RevisionCommandFamily.MISSION,
            lease=lease,
            command_id=command_id,
            actor=actor,
            command_kind="migrate_mission_model_policy",
            executive_epoch_id=None,
            request={
                "mission_id": mission_id,
                "semantic_payload_digest": canonical_payload(payload).sha256,
            },
            semantic_payload=payload,
            writes=(
                RevisionWrite(
                    object_id=object_id,
                    payload=payload,
                    expected_revision=expected_head_revision,
                ),
            ),
            target_head_key=object_id.key,
            expected_target_revision=expected_head_revision,
            expected_target_payload_digest=expected_head_payload_digest,
            expected_canonical_authority_digest=expected_canonical_authority_digest,
        )

    def reauthorize_mission(
        self,
        *,
        mission_id: str,
        expected_head_revision: int,
        expected_head_payload_digest: str,
        executive_epoch_id: str,
        root_thread_id: str,
        expected_terminal_event_sha256: str,
        lease: WriterLease,
        command_id: str,
        actor: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        """Append one explicit new grant after the exact incident fence and terminal.

        Reconstruct from immutable inputs so an exact replay returns its original
        result even after later migration, Epoch work, or another revocation.
        Eligibility and current writer authority are checked by the transaction.
        """
        mission_id = _require_text(mission_id, "mission_id")
        executive_epoch_id = _require_text(executive_epoch_id, "executive_epoch_id")
        root_thread_id = _require_text(root_thread_id, "root_thread_id")
        if (
            isinstance(expected_head_revision, bool)
            or not isinstance(expected_head_revision, int)
            or expected_head_revision < 1
        ):
            raise ValueError(
                "Mission reauthorization requires a positive predecessor revision"
            )
        if (
            not isinstance(expected_terminal_event_sha256, str)
            or re.fullmatch(r"[0-9a-f]{64}", expected_terminal_event_sha256) is None
        ):
            raise ValueError(
                "Mission reauthorization terminal digest must be lowercase SHA-256"
            )
        object_id = TypedWorkspaceId(IdentityKind.MISSION, mission_id)
        before = self.get_revision(RevisionRef(object_id, expected_head_revision))
        if (
            before is None
            or before.payload_digest != expected_head_payload_digest
            or before.payload.get("mission_id") != mission_id
        ):
            raise StaleCommandError(
                "Mission reauthorization predecessor is absent or changed"
            )
        payload = direct_mission_reauthorization_successor(before.payload)
        semantic = {
            "mission": payload,
            "executive_epoch_id": executive_epoch_id,
            "root_thread_id": root_thread_id,
            "terminal_event_sha256": expected_terminal_event_sha256,
        }
        return self._apply_successor_storage_command(
            family=RevisionCommandFamily.MISSION,
            lease=lease,
            command_id=command_id,
            actor=actor,
            command_kind="reauthorize_mission_revision",
            executive_epoch_id=None,
            request={
                "mission_id": mission_id,
                "semantic_payload_digest": canonical_payload(semantic).sha256,
            },
            semantic_payload=semantic,
            writes=(
                RevisionWrite(
                    object_id=object_id,
                    payload=payload,
                    expected_revision=expected_head_revision,
                ),
            ),
            target_head_key=object_id.key,
            expected_target_revision=expected_head_revision,
            expected_target_payload_digest=expected_head_payload_digest,
            expected_canonical_authority_digest=expected_canonical_authority_digest,
        )

    def fence_mission_revision(
        self,
        *,
        executive_epoch_id: str,
        mission_id: str,
        payload: Mapping[str, Any],
        expected_head_revision: int,
        expected_head_payload_digest: str,
        lease: WriterLease,
        command_id: str,
        actor: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        """Commit the exact direct Mission fence successor for one Epoch."""

        return self._commit_successor_direct_owner_revision(
            executive_epoch_id=executive_epoch_id,
            kind=IdentityKind.MISSION,
            mission_id=mission_id,
            identity=mission_id,
            payload=payload,
            expected_head_revision=expected_head_revision,
            expected_head_payload_digest=expected_head_payload_digest,
            dependency_heads={},
            lease=lease,
            command_id=command_id,
            actor=actor,
            expected_canonical_authority_digest=(expected_canonical_authority_digest),
        )

    def commit_formal_session_revision(
        self,
        *,
        executive_epoch_id: str,
        mission_id: str,
        session_id: str,
        payload: Mapping[str, Any],
        expected_head_revision: int | None,
        expected_head_payload_digest: str | None,
        dependency_heads: Mapping[str, tuple[int, str]] | None = None,
        lease: WriterLease,
        command_id: str,
        actor: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        """Commit one conditional formal Session without taking Attempt ownership."""

        from .formal_session import _validate_formal_session_store_payload

        try:
            validated_payload = _validate_formal_session_store_payload(
                payload,
                project_id=self.project_id,
                mission_id=mission_id,
                session_id=session_id,
            )
        except (TypeError, ValueError) as exc:
            raise WorkspaceIntegrityError(
                "formal Session payload is invalid at the Store boundary"
            ) from exc
        if expected_head_revision is None and validated_payload["lifecycle"] != "open":
            raise WorkspaceIntegrityError(
                "a new formal Session Store owner must begin open"
            )
        payload_digest = canonical_payload(validated_payload).sha256
        if expected_head_revision is not None:
            if expected_head_revision == 1:
                if (
                    validated_payload["lifecycle"] == "open"
                    and expected_head_payload_digest != payload_digest
                ):
                    raise WorkspaceIntegrityError(
                        "an open formal Session revision may only replay exact bytes"
                    )
            elif expected_head_revision == 2:
                if (
                    validated_payload["lifecycle"] != "terminal"
                    or expected_head_payload_digest != payload_digest
                ):
                    raise WorkspaceIntegrityError(
                        "a terminal formal Session revision may only replay exact bytes"
                    )
            else:
                raise WorkspaceIntegrityError(
                    "formal Session Store history is limited to open then terminal"
                )
        return self._commit_successor_direct_owner_revision(
            executive_epoch_id=executive_epoch_id,
            kind=IdentityKind.SESSION,
            mission_id=mission_id,
            identity=session_id,
            payload=validated_payload,
            expected_head_revision=expected_head_revision,
            expected_head_payload_digest=expected_head_payload_digest,
            dependency_heads=dependency_heads,
            lease=lease,
            command_id=command_id,
            actor=actor,
            expected_canonical_authority_digest=(expected_canonical_authority_digest),
        )

    def commit_candidate_revision(
        self,
        *,
        executive_epoch_id: str,
        mission_id: str,
        candidate_id: str,
        payload: Mapping[str, Any],
        expected_head_revision: int | None,
        expected_head_payload_digest: str | None,
        dependency_heads: Mapping[str, tuple[int, str]] | None = None,
        a1_requirement: Mapping[str, Any] | None = None,
        lease: WriterLease,
        command_id: str,
        actor: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        """Commit one Candidate revision without a Mission aggregate transition."""

        from .candidate_revision import (
            candidate_a1_requirement as required_candidate_a1,
            validate_candidate_revision,
        )

        material = deep_thaw(payload)
        if material.get("schema_version") != 3:
            raise WorkspaceIntegrityError(
                "current Candidate writes require Candidate-v3; Candidate-v2 is "
                "historical read/recovery material only"
            )
        required_a1: Mapping[str, Any] | None = None
        validation = validate_candidate_revision(material)
        if not validation.ok:
            assert validation.failure is not None
            raise WorkspaceIntegrityError(
                "Candidate payload is invalid at the Store boundary: "
                f"{validation.failure.location}: {validation.failure.message}"
            )
        required_a1 = required_candidate_a1(material)
        if a1_requirement is not None:
            if (
                required_a1 is None
                or deep_thaw(a1_requirement)
                != dict(_SUCCESSOR_CANDIDATE_A1_REQUIREMENT)
                or deep_thaw(a1_requirement) != deep_thaw(required_a1)
            ):
                raise WorkspaceIntegrityError(
                    "Candidate A1 requirement is not the exact closed successor contract"
                )
        elif required_a1 is not None:
            raise WorkspaceIntegrityError(
                "purported-complete Candidate requires atomic preservation and OPEN A1"
            )

        auxiliary_writes: tuple[AuxiliaryWrite, ...] = ()
        evidence_head_advances: tuple[EvidenceHeadAdvance, ...] = ()
        if required_a1 is not None:
            candidate_digest = canonical_payload(material).sha256
            (
                auxiliary_writes,
                evidence_head_advances,
            ) = self._prepare_successor_candidate_a1_projection(
                candidate_id=candidate_id,
                candidate_payload=material,
                candidate_digest=candidate_digest,
                actor=actor,
                expected_canonical_authority_digest=(
                    expected_canonical_authority_digest
                ),
            )
        return self._commit_successor_direct_owner_revision(
            executive_epoch_id=executive_epoch_id,
            kind=IdentityKind.CANDIDATE,
            mission_id=mission_id,
            identity=candidate_id,
            payload=payload,
            expected_head_revision=expected_head_revision,
            expected_head_payload_digest=expected_head_payload_digest,
            dependency_heads=dependency_heads,
            lease=lease,
            command_id=command_id,
            actor=actor,
            expected_canonical_authority_digest=(expected_canonical_authority_digest),
            request_extension={
                "a1_requirement": (
                    None if required_a1 is None else deep_thaw(required_a1)
                )
            },
            auxiliary_writes=auxiliary_writes,
            evidence_head_advances=evidence_head_advances,
        )

    def commit_branch_revision(
        self,
        *,
        executive_epoch_id: str,
        mission_id: str,
        branch_id: str,
        payload: Mapping[str, Any],
        expected_head_revision: int | None,
        expected_head_payload_digest: str | None,
        dependency_heads: Mapping[str, tuple[int, str]] | None = None,
        lease: WriterLease,
        command_id: str,
        actor: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        """Commit one Branch revision without changing Candidate or Strategy."""

        return self._commit_successor_direct_owner_revision(
            executive_epoch_id=executive_epoch_id,
            kind=IdentityKind.BRANCH,
            mission_id=mission_id,
            identity=branch_id,
            payload=payload,
            expected_head_revision=expected_head_revision,
            expected_head_payload_digest=expected_head_payload_digest,
            dependency_heads=dependency_heads,
            lease=lease,
            command_id=command_id,
            actor=actor,
            expected_canonical_authority_digest=(expected_canonical_authority_digest),
        )

    def commit_strategy_revision(
        self,
        *,
        executive_epoch_id: str,
        mission_id: str,
        strategy_id: str,
        payload: Mapping[str, Any],
        expected_head_revision: int | None,
        expected_head_payload_digest: str | None,
        dependency_heads: Mapping[str, tuple[int, str]] | None = None,
        lease: WriterLease,
        command_id: str,
        actor: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        """Commit the Mission-wide Strategy owner without changing any Branch."""

        return self._commit_successor_direct_owner_revision(
            executive_epoch_id=executive_epoch_id,
            kind=IdentityKind.STRATEGY,
            mission_id=mission_id,
            identity=strategy_id,
            payload=payload,
            expected_head_revision=expected_head_revision,
            expected_head_payload_digest=expected_head_payload_digest,
            dependency_heads=dependency_heads,
            lease=lease,
            command_id=command_id,
            actor=actor,
            expected_canonical_authority_digest=(expected_canonical_authority_digest),
        )

    def _successor_direct_owner_mapping(
        self,
        *,
        kind: IdentityKind,
        mission_id: str,
        identity: str,
        stored: StoredRevision,
    ) -> Mapping[str, Any]:
        _family, _command_kind, identity_field = _SUCCESSOR_DIRECT_OWNER_SPECS[kind]
        if canonical_payload(stored.payload).sha256 != stored.payload_digest:
            raise WorkspaceIntegrityError(
                f"{kind.value.title()} revision payload digest is corrupt"
            )
        if kind is IdentityKind.SESSION:
            if stored.payload.get("kind") != "formal_session":
                raise StaleCommandError(
                    f"Session {identity} is a legacy MissionBundle owner, not a formal Session"
                )
            from .formal_session import _validate_formal_session_store_payload

            try:
                _validate_formal_session_store_payload(
                    stored.payload,
                    project_id=self.project_id,
                    mission_id=mission_id,
                    session_id=identity,
                )
            except (TypeError, ValueError) as exc:
                raise WorkspaceIntegrityError(
                    "stored formal Session is invalid at the Store boundary"
                ) from exc
        if stored.payload.get(identity_field) != identity:
            raise WorkspaceIntegrityError(
                f"{kind.value.title()} revision payload has another owner identity"
            )
        if stored.payload.get("mission_id") != mission_id:
            raise StaleCommandError(
                f"{kind.value.title()} {identity} is absent from Mission {mission_id}"
            )
        return deep_freeze(
            {
                identity_field: identity,
                "mission_id": mission_id,
                "revision": stored.reference.revision,
                "payload": stored.payload,
                "payload_digest": stored.payload_digest,
                "predecessor_revision": stored.predecessor_revision,
                "created_actor": stored.created_actor,
                "created_at": stored.created_at,
            }
        )

    def _read_successor_direct_owner_revision(
        self,
        *,
        kind: IdentityKind,
        mission_id: str,
        identity: str,
        revision: int | None,
    ) -> Mapping[str, Any]:
        _family, _command_kind, identity_field = _SUCCESSOR_DIRECT_OWNER_SPECS[kind]
        mission_id = _require_text(mission_id, "mission_id")
        identity = _require_text(identity, identity_field)
        object_id = TypedWorkspaceId(kind, identity)
        stored = (
            self.get_head(object_id)
            if revision is None
            else self.get_revision(RevisionRef(object_id, revision))
        )
        if stored is None:
            suffix = "" if revision is None else f"@{revision}"
            raise StaleCommandError(
                f"{kind.value.title()} revision is absent: {identity}{suffix}"
            )
        return self._successor_direct_owner_mapping(
            kind=kind,
            mission_id=mission_id,
            identity=identity,
            stored=stored,
        )

    def read_branch_revision(
        self,
        *,
        mission_id: str,
        branch_id: str,
        revision: int | None = None,
    ) -> Mapping[str, Any]:
        """Read one exact current or historical Branch revision."""

        return self._read_successor_direct_owner_revision(
            kind=IdentityKind.BRANCH,
            mission_id=mission_id,
            identity=branch_id,
            revision=revision,
        )

    def read_formal_session_revision(
        self,
        *,
        mission_id: str,
        session_id: str,
        revision: int | None = None,
    ) -> Mapping[str, Any]:
        """Read one exact current or historical formal Session revision."""

        return self._read_successor_direct_owner_revision(
            kind=IdentityKind.SESSION,
            mission_id=mission_id,
            identity=session_id,
            revision=revision,
        )

    def read_strategy_revision(
        self,
        *,
        mission_id: str,
        strategy_id: str,
        revision: int | None = None,
    ) -> Mapping[str, Any]:
        """Read one exact current or historical Mission-wide Strategy revision."""

        return self._read_successor_direct_owner_revision(
            kind=IdentityKind.STRATEGY,
            mission_id=mission_id,
            identity=strategy_id,
            revision=revision,
        )

    def _list_mission_direct_owner_heads(
        self,
        *,
        kind: IdentityKind,
        mission_id: str,
    ) -> tuple[Mapping[str, Any], ...]:
        mission_id = _require_text(mission_id, "mission_id")
        revision_table, head_table = _REVISION_TABLES[kind]
        with self._connection(read_only=True) as connection:
            self._reject_retired_observer_workspace(
                connection,
                operation=f"Mission-scoped {kind.value} reads",
            )
            rows = tuple(
                connection.execute(
                    f"SELECT r.* FROM {head_table} h JOIN {revision_table} r "
                    "ON r.object_id = h.object_id AND r.revision = h.revision "
                    "ORDER BY r.object_id"
                )
            )
        matched: list[Mapping[str, Any]] = []
        for row in rows:
            identity = str(row["object_id"])
            stored = self._stored_revision(TypedWorkspaceId(kind, identity), row)
            if stored.payload.get("mission_id") != mission_id:
                continue
            try:
                matched.append(
                    self._successor_direct_owner_mapping(
                        kind=kind,
                        mission_id=mission_id,
                        identity=identity,
                        stored=stored,
                    )
                )
            except StaleCommandError:
                if kind is not IdentityKind.SESSION:
                    raise
        return tuple(matched)

    def list_mission_candidate_heads(
        self,
        mission_id: str,
    ) -> tuple[Mapping[str, Any], ...]:
        """Enumerate current Candidate heads belonging to one Mission."""

        return self._list_mission_direct_owner_heads(
            kind=IdentityKind.CANDIDATE,
            mission_id=mission_id,
        )

    def list_mission_formal_session_heads(
        self,
        mission_id: str,
    ) -> tuple[Mapping[str, Any], ...]:
        """Enumerate conditional formal Session heads for one Mission."""

        return self._list_mission_direct_owner_heads(
            kind=IdentityKind.SESSION,
            mission_id=mission_id,
        )

    def list_mission_branch_heads(
        self,
        mission_id: str,
    ) -> tuple[Mapping[str, Any], ...]:
        """Enumerate current Branch heads belonging to one Mission."""

        return self._list_mission_direct_owner_heads(
            kind=IdentityKind.BRANCH,
            mission_id=mission_id,
        )

    def read_mission_strategy_head(self, mission_id: str) -> Mapping[str, Any]:
        """Read the exactly one current Mission-wide Strategy head."""

        heads = self._list_mission_direct_owner_heads(
            kind=IdentityKind.STRATEGY,
            mission_id=mission_id,
        )
        if not heads:
            raise StaleCommandError(
                f"Mission-wide Strategy head is absent for Mission {mission_id}"
            )
        if len(heads) != 1:
            raise WorkspaceIntegrityError(
                f"Mission {mission_id} has ambiguous current Strategy heads"
            )
        return heads[0]






    def _apply_successor_storage_transaction(
        self,
        *,
        lease: WriterLease,
        command_authority: RevisionCommandAuthority,
        command_id: str,
        actor: str,
        command_kind: str,
        request: Mapping[str, Any],
        writes: Sequence[RevisionWrite],
        result: Mapping[str, Any],
        auxiliary_writes: Sequence[AuxiliaryWrite] = (),
        evidence_head_advances: Sequence[EvidenceHeadAdvance] = (),
        expected_project_commit: int,
        expected_root_digest: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        """Apply one command while keeping observation downstream of authority."""

        try:
            return self._apply_successor_storage_transaction_authoritative(
                lease=lease,
                command_authority=command_authority,
                command_id=command_id,
                actor=actor,
                command_kind=command_kind,
                request=request,
                writes=writes,
                result=result,
                auxiliary_writes=auxiliary_writes,
                evidence_head_advances=evidence_head_advances,
                expected_project_commit=expected_project_commit,
                expected_root_digest=expected_root_digest,
                expected_canonical_authority_digest=expected_canonical_authority_digest,
            )
        except Exception as exc:
            commit_disposition: bool | None = None
            if isinstance(exc, (StaleCommandError, CommandConflictError)):
                # These are definitive rejections of the attempted envelope,
                # even if another envelope already owns the same command ID.
                commit_disposition = False
            else:
                try:
                    with self._connection(read_only=True) as connection:
                        commit_disposition = (
                            connection.execute(
                                "SELECT 1 FROM command_result WHERE command_id = ?",
                                (command_id,),
                            ).fetchone()
                            is not None
                        )
                except Exception:
                    # Failure to read the durable result makes the outcome
                    # ambiguous.  An ambiguous command must never be called
                    # rejected because the commit may already be durable.
                    commit_disposition = None
            if isinstance(exc, (StaleCommandError, CommandConflictError)):
                self._observe_metric(
                    MetricKind.TRANSACTION_CONFLICT_TOTAL,
                    1,
                    {"project_id": self.project_id, "command_id": command_id},
                )
            if isinstance(exc, sqlite3.OperationalError) and any(
                marker in str(exc).casefold() for marker in ("busy", "locked")
            ):
                self._observe_event(
                    EventKind.SQLITE_BUSY,
                    {
                        "project_id": self.project_id,
                        "command_id": command_id,
                        "status": "busy",
                        "reason_code": "sqlite_busy",
                    },
                    level=ObservationLevel.WARN,
                )
                self._observe_metric(
                    MetricKind.TRANSACTION_BUSY_TOTAL,
                    1,
                    {"project_id": self.project_id, "command_id": command_id},
                )
            if commit_disposition is False:
                self._observe_event(
                    EventKind.COMMAND_REJECTED,
                    {
                        "project_id": self.project_id,
                        "command_id": command_id,
                        "status": "rejected",
                        "reason_code": "command_rejected",
                    },
                    level=ObservationLevel.WARN,
                )
            raise

    def _apply_successor_storage_transaction_authoritative(
        self,
        *,
        lease: WriterLease,
        command_authority: RevisionCommandAuthority,
        command_id: str,
        actor: str,
        command_kind: str,
        request: Mapping[str, Any],
        writes: Sequence[RevisionWrite],
        result: Mapping[str, Any],
        auxiliary_writes: Sequence[AuxiliaryWrite] = (),
        evidence_head_advances: Sequence[EvidenceHeadAdvance] = (),
        expected_project_commit: int,
        expected_root_digest: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        """Atomically append immutable revisions, heads, journal, and replay result."""

        command_id = _require_text(command_id, "command_id")
        actor = _require_text(actor, "actor")
        command_kind = _require_text(command_kind, "command_kind")
        canonical_effect = "none"
        observation_started = perf_counter()
        if type(command_authority) is not RevisionCommandAuthority:
            raise WorkspaceIntegrityError(
                "revision command requires an exact module-issued authority"
            )
        command_authority.verify_issued()
        successor_source = command_authority.source
        if type(successor_source) is not _SuccessorStorageCommandSource:
            raise WorkspaceIntegrityError(
                "current storage transaction lacks exact successor authority"
            )
        if command_authority.bound_root_identity != self.paths.root_identity:
            raise WorkspaceIntegrityError(
                "revision command authority belongs to another physical workspace root"
            )
        if not writes and not auxiliary_writes and not evidence_head_advances:
            raise ValueError(
                "a workspace command must contain a revision or auxiliary write"
            )
        if len({write.object_id.key for write in writes}) != len(writes):
            raise ValueError("one command cannot write the same identity twice")
        if len({advance.evidence_id for advance in evidence_head_advances}) != len(
            evidence_head_advances
        ):
            raise ValueError("one command cannot advance the same Evidence head twice")
        _validate_family_scope(
            family=command_authority.family,
            source_kind=command_authority.source_kind,
            command_kind=command_kind,
            writes=writes,
            auxiliary_writes=auxiliary_writes,
            evidence_head_advances=evidence_head_advances,
        )
        actual_envelope_digest = _revision_command_envelope_digest(
            project_id=self.project_id,
            root_identity=self.paths.root_identity,
            command_id=command_id,
            actor=actor,
            command_kind=command_kind,
            request=request,
            writes=writes,
            result=result,
            auxiliary_writes=auxiliary_writes,
            evidence_head_advances=evidence_head_advances,
            authorization=None,
            expected_project_commit=expected_project_commit,
            expected_root_digest=expected_root_digest,
            expected_canonical_authority_digest=expected_canonical_authority_digest,
        )
        if actual_envelope_digest != command_authority.envelope_digest:
            raise WorkspaceIntegrityError(
                "revision command envelope does not match its issued authority"
            )

        prepared = [
            (
                write,
                canonical_payload(write.payload),
                canonical_payload(write.authorization),
                canonical_payload(write.terminal_history),
            )
            for write in writes
        ]
        frozen_auxiliary = tuple(
            AuxiliaryWrite(
                write.table,
                _object_from_json(canonical_payload(write.values).text),
            )
            for write in auxiliary_writes
        )
        frozen_result = _object_from_json(canonical_payload(result).text)
        authorization_payload = canonical_payload({})
        bound_request = _successor_bound_request_payload(
            project_id=self.project_id,
            root_identity=self.paths.root_identity,
            command_id=command_id,
            command_kind=command_kind,
            actor=actor,
            request=request,
            prepared=prepared,
            frozen_auxiliary=frozen_auxiliary,
            evidence_head_advances=evidence_head_advances,
            frozen_result=frozen_result,
            command_authority=command_authority,
            expected_project_commit=expected_project_commit,
            expected_root_digest=expected_root_digest,
            expected_canonical_authority_digest=expected_canonical_authority_digest,
            canonical_effect=canonical_effect,
        )
        now = self._clock()

        with self._connection() as connection:
            self.paths.revalidate_physical(require_root=True, require_database=True)
            if not connection.in_transaction:
                connection.execute("BEGIN IMMEDIATE")
            elif self._checkpoint_write_connection.get() is not connection:
                raise WorkspaceIntegrityError(
                    "revision command encountered an unowned open transaction"
                )
            cache_scope = _ACTIVE_COMMIT_ENVELOPE_CACHE.get()
            cache_token = None
            if cache_scope is None or cache_scope[0] is not connection:
                cache_token = _ACTIVE_COMMIT_ENVELOPE_CACHE.set((connection, {}))
            try:
                replay = self._replay_if_present(
                    connection,
                    command_id=command_id,
                    actor=actor,
                    request_digest=bound_request.sha256,
                )
                if replay is not None:
                    connection.execute("ROLLBACK")
                    self._observe_event(
                        EventKind.COMMAND_REPLAYED,
                        {
                            "project_id": self.project_id,
                            "command_id": command_id,
                            "writer_epoch": replay.writer_epoch,
                            "project_commit": replay.project_commit,
                            "status": "replayed",
                        },
                    )
                    self._observe_metric(
                        MetricKind.TRANSACTION_LATENCY_SECONDS,
                        perf_counter() - observation_started,
                        {
                            "project_id": self.project_id,
                            "command_id": command_id,
                        },
                    )
                    return replay

                self._assert_writer(connection, lease)
                metadata = self._metadata(connection)
                operating_mode = str(metadata["operating_mode"])
                if operating_mode == "pre_cutover_observer":
                    raise WorkspaceIntegrityError(
                        "retired pre_cutover_observer workspaces are history-only"
                    )
                if not is_direct_mission_generation(
                    int(metadata["schema_version"]),
                    int(metadata["root_digest_version"]),
                    operating_mode,
                ):
                    raise WorkspaceIntegrityError(
                        "successor storage commands require a supported direct Mission store"
                    )
                raw_capture_authority = (
                    successor_source.command_kind == "commit_raw_capture"
                    and expected_canonical_authority_digest
                    == _RAW_CAPTURE_CANONICAL_AUTHORITY_SENTINEL
                )
                if not raw_capture_authority and (
                    str(metadata["canonical_authority_digest"])
                    != expected_canonical_authority_digest
                ):
                    raise StaleCommandError(
                        "successor storage command canonical authority is stale"
                    )
                for (
                    dependency_key,
                    dependency_revision,
                    dependency_digest,
                ) in successor_source.dependency_heads:
                    actual_dependency = _successor_head_from_connection(
                        connection,
                        dependency_key,
                    )
                    if actual_dependency != (
                        dependency_revision,
                        dependency_digest,
                    ):
                        raise StaleCommandError(
                            f"successor dependency head is stale: {dependency_key}"
                        )
                _validate_interpreted_evidence_inputs(
                    connection,
                    successor_source,
                )
                _validate_candidate_a1_triage_inputs(
                    self,
                    connection,
                    successor_source,
                    frozen_auxiliary,
                )
                _validate_complete_claim_admission_inputs(
                    self,
                    connection,
                    successor_source,
                    frozen_auxiliary,
                )
                current_commit = int(metadata["current_project_commit"])
                successor_semantic_noop = False
                planned: list[tuple[RevisionWrite, Any, Any, Any, int, int | None]] = []
                for write, payload, auth_payload, terminal_payload in prepared:
                    head = _typed_head_from_connection(connection, write.object_id)
                    actual_revision = (
                        int(head["revision"]) if head is not None else None
                    )
                    actual_payload_digest = (
                        str(head["payload_digest"]) if head is not None else None
                    )
                    if successor_source.command_kind in {
                        "commit_context_revision",
                        "commit_formal_session_revision",
                        "fence_mission_revision",
                        "migrate_mission_model_policy",
                        "reauthorize_mission_revision",
                        "commit_candidate_revision",
                        "commit_branch_revision",
                        "commit_strategy_revision",
                    }:
                        if successor_source.target_head_key != write.object_id.key:
                            raise WorkspaceIntegrityError(
                                "successor direct-owner target differs from its write identity"
                            )
                        if actual_payload_digest == payload.sha256:
                            successor_semantic_noop = True
                            continue
                        if (
                            actual_revision,
                            actual_payload_digest,
                        ) != (
                            successor_source.expected_target_revision,
                            successor_source.expected_target_payload_digest,
                        ):
                            raise StaleCommandError(
                                f"{write.object_id.key} target head is stale"
                            )
                    elif actual_revision != write.expected_revision:
                        raise StaleCommandError(
                            f"{write.object_id.key} expected head {write.expected_revision}, "
                            f"current is {actual_revision}"
                        )
                    revision = 1 if actual_revision is None else actual_revision + 1
                    planned.append(
                        (
                            write,
                            payload,
                            auth_payload,
                            terminal_payload,
                            revision,
                            actual_revision,
                        )
                    )
                commit_no = current_commit + 1
                prepared_auxiliary = tuple(
                    _prepare_auxiliary_write(
                        write,
                        paths=self.paths,
                        created_at=now,
                        project_commit_no=commit_no,
                    )
                    for write in frozen_auxiliary
                )
                (
                    prepared_auxiliary,
                    auxiliary_semantic_noop,
                ) = _resolve_successor_auxiliary_semantics(
                    connection,
                    prepared_auxiliary,
                    source=successor_source,
                )
                _validate_successor_epoch_transaction(
                    connection,
                    source=successor_source,
                    prepared_auxiliary=prepared_auxiliary,
                    commit_no=commit_no,
                    root_identity=self.paths.root_identity,
                )
                successor_semantic_noop = (
                    successor_semantic_noop or auxiliary_semantic_noop
                )
                if successor_semantic_noop:
                    self._validate_current_successor_candidate_a1(
                        connection,
                        source=successor_source,
                        projection_required=False,
                        auxiliary_writes=(),
                        evidence_head_advances=(),
                    )
                    transition_digest = metadata["transition_head_digest"]
                    if transition_digest is None:
                        transition_digest = _SUCCESSOR_LOCAL_ROOT_DIGEST_SENTINEL
                    root_digest = str(metadata["current_root_digest"])
                    result_payload = canonical_payload(
                        {
                            "result": frozen_result,
                            "project_commit": current_commit,
                            "root_digest": root_digest,
                            "transition_digest": str(transition_digest),
                            "changed_heads": [],
                            "auxiliary_writes_digest": canonical_payload([]).sha256,
                            "evidence_head_advances_digest": canonical_payload(
                                []
                            ).sha256,
                            "auxiliary_write_count": 0,
                            "canonical_effect": canonical_effect,
                            "semantic_noop": True,
                        }
                    )
                    connection.execute("ROLLBACK")
                    return CommandOutcome(
                        command_id=command_id,
                        writer_epoch=lease.epoch,
                        replayed=True,
                        project_commit=current_commit,
                        root_digest=root_digest,
                        transition_digest=str(transition_digest),
                        changed_heads=(),
                        result=_object_from_json(result_payload.text),
                    )
                reused_blob_rows = _resolve_identical_blob_reuses(
                    connection,
                    prepared_auxiliary,
                )
                _validate_resolution_relation_endpoints(
                    connection,
                    prepared_auxiliary,
                )
                new_evidence_revisions = {
                    (
                        str(item.values["evidence_id"]),
                        int(item.values["revision"]),
                    ): str(item.values["payload_digest"])
                    for item in prepared_auxiliary
                    if item.table is AuxiliaryTable.EVIDENCE_ITEM_REVISION
                }
                prepared_head_advances: list[dict[str, Any]] = []
                for advance in evidence_head_advances:
                    current_head = _validated_evidence_head_from_connection(
                        connection, advance.evidence_id
                    )
                    actual_revision = (
                        int(current_head["revision"]) if current_head else None
                    )
                    actual_digest = (
                        str(current_head["payload_digest"]) if current_head else None
                    )
                    if (
                        actual_revision != advance.expected_revision
                        or actual_digest != advance.expected_payload_digest
                    ):
                        raise StaleCommandError(
                            f"Evidence {advance.evidence_id} expected head "
                            f"{advance.expected_revision}, current is {actual_revision}"
                        )
                    target_digest = new_evidence_revisions.get(
                        (advance.evidence_id, advance.target_revision)
                    )
                    if target_digest is None:
                        target_row = connection.execute(
                            "SELECT * FROM evidence_item_revision "
                            "WHERE evidence_id = ? AND revision = ?",
                            (advance.evidence_id, advance.target_revision),
                        ).fetchone()
                        if target_row is not None:
                            _validated_evidence_payload_from_row(connection, target_row)
                        target_digest = (
                            str(target_row["payload_digest"])
                            if target_row is not None
                            else None
                        )
                    if target_digest != advance.target_payload_digest:
                        raise StaleCommandError(
                            "Evidence head target revision is absent or has another digest"
                        )
                    prepared_head_advances.append(
                        {
                            "evidence_id": advance.evidence_id,
                            "expected_revision": advance.expected_revision,
                            "expected_payload_digest": advance.expected_payload_digest,
                            "target_revision": advance.target_revision,
                            "target_payload_digest": advance.target_payload_digest,
                        }
                    )
                auxiliary_writes_payload = canonical_payload(
                    [
                        {
                            "table": item.table.value,
                            "primary_key": {
                                column: item.values[column]
                                for column in _AUXILIARY_SPECS[item.table].primary_key
                            },
                            "row_digest": item.row_digest,
                            **(
                                {"history_project_commit": commit_no}
                                if item.table is AuxiliaryTable.RESERVATION
                                else {}
                            ),
                        }
                        for item in prepared_auxiliary
                    ]
                )
                auxiliary_writes_digest = auxiliary_writes_payload.sha256
                evidence_head_advances_payload = canonical_payload(
                    prepared_head_advances
                )
                sequence_no = int(
                    connection.execute(
                        "SELECT COALESCE(MAX(sequence_no), 0) + 1 FROM transition_journal"
                    ).fetchone()[0]
                )
                predecessor_digest = metadata["transition_head_digest"]
                changed_heads = tuple(
                    RevisionRef(write.object_id, revision)
                    for write, _, _, _, revision, _ in sorted(
                        planned, key=lambda item: item[0].object_id.key
                    )
                )
                changed_heads_json = canonical_payload(
                    [reference.key for reference in changed_heads]
                )
                planned_revision_rows = []
                for write, payload, auth_payload, terminal_payload, revision, predecessor in planned:
                    values = {
                        "object_id": write.object_id.value,
                        "revision": revision,
                        "payload_json": payload.text,
                        "payload_digest": payload.sha256,
                        "predecessor_revision": predecessor,
                        "created_actor": actor,
                        "created_session_id": write.created_session_id,
                        "created_evidence_id": write.created_evidence_id,
                        "authorization_json": auth_payload.text,
                        "terminal_history_json": terminal_payload.text,
                        "created_at": now,
                    }
                    table, _head_table = _REVISION_TABLES[write.object_id.kind]
                    planned_revision_rows.append((write, payload, revision, values, _row_digest(table, values)))
                changed_head_rows = canonical_payload([
                    {
                        "reference": RevisionRef(write.object_id, revision).key,
                        "payload_digest": payload.sha256,
                        "row_digest": row_digest,
                    }
                    for write, payload, revision, _values, row_digest in sorted(
                        planned_revision_rows, key=lambda item: item[0].object_id.key
                    )
                ])
                transition_body = {
                    "sequence_no": sequence_no,
                    "project_id": self.project_id,
                    "project_commit_no": commit_no,
                    "command_id": command_id,
                    "command_kind": command_kind,
                    "request_digest": bound_request.sha256,
                    "actor": actor,
                    "writer_epoch": lease.epoch,
                    "changed_heads": [reference.key for reference in changed_heads],
                    "auxiliary_writes_digest": auxiliary_writes_digest,
                    "evidence_head_advances_digest": evidence_head_advances_payload.sha256,
                    "authorization_digest": authorization_payload.sha256,
                    "canonical_effect": canonical_effect,
                    "predecessor_digest": predecessor_digest,
                    "created_at": now,
                }
                if int(metadata["root_digest_version"]) == 6:
                    transition_body["changed_head_rows_digest"] = changed_head_rows.sha256
                transition_digest = _digest(canonical_json_bytes(transition_body))

                commit_canonical_authority_digest = str(
                    metadata["canonical_authority_digest"]
                )
                connection.execute(
                    "INSERT INTO project_commit("
                    "commit_no, project_id, root_digest, canonical_authority_digest, "
                    "transition_head_digest, command_id, created_by, created_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        commit_no,
                        self.project_id,
                        "0" * 64,
                        commit_canonical_authority_digest,
                        transition_digest,
                        command_id,
                        actor,
                        now,
                    ),
                )
                for write, payload, revision, revision_values, revision_row_digest in planned_revision_rows:
                    revision_table, head_table = _REVISION_TABLES[write.object_id.kind]
                    connection.execute(
                        f"INSERT INTO {revision_table}("
                        "object_id, revision, payload_json, payload_digest, predecessor_revision, "
                        "created_actor, created_session_id, created_evidence_id, authorization_json, "
                        "terminal_history_json, created_at, row_digest"
                        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            *revision_values.values(),
                            revision_row_digest,
                        ),
                    )
                    connection.execute(
                        f"INSERT INTO {head_table}(object_id, revision, payload_digest, project_commit_no) "
                        "VALUES (?, ?, ?, ?) "
                        "ON CONFLICT(object_id) DO UPDATE SET revision = excluded.revision, "
                        "payload_digest = excluded.payload_digest, "
                        "project_commit_no = excluded.project_commit_no",
                        (write.object_id.value, revision, payload.sha256, commit_no),
                    )
                for auxiliary in prepared_auxiliary:
                    spec = _AUXILIARY_SPECS[auxiliary.table]
                    persisted_columns = spec.columns + (
                        ("row_digest",) if spec.stored_row_digest else ()
                    )
                    columns_sql = ", ".join(persisted_columns)
                    placeholders = ", ".join("?" for _ in persisted_columns)
                    values_tuple = tuple(
                        auxiliary.values[column] for column in spec.columns
                    ) + ((auxiliary.row_digest,) if spec.stored_row_digest else ())
                    auxiliary_primary_key = tuple(
                        auxiliary.values[column] for column in spec.primary_key
                    )
                    if (
                        auxiliary.table,
                        auxiliary_primary_key,
                    ) in reused_blob_rows:
                        continue
                    if (
                        auxiliary.table
                        is AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_HEAD
                    ):
                        connection.execute(
                            "INSERT INTO capture_scope_annotation_head("
                            "annotation_id, revision, payload_digest, project_commit_no"
                            ") VALUES (?, ?, ?, ?) "
                            "ON CONFLICT(annotation_id) DO UPDATE SET "
                            "revision = excluded.revision, "
                            "payload_digest = excluded.payload_digest, "
                            "project_commit_no = excluded.project_commit_no",
                            values_tuple,
                        )
                    else:
                        connection.execute(
                            f"INSERT INTO {auxiliary.table.value}({columns_sql}) "
                            f"VALUES ({placeholders})",
                            values_tuple,
                        )
                for advance in prepared_head_advances:
                    connection.execute(
                        "INSERT INTO evidence_item_head("
                        "evidence_id, revision, payload_digest, project_commit_no"
                        ") VALUES (?, ?, ?, ?) "
                        "ON CONFLICT(evidence_id) DO UPDATE SET "
                        "revision = excluded.revision, payload_digest = excluded.payload_digest, "
                        "project_commit_no = excluded.project_commit_no",
                        (
                            advance["evidence_id"],
                            advance["target_revision"],
                            advance["target_payload_digest"],
                            commit_no,
                        ),
                    )

                self._validate_evidence_commit_boundary(
                    connection,
                    prepared_auxiliary=prepared_auxiliary,
                    successor_source=successor_source,
                )

                root_digest = self._head_root_digest(
                    connection,
                    canonical_authority_digest=commit_canonical_authority_digest,
                )
                connection.execute(
                    "UPDATE project_commit SET root_digest = ? WHERE commit_no = ?",
                    (root_digest, commit_no),
                )
                result_payload = canonical_payload(
                    {
                        "result": frozen_result,
                        "project_commit": commit_no,
                        "root_digest": root_digest,
                        "transition_digest": transition_digest,
                        "changed_heads": [reference.key for reference in changed_heads],
                        "auxiliary_writes_digest": auxiliary_writes_digest,
                        "evidence_head_advances_digest": evidence_head_advances_payload.sha256,
                        "auxiliary_write_count": len(prepared_auxiliary),
                        "canonical_effect": canonical_effect,
                    }
                )
                connection.execute(
                    "INSERT INTO transition_journal("
                    "sequence_no, project_id, project_commit_no, command_id, command_kind, "
                    "request_digest, actor, writer_epoch, changed_heads_json, auxiliary_writes_json, auxiliary_writes_digest, authorization_json, "
                    "evidence_head_advances_json, evidence_head_advances_digest, "
                    "canonical_effect, predecessor_digest, digest_sha256, created_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        sequence_no,
                        self.project_id,
                        commit_no,
                        command_id,
                        command_kind,
                        bound_request.sha256,
                        actor,
                        lease.epoch,
                        changed_heads_json.text,
                        auxiliary_writes_payload.text,
                        auxiliary_writes_digest,
                        authorization_payload.text,
                        evidence_head_advances_payload.text,
                        evidence_head_advances_payload.sha256,
                        canonical_effect,
                        predecessor_digest,
                        transition_digest,
                        now,
                    ),
                )
                self._insert_command_result(
                    connection,
                    command_id=command_id,
                    actor=actor,
                    request_digest=bound_request.sha256,
                    writer_epoch=lease.epoch,
                    result_payload=result_payload,
                    project_commit_no=commit_no,
                    created_at=now,
                )
                if int(metadata["root_digest_version"]) == 6:
                    connection.execute(
                        "UPDATE transition_journal SET changed_head_rows_json = ? WHERE command_id = ?",
                        (changed_head_rows.text, command_id),
                    )
                authority_json = str(metadata["canonical_authority_json"])
                connection.execute(
                    "UPDATE workspace_metadata SET current_project_commit = ?, "
                    "current_root_digest = ?, transition_head_digest = ?, "
                    "canonical_authority_json = ?, canonical_authority_digest = ?, "
                    "updated_at = ? WHERE singleton = 1",
                    (
                        commit_no,
                        root_digest,
                        transition_digest,
                        authority_json,
                        commit_canonical_authority_digest,
                        now,
                    ),
                )
                self._validate_current_successor_candidate_a1(
                    connection,
                    source=successor_source,
                    projection_required=True,
                    auxiliary_writes=frozen_auxiliary,
                    evidence_head_advances=evidence_head_advances,
                )
                if int(metadata["root_digest_version"]) == 6:
                    self._verify_current_boundary(connection)
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
            finally:
                if cache_token is not None:
                    _ACTIVE_COMMIT_ENVELOPE_CACHE.reset(cache_token)

        outcome = CommandOutcome(
            command_id=command_id,
            writer_epoch=lease.epoch,
            replayed=False,
            project_commit=commit_no,
            root_digest=root_digest,
            transition_digest=transition_digest,
            changed_heads=changed_heads,
            result=_object_from_json(result_payload.text),
        )
        self._observe_event(
            EventKind.COMMAND_ACCEPTED,
            {
                "project_id": self.project_id,
                "command_id": command_id,
                "writer_epoch": lease.epoch,
                "project_commit": commit_no,
                "status": "accepted",
            },
        )
        self._observe_event(
            EventKind.PROJECT_COMMITTED,
            {
                "project_id": self.project_id,
                "command_id": command_id,
                "writer_epoch": lease.epoch,
                "project_commit": commit_no,
                "root_digest": root_digest,
                "status": "committed",
            },
        )
        self._observe_committed_effects(
            command_id=command_id,
            project_commit=commit_no,
            changed_heads=changed_heads,
            auxiliary_writes=prepared_auxiliary,
        )
        self._observe_metric(
            MetricKind.TRANSACTION_LATENCY_SECONDS,
            perf_counter() - observation_started,
            {
                "project_id": self.project_id,
                "command_id": command_id,
            },
        )
        # Preserve the crash/acknowledgement seam only after the durable
        # command has been truthfully observed as accepted.  If this hook
        # raises, the outer boundary sees the persisted command result and
        # therefore does not mislabel the durable commit as rejected.
        self._after_commit(command_id)
        return outcome

    def _validate_current_successor_candidate_a1(
        self,
        connection: sqlite3.Connection,
        *,
        source: _SuccessorStorageCommandSource | None,
        projection_required: bool,
        auxiliary_writes: Sequence[AuxiliaryWrite],
        evidence_head_advances: Sequence[EvidenceHeadAdvance],
    ) -> None:
        """Require one complete successor-Candidate A1 chain in the transaction."""

        if (
            source is None
            or source.family is not RevisionCommandFamily.CANDIDATE
            or source.command_kind != "commit_candidate_revision"
        ):
            return
        if source.target_head_key is None or not source.target_head_key.startswith(
            "candidate:"
        ):
            raise WorkspaceIntegrityError(
                "Candidate successor A1 validation has no exact target owner"
            )
        candidate_id = source.target_head_key.removeprefix("candidate:")
        row = connection.execute(
            "SELECT h.revision, h.payload_digest AS head_payload_digest, "
            "r.payload_json, r.payload_digest FROM candidate_head h "
            "JOIN candidate_revision r ON r.object_id = h.object_id "
            "AND r.revision = h.revision WHERE h.object_id = ?",
            (candidate_id,),
        ).fetchone()
        if row is None:
            raise WorkspaceIntegrityError(
                "Candidate successor A1 validation has no current Candidate head"
            )
        candidate = loads_strict_json_object(str(row["payload_json"]))
        candidate_digest = canonical_payload(candidate).sha256
        if (
            candidate.get("candidate_id") != candidate_id
            or candidate_digest != str(row["payload_digest"])
            or candidate_digest != str(row["head_payload_digest"])
        ):
            raise WorkspaceIntegrityError(
                "Candidate successor A1 validation found stale Candidate bytes"
            )

        from .candidate_revision import (
            candidate_a1_requirement,
            validate_candidate_revision,
        )

        required_a1: Mapping[str, Any] | None = None
        if candidate.get("schema_version") in {2, 3}:
            validation = validate_candidate_revision(candidate)
            if not validation.ok:
                assert validation.failure is not None
                raise WorkspaceIntegrityError(
                    "current Candidate is invalid during A1 validation: "
                    f"{validation.failure.location}: {validation.failure.message}"
                )
            required_a1 = candidate_a1_requirement(candidate)
        has_projection = bool(auxiliary_writes or evidence_head_advances)
        if required_a1 is None:
            if has_projection:
                raise WorkspaceIntegrityError(
                    "ordinary Candidate cannot persist an A1 auxiliary projection"
                )
            return
        if deep_thaw(required_a1) != dict(_SUCCESSOR_CANDIDATE_A1_REQUIREMENT):
            raise WorkspaceIntegrityError(
                "current Candidate A1 classification is outside the closed contract"
            )

        if projection_required:
            counts = {
                table: sum(item.table is table for item in auxiliary_writes)
                for table in _CANDIDATE_A1_AUXILIARY_TABLES
            }
            singular_tables = _CANDIDATE_A1_AUXILIARY_TABLES - {
                AuxiliaryTable.ALERT_SCOPE
            }
            if (
                any(counts[table] != 1 for table in singular_tables)
                or counts[AuxiliaryTable.ALERT_SCOPE] < 1
                or len(evidence_head_advances) != 1
            ):
                raise WorkspaceIntegrityError(
                    "Candidate A1 command is not the exact singular auxiliary projection"
                )
            self._validate_purported_complete_a1_persistence(
                connection,
                auxiliary_writes=auxiliary_writes,
            )

        material = _candidate_a1_material(
            self,
            connection,
            candidate=candidate,
            candidate_revision=int(row["revision"]),
            candidate_digest=candidate_digest,
            metadata=self._metadata(connection),
            require_open=True,
        )
        if (
            material["artifact_digest"] != candidate_digest
            or material["hold_lifecycle"] != "open"
            or material["resolution_id"] is not None
        ):
            raise WorkspaceIntegrityError(
                "Candidate successor A1 chain is not exact, OPEN, and proof-neutral"
            )
        if projection_required:
            advance = evidence_head_advances[0]
            if (
                advance.evidence_id != material["evidence_id"]
                or advance.target_revision != material["evidence_revision"]
                or advance.target_payload_digest != material["evidence_payload_digest"]
                or advance.expected_revision is not None
                or advance.expected_payload_digest is not None
            ):
                raise WorkspaceIntegrityError(
                    "Candidate A1 Evidence head advance differs from its exact preservation"
                )

    def _validate_purported_complete_a1_persistence(
        self,
        connection: sqlite3.Connection,
        *,
        auxiliary_writes: Sequence[AuxiliaryWrite],
    ) -> None:
        """Require verified Evidence/CAS before one canonical complete-route A1."""
        route_events = [
            item
            for item in auxiliary_writes
            if item.table is AuxiliaryTable.ALERT_EVENT
            and str(item.values["alert_id"]).startswith(
                _PURPORTED_COMPLETE_ALERT_PREFIX
            )
        ]
        if not route_events:
            return
        if len(route_events) != 1:
            raise WorkspaceIntegrityError(
                "one purported-complete-route command must persist exactly one A1 event"
            )
        event = route_events[0]
        alert_id = str(event.values["alert_id"])
        package_sha256 = alert_id.removeprefix(_PURPORTED_COMPLETE_ALERT_PREFIX)
        if re.fullmatch(r"[0-9a-f]{64}", package_sha256) is None:
            raise WorkspaceIntegrityError(
                "purported-complete-route A1 alert has no package SHA-256"
            )
        route_ids = _candidate_a1_route_ids(package_sha256)
        summary = event.values.get("summary_json")
        if (
            alert_id != route_ids.alert_id
            or event.values.get("severity") != "A1"
            or not isinstance(summary, Mapping)
            or set(summary) != {"summary_code", "trigger_digest", "closure_digest"}
            or summary.get("summary_code") != "candidate_review_required"
            or summary.get("trigger_digest") != package_sha256
            or not isinstance(summary.get("closure_digest"), str)
            or re.fullmatch(r"[0-9a-f]{64}", str(summary["closure_digest"])) is None
        ):
            raise WorkspaceIntegrityError(
                "purported-complete-route alert is not the exact inactive A1 contract"
            )

        scopes = sorted(
            (
                int(item.values["ordinal"]),
                str(item.values["scope_id"]),
            )
            for item in auxiliary_writes
            if item.table is AuxiliaryTable.ALERT_SCOPE
            and item.values["alert_id"] == alert_id
        )
        delivery_rows = [
            item
            for item in auxiliary_writes
            if item.table is AuxiliaryTable.ALERT_DELIVERY_INTENT
            and item.values["alert_id"] == alert_id
        ]
        hold_rows = [
            item
            for item in auxiliary_writes
            if item.table is AuxiliaryTable.HOLD and item.values["alert_id"] == alert_id
        ]
        scope_ids = tuple(scope_id for _ordinal, scope_id in scopes)
        validated = _validated_purported_complete_evidence(
            connection,
            evidence_id=route_ids.evidence_id,
        )
        expected_scope_ids = tuple(
            sorted(
                {
                    route_ids.intake_id,
                    route_ids.evidence_id,
                    *validated["claimed_scope"],
                    *(
                        ()
                        if validated["candidate_id"] is None
                        else (validated["candidate_id"],)
                    ),
                }
            )
        )
        if (
            not scopes
            or tuple(ordinal for ordinal, _scope_id in scopes)
            != tuple(range(len(scopes)))
            or scope_ids != expected_scope_ids
            or len(delivery_rows) != 1
            or delivery_rows[0].values["delivery_intent_id"]
            != route_ids.delivery_intent_id
            or delivery_rows[0].values["transport_kind"] != "task_only"
            or len(hold_rows) != 1
            or hold_rows[0].values["hold_id"] != route_ids.hold_id
            or hold_rows[0].values["lifecycle"] != "open"
            or tuple(hold_rows[0].values["exact_scope_json"]) != scope_ids
        ):
            raise WorkspaceIntegrityError(
                "purported-complete-route A1 lacks its exact scope, hold, or task-only delivery"
            )

        closure_digest = str(summary["closure_digest"])
        if validated["closure_manifest_sha256"] != closure_digest:
            raise WorkspaceIntegrityError(
                "purported-complete-route A1 closure differs from verified Evidence"
            )
        bundle = self._load_verified_closure_bundle_from_connection(
            connection,
            cas=EvidenceCAS(self.paths),
            closure_id=route_ids.closure_id,
            metadata=self._metadata(connection),
            origin_project_commit_no=validated["origin_project_commit_no"],
        )
        if bundle.manifest.manifest_sha256 != closure_digest:
            raise WorkspaceIntegrityError(
                "purported-complete-route A1 cannot reverify its physical Evidence closure"
            )

    def _validate_evidence_commit_boundary(
        self,
        connection: sqlite3.Connection,
        *,
        prepared_auxiliary: Sequence[_PreparedAuxiliary],
        successor_source: _SuccessorStorageCommandSource | None = None,
    ) -> None:
        """Fail the writer transaction unless verified availability is real."""

        cas = EvidenceCAS(self.paths)
        verified_evidence: set[tuple[str, int]] = set()
        closureless_native_evidence: set[tuple[str, int]] = set()
        closureless_derived_evidence: set[tuple[str, int]] = set()
        capture_backed_evidence: set[tuple[str, int]] = set()
        closure_ids: list[str] = []
        closure_evidence: set[tuple[str, int]] = set()
        for item in prepared_auxiliary:
            if item.table is AuxiliaryTable.BLOB:
                values = item.values
                availability = str(values["availability_state"])
                integrity = str(values["integrity_state"])
                quarantine = str(values["quarantine_state"])
                if availability not in {
                    "installed_pending_metadata",
                    "verified_available",
                    "missing",
                    "unavailable",
                }:
                    raise ValueError("Blob availability_state is not closed")
                if integrity not in {"verified", "corrupt", "unknown"}:
                    raise ValueError("Blob integrity_state is not closed")
                if quarantine not in {"clear", "quarantined"}:
                    raise ValueError("Blob quarantine_state is not closed")
                if availability == "verified_available":
                    raw_capture_custody = (
                        successor_source is not None
                        and successor_source.command_kind == "commit_raw_capture"
                    )
                    quarantine_reason = values.get("quarantine_reason")
                    if integrity != "verified" or (
                        quarantine != "clear" and not raw_capture_custody
                    ):
                        raise WorkspaceIntegrityError(
                            "verified-available Blob metadata has incompatible state"
                        )
                    if (
                        quarantine == "quarantined"
                        and (
                            not isinstance(quarantine_reason, str)
                            or not quarantine_reason
                        )
                    ) or (quarantine == "clear" and quarantine_reason is not None):
                        raise WorkspaceIntegrityError(
                            "Blob quarantine state and reason disagree"
                        )
                    record = BlobRecord(
                        sha256=str(values["sha256"]),
                        length=int(values["byte_length"]),
                        media_type=str(values["media_type"]),
                        encoding=(
                            str(values["encoding"])
                            if values["encoding"] is not None
                            else None
                        ),
                        logical_path=str(values["logical_cas_path"]),
                        integrity_state=integrity,
                        availability_state=availability,
                        quarantine_state=quarantine,
                        quarantine_reason=quarantine_reason,
                        first_verified_at=(
                            str(values["first_verified_at"])
                            if values["first_verified_at"] is not None
                            else ""
                        ),
                        last_verified_at=(
                            str(values["last_verified_at"])
                            if values["last_verified_at"] is not None
                            else ""
                        ),
                    )
                    cas.verify_record(record)
            elif item.table is AuxiliaryTable.EVIDENCE_ITEM_REVISION:
                if str(item.values["availability_state"]) == "verified_available":
                    identity = (
                        str(item.values["evidence_id"]),
                        int(item.values["revision"]),
                    )
                    verified_evidence.add(identity)
                    if str(item.values["subtype"]) == "native_material":
                        closureless_native_evidence.add(identity)
                    if (
                        successor_source is not None
                        and (
                            (
                                successor_source.command_kind
                                == _EVIDENCE_MEANING_COMMAND_KIND
                                and successor_source.semantic_payload.get(
                                    "interpreted_inputs"
                                )
                            )
                            or (
                                successor_source.command_kind
                                == _ADMISSION_CASE_COMMAND_KIND
                                and str(item.values["subtype"])
                                == ADMISSION_CASE_EVIDENCE_SUBTYPE
                            )
                        )
                    ):
                        closureless_derived_evidence.add(identity)
            elif item.table is AuxiliaryTable.EVIDENCE_CAPTURE_SOURCE:
                identity = (
                    str(item.values["evidence_id"]),
                    int(item.values["evidence_revision"]),
                )
                capture_backed_evidence.add(identity)
                captured_blob = connection.execute(
                    "SELECT b.* FROM raw_capture_artifact a "
                    "JOIN blob b ON b.sha256 = a.blob_sha256 "
                    "WHERE a.capture_id = ? AND a.ordinal = ?",
                    (
                        item.values["capture_id"],
                        item.values["artifact_ordinal"],
                    ),
                ).fetchone()
                if (
                    captured_blob is None
                    or str(captured_blob["availability_state"]) != "verified_available"
                    or str(captured_blob["integrity_state"]) != "verified"
                    or str(captured_blob["quarantine_state"]) != "clear"
                ):
                    raise WorkspaceIntegrityError(
                        "Evidence capture source does not bind an available verified artifact"
                    )
                cas.verify_record(
                    BlobRecord(
                        sha256=str(captured_blob["sha256"]),
                        length=int(captured_blob["byte_length"]),
                        media_type=str(captured_blob["media_type"]),
                        encoding=(
                            str(captured_blob["encoding"])
                            if captured_blob["encoding"] is not None
                            else None
                        ),
                        logical_path=str(captured_blob["logical_cas_path"]),
                        integrity_state=str(captured_blob["integrity_state"]),
                        availability_state=str(captured_blob["availability_state"]),
                        quarantine_state=str(captured_blob["quarantine_state"]),
                        first_verified_at=(
                            str(captured_blob["first_verified_at"])
                            if captured_blob["first_verified_at"] is not None
                            else ""
                        ),
                        last_verified_at=(
                            str(captured_blob["last_verified_at"])
                            if captured_blob["last_verified_at"] is not None
                            else ""
                        ),
                    )
                )
            elif item.table is AuxiliaryTable.CLOSURE_MANIFEST:
                closure_ids.append(str(item.values["closure_id"]))
                contract = loads_strict_json_object(str(item.values["contract_json"]))
                manifest = closure_manifest_from_payload(contract)
                closure_evidence.update(
                    (member.member_id, int(member.revision))
                    for member in manifest.members
                    if member.kind == "evidence" and member.revision is not None
                )

        if not (
            verified_evidence
            - closureless_native_evidence
            - closureless_derived_evidence
            - capture_backed_evidence
        ).issubset(closure_evidence):
            raise WorkspaceIntegrityError(
                "verified-available Evidence requires an exact closure in the same command"
            )
        metadata = self._metadata(connection)
        if closure_ids:
            for closure_id in closure_ids:
                self._load_verified_closure_bundle_from_connection(
                    connection,
                    cas=cas,
                    closure_id=closure_id,
                    metadata=metadata,
                    pending_canonical_authority_digest=str(
                        metadata["canonical_authority_digest"]
                    ),
                )
    def _after_commit(self, command_id: str) -> None:
        """Crash-injection seam after durability and before caller acknowledgement."""

        del command_id

    def _observe_committed_effects(
        self,
        *,
        command_id: str,
        project_commit: int,
        changed_heads: Sequence[RevisionRef],
        auxiliary_writes: Sequence[_PreparedAuxiliary],
    ) -> None:
        """Emit proof-neutral owner events after one authoritative commit.

        Auxiliary rows and revision heads remain the authority.  This adapter
        only translates already-committed effects into the closed observation
        vocabulary; observer failure is deliberately ignored by the safe
        emission boundary.
        """

        base = {
            "project_id": self.project_id,
            "command_id": command_id,
            "project_commit": project_commit,
        }
        for reference in changed_heads:
            if reference.object_id.kind is IdentityKind.CONTEXT:
                self._observe_event(
                    EventKind.CONTEXT_STALENESS_CHANGED,
                    {
                        **base,
                        "context_id": reference.object_id.value,
                        "status": "head_advanced",
                    },
                )

        emitted: set[tuple[EventKind, str]] = set()
        for item in auxiliary_writes:
            values = item.values
            event: EventKind | None = None
            identity = item.table.value
            attributes: dict[str, Any] = {**base}
            if item.table is AuxiliaryTable.CLOSURE_MANIFEST:
                event, attributes["status"] = (
                    EventKind.EVIDENCE_CLOSURE_CHECKED,
                    "verified",
                )
            elif item.table is AuxiliaryTable.RESERVATION:
                event, attributes["status"] = EventKind.RESERVATION_CHANGED, "committed"
                attributes["session_id"] = str(values["session_id"])
                identity = str(values["reservation_id"])
            elif item.table is AuxiliaryTable.SESSION_SETTLEMENT:
                event, attributes["status"] = EventKind.SETTLEMENT_CHANGED, "settled"
                attributes["session_id"] = str(values["session_id"])
                identity = str(values["settlement_id"])
            elif item.table is AuxiliaryTable.ATTEMPT_REFERENCE:
                event, attributes["status"] = (
                    EventKind.ATTEMPT_REFERENCE_CHANGED,
                    "committed",
                )
                attributes["attempt_id"] = str(values["attempt_id"])
                identity = str(values["attempt_id"])
            elif item.table is AuxiliaryTable.INBOX_RECEIPT:
                event, attributes["status"] = (
                    EventKind.ATTEMPT_RECONCILED,
                    "receipt_persisted",
                )
                attributes["attempt_id"] = str(values["attempt_id"])
                identity = str(values["attempt_id"])
            elif item.table in {AuxiliaryTable.ALERT_EVENT, AuxiliaryTable.ALERT_SCOPE}:
                event, attributes["status"] = EventKind.ALERT_CHANGED, "committed"
                attributes["alert_id"] = str(values["alert_id"])
                identity = str(values["alert_id"])
            elif item.table in {AuxiliaryTable.HOLD, AuxiliaryTable.HOLD_RESOLUTION}:
                event, attributes["status"] = EventKind.HOLD_CHANGED, "committed"
                attributes["hold_id"] = str(values["hold_id"])
                identity = str(values["hold_id"])
            elif item.table is AuxiliaryTable.ALERT_DELIVERY_INTENT:
                event, attributes["status"] = (
                    EventKind.DELIVERY_INTENT_CHANGED,
                    "inactive",
                )
                attributes["alert_id"] = str(values["alert_id"])
                identity = str(values["delivery_intent_id"])
            if event is not None and (event, identity) not in emitted:
                emitted.add((event, identity))
                self._observe_event(event, attributes)

    @contextmanager
    def snapshot_connection(self) -> Iterator[sqlite3.Connection]:
        """Expose a read-only, profiled snapshot connection for bounded queries."""

        with self._connection(read_only=True) as connection:
            self._reject_retired_observer_workspace(
                connection,
                operation="raw snapshot access",
            )
            yield connection

    def checkpoint_wal(
        self,
        *,
        mode: str,
        expected_project_commit: int,
        expected_root_digest: str,
        expected_canonical_authority_digest: str,
    ) -> tuple[int, int, int]:
        normalized = mode.upper()
        if normalized not in {"PASSIVE", "FULL", "RESTART", "TRUNCATE"}:
            raise ValueError("unsupported WAL checkpoint mode")
        with self._connection() as connection:
            self.paths.revalidate_physical(require_root=True, require_database=True)
            metadata = self._metadata(connection)
            _expected_state(
                metadata,
                expected_project_commit=expected_project_commit,
                expected_root_digest=expected_root_digest,
                expected_canonical_authority_digest=expected_canonical_authority_digest,
            )
            row = connection.execute(f"PRAGMA wal_checkpoint({normalized})").fetchone()
        result = tuple(int(value) for value in row)
        busy, log_frames, checkpointed_frames = result
        checkpoint_complete = busy == 0 and checkpointed_frames >= log_frames
        if checkpoint_complete:
            self._observe_event(
                EventKind.SQLITE_CHECKPOINTED,
                {
                    "project_id": self.project_id,
                    "project_commit": expected_project_commit,
                    "status": "checkpointed",
                    "count": checkpointed_frames,
                },
            )
        else:
            self._observe_event(
                EventKind.SQLITE_BUSY,
                {
                    "project_id": self.project_id,
                    "project_commit": expected_project_commit,
                    "status": "partial",
                    "reason_code": "wal_checkpoint_busy",
                    "count": checkpointed_frames,
                },
                level=ObservationLevel.WARN,
            )
            self._observe_metric(
                MetricKind.TRANSACTION_BUSY_TOTAL,
                1,
                {"project_id": self.project_id},
            )
        return result

    def export_verified_backup(self, target: Path) -> WorkspaceBackupReport:
        """Create one integrity-verified online SQLite snapshot through store ownership."""

        target = Path(target).expanduser().absolute()
        if target.exists() or target.is_symlink():
            raise FileExistsError(f"backup target already exists: {target}")
        if not target.parent.is_dir() or target.parent.is_symlink():
            raise WorkspaceStoreError(
                "backup target parent must be an existing plain directory"
            )
        created = False
        try:
            descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(descriptor)
            created = True
            with self._connection(read_only=True) as source:
                destination = sqlite3.connect(
                    target,
                    isolation_level=None,
                    timeout=0,
                )
                try:
                    source.backup(destination)
                finally:
                    destination.close()
            copied = _connect_workspace(target)
            try:
                copied_schema = verify_schema_contract(
                    copied,
                    schema_version=int(copied.execute("PRAGMA user_version").fetchone()[0]),
                )
                copied_report = self.verify_integrity(_connection_override=copied)
                copied_metadata = self._metadata(copied)
                high_watermark = int(
                    copied.execute(
                        "SELECT COALESCE(MAX(epoch), 0) FROM writer_epoch"
                    ).fetchone()[0]
                )
                copied.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                mode = str(
                    copied.execute("PRAGMA journal_mode = DELETE").fetchone()[0]
                ).casefold()
                if mode != "delete":
                    raise WorkspaceIntegrityError(
                        "verified backup could not be sealed as a standalone SQLite image"
                    )
            finally:
                copied.close()
            for sidecar in (
                target.with_name(target.name + "-wal"),
                target.with_name(target.name + "-shm"),
            ):
                if sidecar.exists():
                    if sidecar.stat().st_size != 0:
                        raise WorkspaceIntegrityError(
                            "verified backup retained a non-empty SQLite sidecar"
                        )
                    sidecar.unlink()
            raw = target.read_bytes()
            report = WorkspaceBackupReport(
                target=target,
                project_id=self.project_id,
                root_identity=str(copied_metadata["root_identity"]),
                canonical_authority_digest=str(
                    copied_metadata["canonical_authority_digest"]
                ),
                current_writer_epoch=copied_report.current_writer_epoch,
                writer_epoch_high_watermark=high_watermark,
                project_commit=copied_report.current_project_commit,
                root_digest=copied_report.current_root_digest,
                transition_head_digest=copied_report.transition_head_digest,
                schema_version=copied_schema.schema_version,
                operating_mode=str(copied_metadata["operating_mode"]),
                root_digest_version=int(copied_metadata["root_digest_version"]),
                migration_digest=copied_schema.migration_digest,
                schema_object_digest=copied_schema.schema_object_digest,
                backup_sha256=_digest(raw),
                byte_length=len(raw),
                created_at=self._clock(),
            )
            self._observe_event(
                EventKind.BACKUP_CHANGED,
                {
                    "project_id": self.project_id,
                    "project_commit": report.project_commit,
                    "root_digest": report.root_digest,
                    "byte_count": report.byte_length,
                    "status": "sqlite_snapshot_verified",
                },
            )
            return report
        except BaseException:
            if created and target.exists():
                target.unlink()
            if created:
                for suffix in ("-wal", "-shm"):
                    sidecar = target.with_name(target.name + suffix)
                    if sidecar.exists():
                        sidecar.unlink()
            raise

    def get_head(self, object_id: TypedWorkspaceId) -> StoredRevision | None:
        with self._connection(read_only=True) as connection:
            self._reject_retired_observer_workspace(
                connection,
                operation="revision reads",
            )
            if not connection.in_transaction:
                connection.execute("BEGIN")
            row = _typed_head_from_connection(connection, object_id)
            return None if row is None else self._stored_revision(object_id, row)

    def get_revision(self, reference: RevisionRef) -> StoredRevision | None:
        revision_table, _ = _REVISION_TABLES[reference.object_id.kind]
        with self._connection(read_only=True) as connection:
            self._reject_retired_observer_workspace(
                connection,
                operation="revision reads",
            )
            if not connection.in_transaction:
                connection.execute("BEGIN")
            row = connection.execute(
                f"SELECT * FROM {revision_table} WHERE object_id = ? AND revision = ?",
                (reference.object_id.value, reference.revision),
            ).fetchone()
            if row is None:
                return None
            head = _typed_head_from_connection(connection, reference.object_id)
            if head is not None and int(head["revision"]) < reference.revision:
                raise WorkspaceIntegrityError("owner revision lies beyond its current head")
            if (
                (head is None or int(head["revision"]) != reference.revision)
                and int(self._metadata(connection)["root_digest_version"]) == 6
            ):
                # Explicit historical retrieval can recover its origin from
                # retained history; current head reads use the exact head commit.
                journal_index = _validated_journal_index(connection, project_id=self.project_id)
                origins = [
                    item for item in journal_index.journals
                    if reference.key in item.changed_heads
                ]
                if not origins and reference.revision == 1:
                    _require_retained_genesis_revision(
                        connection, reference.object_id, row, journal_index=journal_index,
                    )
                elif len(origins) != 1:
                    raise WorkspaceIntegrityError("historical typed revision lacks one exact origin")
                else:
                    _require_typed_revision_binding(origins[0], reference.object_id, row)
            return self._stored_revision(reference.object_id, row)


    def read_metadata(self) -> Mapping[str, Any]:
        with self._connection(read_only=True) as connection:
            if not connection.in_transaction:
                connection.execute("BEGIN")
            self._reject_retired_observer_workspace(
                connection,
                operation="metadata reads",
            )
            row = self._metadata(connection)
            if int(row["root_digest_version"]) == 6:
                self._verify_current_boundary(connection)
        return MappingProxyType(dict(row))


    def _candidate_a1_binding_from_connection(
        self,
        connection: sqlite3.Connection,
        *,
        candidate_id: str,
        candidate_revision: int,
        candidate_digest: str,
        require_current: bool = True,
        require_open: bool = True,
    ) -> CandidateA1StoreBinding:
        metadata = self._metadata(connection)
        if not is_direct_mission_generation(
            int(metadata["schema_version"]),
            int(metadata["root_digest_version"]),
            str(metadata["operating_mode"]),
        ):
            raise WorkspaceIntegrityError(
                "Candidate A1 binding requires a supported direct Mission store"
            )
        if require_current:
            row = _typed_head_from_connection(
                connection, TypedWorkspaceId(IdentityKind.CANDIDATE, candidate_id)
            )
            if row is None or (
                int(row["revision"]) != candidate_revision
                or str(row["payload_digest"]) != candidate_digest
            ):
                raise StaleCommandError(
                    "Candidate A1 request does not bind the current exact direct-owner Candidate"
                )
        else:
            row = connection.execute(
                "SELECT * FROM candidate_revision "
                "WHERE object_id = ? AND revision = ?",
                (candidate_id, candidate_revision),
            ).fetchone()
            if row is None or (
                str(row["payload_digest"]) != candidate_digest
            ):
                raise StaleCommandError(
                    "Candidate A1 request does not bind the exact direct-owner Candidate revision"
                )
        if row is not None:
            _validate_typed_revision_row(
                TypedWorkspaceId(IdentityKind.CANDIDATE, candidate_id), row
            )
            candidate = loads_strict_json_object(str(row["payload_json"]))
            if canonical_payload(candidate).sha256 != candidate_digest:
                raise WorkspaceIntegrityError(
                    "direct-owner Candidate A1 payload digest is stale"
                )
            if candidate.get("schema_version") in {2, 3}:
                from .candidate_revision import (
                    candidate_a1_requirement,
                    validate_candidate_revision,
                )

                validation = validate_candidate_revision(candidate)
                if not validation.ok:
                    assert validation.failure is not None
                    raise WorkspaceIntegrityError(
                        "direct-owner Candidate A1 payload is invalid: "
                        f"{validation.failure.location}: {validation.failure.message}"
                    )
                requires_a1 = candidate_a1_requirement(candidate) is not None
            else:
                historical_revision = candidate.get("revision")
                if (
                    isinstance(historical_revision, bool)
                    or not isinstance(historical_revision, int)
                    or historical_revision < 1
                ):
                    raise WorkspaceIntegrityError(
                        "historical Candidate A1 revision identity is invalid"
                    )
                requires_a1 = _historical_candidate_requires_a1(candidate)
            if not requires_a1:
                raise ValueError(
                    "ordinary partial Candidate has no Candidate A1 binding"
                )
            material = _candidate_a1_material(
                self,
                connection,
                candidate=candidate,
                candidate_revision=candidate_revision,
                candidate_digest=candidate_digest,
                metadata=metadata,
                require_open=require_open,
            )
            return _issue_candidate_a1_store_binding(
                project_id=str(metadata["project_id"]),
                root_identity=self.paths.root_identity,
                project_commit=int(metadata["current_project_commit"]),
                root_digest=str(metadata["current_root_digest"]),
                canonical_authority_digest=str(metadata["canonical_authority_digest"]),
                candidate_id=candidate_id,
                candidate_revision=candidate_revision,
                candidate_digest=candidate_digest,
                **material,
            )

        raise AssertionError("Candidate A1 binding lookup returned no row")


    def read_candidate_revision(
        self,
        *,
        candidate_id: str,
        mission_id: str,
        revision: int | None = None,
    ) -> object:
        """Read one direct successor Candidate revision."""

        candidate_id = _require_text(candidate_id, "candidate_id")
        return self._read_successor_direct_owner_revision(
            kind=IdentityKind.CANDIDATE,
            mission_id=_require_text(mission_id, "mission_id"),
            identity=candidate_id,
            revision=revision,
        )

    def read_candidate_author_root_thread(
        self,
        candidate_ref: CandidateA1Ref,
    ) -> str:
        """Resolve the author root from exact persisted Candidate custody."""

        if type(candidate_ref) is not CandidateA1Ref:
            raise TypeError(
                "Candidate author lookup requires one exact CandidateA1Ref"
            )
        with self._connection(read_only=True) as connection:
            row = connection.execute(
                "SELECT payload_json, payload_digest FROM candidate_revision "
                "WHERE object_id = ? AND revision = ?",
                (candidate_ref.candidate_id, candidate_ref.revision),
            ).fetchone()
            if row is None or str(row["payload_digest"]) != (
                candidate_ref.digest_sha256
            ):
                raise StaleCommandError(
                    "Candidate author lookup does not bind the exact revision"
                )
            candidate = loads_strict_json_object(str(row["payload_json"]))
            if candidate.get("mission_id") != candidate_ref.mission_id:
                raise StaleCommandError(
                    "Candidate author lookup belongs to another Mission"
                )
            author = _candidate_author_root_thread(
                connection,
                candidate,
                candidate_revision=candidate_ref.revision,
                candidate_digest=candidate_ref.digest_sha256,
            )
            if author is None:
                raise WorkspaceIntegrityError(
                    "Candidate author cannot be reconstructed from exact custody"
                )
            return author


    def read_candidate_a1_binding(
        self,
        *,
        candidate_id: str,
        candidate_revision: int,
        candidate_digest: str,
    ) -> CandidateA1StoreBinding:
        """Reissue one exact current direct Candidate's open A1 preservation."""

        candidate_id = _require_text(candidate_id, "candidate_id")
        if (
            isinstance(candidate_revision, bool)
            or not isinstance(candidate_revision, int)
            or candidate_revision < 1
        ):
            raise ValueError("candidate_revision must be positive")
        if (
            not isinstance(candidate_digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", candidate_digest) is None
        ):
            raise ValueError("candidate_digest must be lowercase SHA-256")
        with self._connection(read_only=True) as connection:
            owns_read_transaction = not connection.in_transaction
            if owns_read_transaction:
                connection.execute("BEGIN")
            try:
                return self._candidate_a1_binding_from_connection(
                    connection,
                    candidate_id=candidate_id,
                    candidate_revision=candidate_revision,
                    candidate_digest=candidate_digest,
                )
            finally:
                if owns_read_transaction and connection.in_transaction:
                    connection.execute("ROLLBACK")

    def list_mission_candidate_a1_bindings(
        self,
        mission_id: str,
    ) -> tuple[CandidateA1StoreBinding, ...]:
        """Reissue every exact Candidate A1 binding in one Mission snapshot.

        The enumeration is revision-aware: a later Candidate head cannot hide
        an earlier still-open A1 or make its internal preservation Evidence
        appear to belong to the later revision. Resolved bindings remain
        visible to read-side classification but are not checkpoint blockers.
        """

        mission_id = _require_text(mission_id, "mission_id")
        with self._connection(read_only=True) as connection:
            owns_read_transaction = not connection.in_transaction
            if owns_read_transaction:
                connection.execute("BEGIN")
            try:
                rows = tuple(
                    connection.execute(
                        "SELECT object_id, revision, payload_json, payload_digest "
                        "FROM candidate_revision ORDER BY object_id, revision"
                    )
                )
                result: list[CandidateA1StoreBinding] = []
                from .candidate_revision import (
                    candidate_a1_requirement,
                    validate_candidate_revision,
                )

                for row in rows:
                    candidate = loads_strict_json_object(str(row["payload_json"]))
                    if candidate.get("schema_version") in {2, 3}:
                        candidate_mission_id = candidate.get("mission_id")
                    else:
                        author = candidate.get("author")
                        candidate_mission_id = (
                            author.get("mission_id")
                            if isinstance(author, Mapping)
                            else None
                        )
                        if (
                            not isinstance(candidate_mission_id, str)
                            or not candidate_mission_id
                        ):
                            raise WorkspaceIntegrityError(
                                "historical Candidate A1 enumeration found no "
                                "exact author Mission identity"
                            )
                    if candidate_mission_id != mission_id:
                        continue
                    if candidate.get("schema_version") in {2, 3}:
                        validation = validate_candidate_revision(candidate)
                        if not validation.ok:
                            assert validation.failure is not None
                            raise WorkspaceIntegrityError(
                                "direct-owner Candidate A1 enumeration found an "
                                "invalid revision: "
                                f"{validation.failure.location}: "
                                f"{validation.failure.message}"
                            )
                        requires_a1 = (
                            candidate_a1_requirement(candidate) is not None
                        )
                    else:
                        historical_revision = candidate.get("revision")
                        if (
                            isinstance(historical_revision, bool)
                            or not isinstance(historical_revision, int)
                            or historical_revision < 1
                        ):
                            raise WorkspaceIntegrityError(
                                "historical Candidate A1 enumeration found an "
                                "invalid revision identity"
                            )
                        requires_a1 = _historical_candidate_requires_a1(candidate)
                    if not requires_a1:
                        continue
                    candidate_digest = str(row["payload_digest"])
                    if canonical_payload(candidate).sha256 != candidate_digest:
                        raise WorkspaceIntegrityError(
                            "direct-owner Candidate A1 history payload digest is stale"
                        )
                    binding = self._candidate_a1_binding_from_connection(
                        connection,
                        candidate_id=str(row["object_id"]),
                        candidate_revision=int(row["revision"]),
                        candidate_digest=candidate_digest,
                        require_current=False,
                        require_open=False,
                    )
                    binding.verify_issued()
                    result.append(binding)
                return tuple(result)
            finally:
                if owns_read_transaction and connection.in_transaction:
                    connection.execute("ROLLBACK")



    def _load_verified_closure_bundle_from_connection(
        self,
        connection: sqlite3.Connection,
        *,
        cas: EvidenceCAS,
        closure_id: str,
        metadata: sqlite3.Row,
        pending_canonical_authority_digest: str | None = None,
        auxiliary_specs: Mapping[AuxiliaryTable, _AuxiliarySpec] = _AUXILIARY_SPECS,
        journal_index: _ValidatedJournalIndex | None = None,
        origin_project_commit_no: int | None = None,
    ) -> VerifiedEvidenceClosureBundle:
        closure_row = connection.execute(
            "SELECT * FROM closure_manifest WHERE closure_id = ?",
            (closure_id,),
        ).fetchone()
        if closure_row is None:
            raise WorkspaceIntegrityError("committed Evidence closure is absent")
        contract = loads_strict_json_object(str(closure_row["contract_json"]))
        manifest = closure_manifest_from_payload(contract)
        if (
            manifest.closure_id != closure_id
            or str(closure_row["root_kind"]) != manifest.root.target_kind
            or str(closure_row["root_digest"]) != manifest.manifest_sha256
        ):
            raise WorkspaceIntegrityError(
                "committed Evidence closure binding is inconsistent"
            )
        persisted_members = loads_strict_json(str(closure_row["members_json"]))
        expected_members = [member.to_payload() for member in manifest.members]
        if canonical_json_bytes(persisted_members) != canonical_json_bytes(
            expected_members
        ):
            raise WorkspaceIntegrityError("committed Evidence closure members diverge")
        if pending_canonical_authority_digest is None:
            origin = _validated_persisted_closure_authority_at_write(
                connection,
                closure_id=closure_id,
                auxiliary_specs=auxiliary_specs,
                journal_index=journal_index,
                project_commit_no=origin_project_commit_no,
            )
            expected_authority_digest = origin.canonical_authority_digest
        else:
            if (
                not isinstance(pending_canonical_authority_digest, str)
                or re.fullmatch(r"[0-9a-f]{64}", pending_canonical_authority_digest)
                is None
                or pending_canonical_authority_digest
                != str(metadata["canonical_authority_digest"])
            ):
                raise WorkspaceIntegrityError(
                    "pending Evidence closure authority is stale"
                )
            expected_authority_digest = pending_canonical_authority_digest
        if (
            canonical_payload(manifest.canonical_pre_state).sha256
            != expected_authority_digest
        ):
            raise WorkspaceIntegrityError(
                "Evidence closure canonical pre-state differs from its authority-at-write"
            )

        records: dict[str, BlobRecord] = {}
        for digest in manifest.blob_sha256s:
            blob_row = connection.execute(
                "SELECT sha256, byte_length, media_type, encoding, integrity_state, "
                "availability_state, logical_cas_path, first_verified_at, "
                "last_verified_at, quarantine_state FROM blob WHERE sha256 = ?",
                (digest,),
            ).fetchone()
            if blob_row is None:
                raise WorkspaceIntegrityError(
                    "closure references absent committed Blob metadata"
                )
            record = BlobRecord(
                sha256=str(blob_row["sha256"]),
                length=int(blob_row["byte_length"]),
                media_type=str(blob_row["media_type"]),
                encoding=(
                    str(blob_row["encoding"])
                    if blob_row["encoding"] is not None
                    else None
                ),
                logical_path=str(blob_row["logical_cas_path"]),
                integrity_state=str(blob_row["integrity_state"]),
                availability_state=str(blob_row["availability_state"]),
                quarantine_state=str(blob_row["quarantine_state"]),
                quarantine_reason=None,
                first_verified_at=(
                    str(blob_row["first_verified_at"])
                    if blob_row["first_verified_at"] is not None
                    else ""
                ),
                last_verified_at=(
                    str(blob_row["last_verified_at"])
                    if blob_row["last_verified_at"] is not None
                    else ""
                ),
            )
            if not record.ordinary_available:
                raise WorkspaceIntegrityError(
                    "committed Blob metadata is not verified available"
                )
            records[digest] = record

        for evidence_member in (
            member for member in manifest.members if member.kind == "evidence"
        ):
            evidence_row = connection.execute(
                "SELECT payload_digest, availability_state, canonical_effect "
                "FROM evidence_item_revision WHERE evidence_id = ? AND revision = ?",
                (evidence_member.member_id, evidence_member.revision),
            ).fetchone()
            head_row = connection.execute(
                "SELECT revision, payload_digest FROM evidence_item_head WHERE evidence_id = ?",
                (evidence_member.member_id,),
            ).fetchone()
            if evidence_row is None or head_row is None:
                raise WorkspaceIntegrityError(
                    "committed visible Evidence revision is absent"
                )
            if (
                int(head_row["revision"]) < int(evidence_member.revision)
                or evidence_member.payload_sha256 != str(evidence_row["payload_digest"])
                or str(evidence_row["availability_state"]) != "verified_available"
                or str(evidence_row["canonical_effect"]) != "none"
            ):
                raise WorkspaceIntegrityError(
                    "Evidence history does not bind one verified-available closure revision"
                )
            expected_blob_ids = {
                reference.target_id
                for reference in evidence_member.references
                if reference.relation == "blob" and reference.target_kind == "blob"
            }
            persisted_blob_ids = {
                str(row["blob_sha256"])
                for row in connection.execute(
                    "SELECT blob_sha256 FROM evidence_blob WHERE evidence_id = ? "
                    "AND evidence_revision = ?",
                    (evidence_member.member_id, evidence_member.revision),
                )
            }
            if not expected_blob_ids or expected_blob_ids != persisted_blob_ids:
                raise WorkspaceIntegrityError(
                    "committed Evidence Blob links differ from the frozen closure"
                )
            provenance_ids = {
                reference.target_id
                for reference in evidence_member.references
                if reference.relation == "provenance"
            }
            disclosure_ids = {
                reference.target_id
                for reference in evidence_member.references
                if reference.relation == "independence_disclosure"
            }
            if not provenance_ids or not disclosure_ids:
                raise WorkspaceIntegrityError(
                    "Evidence closure lacks required custody metadata"
                )
            for provenance_id in provenance_ids:
                row = connection.execute(
                    "SELECT 1 FROM provenance_event WHERE provenance_id = ? "
                    "AND evidence_id = ? AND evidence_revision = ?",
                    (
                        provenance_id,
                        evidence_member.member_id,
                        evidence_member.revision,
                    ),
                ).fetchone()
                if row is None:
                    raise WorkspaceIntegrityError(
                        "committed provenance does not match closure"
                    )
            for disclosure_id in disclosure_ids:
                row = connection.execute(
                    "SELECT 1 FROM independence_disclosure WHERE disclosure_id = ? "
                    "AND evidence_id = ? AND evidence_revision = ?",
                    (
                        disclosure_id,
                        evidence_member.member_id,
                        evidence_member.revision,
                    ),
                ).fetchone()
                if row is None:
                    raise WorkspaceIntegrityError(
                        "committed independence disclosure does not match closure"
                    )

        deletion_directives, tombstones = _closure_security_records(
            connection, project_id=self.project_id,
            root_digest_version=int(metadata["root_digest_version"]),
            blob_sha256s=manifest.blob_sha256s,
            evidence_references=tuple(
                (member.member_id, int(member.revision))
                for member in manifest.members if member.kind == "evidence"
            ),
            journal_index=journal_index, auxiliary_specs=auxiliary_specs,
        )

        verify_closure_manifest(
            manifest,
            blobs=records,
            cas=cas,
            deletion_directives=tuple(deletion_directives),
            tombstones=tuple(tombstones),
        )
        return _issue_verified_evidence_bundle(
            project_id=self.project_id,
            root_identity=self.paths.root_identity,
            project_commit=int(metadata["current_project_commit"]),
            project_root_digest=str(metadata["current_root_digest"]),
            manifest=manifest,
            blobs=tuple(records[digest] for digest in sorted(records)),
        )

    def load_verified_closure_bundle(
        self,
        *,
        cas: EvidenceCAS,
        closure_id: str,
    ) -> VerifiedEvidenceClosureBundle:
        """Load one exact committed closure and reverify every physical Blob."""

        if not isinstance(cas, EvidenceCAS) or cas.root != self.paths.root:
            raise WorkspaceIntegrityError(
                "Evidence CAS is not bound to this workspace root"
            )
        closure_id = _require_text(closure_id, "closure_id")
        with self._connection(read_only=True) as connection:
            if not connection.in_transaction:
                connection.execute("BEGIN")
            self._reject_retired_observer_workspace(
                connection,
                operation="ordinary Evidence closure reads",
            )
            metadata = self._metadata(connection)
            if int(metadata["root_digest_version"]) == 6:
                self._verify_current_boundary(connection)
            return self._load_verified_closure_bundle_from_connection(
                connection,
                cas=cas,
                closure_id=closure_id,
                metadata=metadata,
            )

    def read_verified_evidence_revision(
        self,
        *,
        cas: EvidenceCAS,
        evidence_id: str,
        revision: int | None = None,
    ) -> VerifiedEvidenceRevision:
        """Read and physically reverify one current or historical Evidence revision."""

        if not isinstance(cas, EvidenceCAS) or cas.root != self.paths.root:
            raise WorkspaceIntegrityError(
                "Evidence CAS is not bound to this workspace root"
            )
        evidence_id = _require_text(evidence_id, "evidence_id")
        if revision is not None and (
            isinstance(revision, bool) or not isinstance(revision, int) or revision < 1
        ):
            raise ValueError("Evidence revision must be positive or omitted")
        with self._connection(read_only=True) as connection:
            self._reject_retired_observer_workspace(
                connection,
                operation="ordinary Evidence revision reads",
            )
            connection.execute("BEGIN")
            try:
                metadata = self._metadata(connection)
                if int(metadata["root_digest_version"]) == 6:
                    self._verify_current_boundary(connection)
                head = _validated_evidence_head_from_connection(connection, evidence_id)
                if head is None:
                    raise WorkspaceIntegrityError("Evidence head is absent")
                selected_revision = (
                    int(head["revision"]) if revision is None else revision
                )
                observed_project_commit = int(metadata["current_project_commit"])
                observed_root_digest = str(metadata["current_root_digest"])
                observed_canonical_authority_digest = str(
                    metadata["canonical_authority_digest"]
                )
                if (
                    is_direct_mission_generation(
                        int(metadata["schema_version"]),
                        int(metadata["root_digest_version"]),
                        str(metadata["operating_mode"]),
                    )
                    and selected_revision == int(head["revision"])
                ):
                    owner_commit = connection.execute(
                        "SELECT project_id, root_digest, canonical_authority_digest "
                        "FROM project_commit WHERE commit_no = ?",
                        (int(head["project_commit_no"]),),
                    ).fetchone()
                    if (
                        owner_commit is None
                        or str(owner_commit["project_id"]) != self.project_id
                        or re.fullmatch(
                            r"[0-9a-f]{64}", str(owner_commit["root_digest"])
                        )
                        is None
                        or re.fullmatch(
                            r"[0-9a-f]{64}",
                            str(owner_commit["canonical_authority_digest"]),
                        )
                        is None
                    ):
                        raise WorkspaceIntegrityError(
                            "Evidence head has no exact owner project state"
                        )
                    observed_project_commit = int(head["project_commit_no"])
                    observed_root_digest = str(owner_commit["root_digest"])
                    observed_canonical_authority_digest = str(
                        owner_commit["canonical_authority_digest"]
                    )
                row = connection.execute(
                    "SELECT * FROM evidence_item_revision WHERE evidence_id = ? "
                    "AND revision = ?",
                    (evidence_id, selected_revision),
                ).fetchone()
                if row is None:
                    raise WorkspaceIntegrityError("Evidence revision is absent")
                role_rows = list(
                    connection.execute(
                        "SELECT ordinal, role, blob_sha256 FROM evidence_blob "
                        "WHERE evidence_id = ? AND evidence_revision = ? "
                        "ORDER BY ordinal",
                        (evidence_id, selected_revision),
                    )
                )
                if [int(item["ordinal"]) for item in role_rows] != list(
                    range(len(role_rows))
                ):
                    raise WorkspaceIntegrityError(
                        "Evidence Blob order is not complete and contiguous"
                    )

                def json_value(column: str) -> Any:
                    return loads_strict_json(str(row[column]))

                payload = _evidence_revision_payload_from_values(
                    {
                        "evidence_id": evidence_id,
                        "revision": selected_revision,
                        "subtype": str(row["subtype"]),
                        "subject_json": json_value("subject_json"),
                        "exact_scope_json": json_value("exact_scope_json"),
                        "rigor": str(row["rigor"]),
                        "limitations_json": json_value("limitations_json"),
                        "non_inferences_json": json_value("non_inferences_json"),
                        "security_json": json_value("security_json"),
                        "retention_json": json_value("retention_json"),
                        "availability_state": str(row["availability_state"]),
                    },
                    [
                        (
                            int(item["ordinal"]),
                            str(item["role"]),
                            str(item["blob_sha256"]),
                        )
                        for item in role_rows
                    ],
                )
                payload_digest = canonical_payload(payload).sha256
                if (
                    payload_digest != str(row["payload_digest"])
                    or str(row["availability_state"]) != "verified_available"
                    or str(row["canonical_effect"]) != "none"
                ):
                    raise WorkspaceIntegrityError(
                        "Evidence revision payload or availability is stale"
                    )
                evidence = EvidenceItemRevision(
                    evidence_id=evidence_id,
                    revision=selected_revision,
                    subtype=str(payload["subtype"]),
                    subject=payload["subject"],
                    exact_scope=payload["exact_scope"],
                    rigor=str(payload["rigor"]),
                    limitations=tuple(str(item) for item in payload["limitations"]),
                    non_inferences=tuple(
                        str(item) for item in payload["non_inferences"]
                    ),
                    security_classification=str(payload["security_classification"]),
                    retention=str(payload["retention"]),
                    blob_roles=tuple(
                        (str(item[0]), str(item[1])) for item in payload["blob_roles"]
                    ),
                    availability_state=str(payload["availability_state"]),
                )
                own_closures: list[str] = []
                for closure_row in connection.execute(
                    "SELECT closure_id, contract_json FROM closure_manifest "
                    "WHERE json_extract(contract_json, '$.root.relation') = 'evidence' "
                    "AND json_extract(contract_json, '$.root.target_kind') = 'evidence' "
                    "AND json_extract(contract_json, '$.root.target_id') = ? "
                    "AND json_extract(contract_json, '$.root.target_revision') = ? "
                    "ORDER BY closure_id",
                    (evidence_id, selected_revision),
                ):
                    manifest = closure_manifest_from_payload(
                        loads_strict_json_object(str(closure_row["contract_json"]))
                    )
                    if (
                        manifest.closure_id != str(closure_row["closure_id"])
                        or manifest.root.relation != "evidence"
                        or manifest.root.target_kind != "evidence"
                        or manifest.root.target_id != evidence_id
                        or manifest.root.target_revision != selected_revision
                    ):
                        raise WorkspaceIntegrityError("selected closure differs from its exact Evidence root")
                    own_closures.append(str(closure_row["closure_id"]))

                closure: VerifiedEvidenceClosureBundle | None
                if evidence.subtype == "native_material":
                    if own_closures:
                        raise WorkspaceIntegrityError(
                            "native material Evidence must not carry a closure"
                        )
                    closure = None
                    records: dict[str, BlobRecord] = {}
                    for digest in {item[1] for item in evidence.blob_roles}:
                        blob_row = connection.execute(
                            "SELECT sha256, byte_length, media_type, encoding, "
                            "integrity_state, availability_state, logical_cas_path, "
                            "first_verified_at, last_verified_at, quarantine_state "
                            "FROM blob WHERE sha256 = ?",
                            (digest,),
                        ).fetchone()
                        if blob_row is None:
                            raise WorkspaceIntegrityError(
                                "native material Blob metadata is absent"
                            )
                        record = BlobRecord(
                            sha256=str(blob_row["sha256"]),
                            length=int(blob_row["byte_length"]),
                            media_type=str(blob_row["media_type"]),
                            encoding=(
                                str(blob_row["encoding"])
                                if blob_row["encoding"] is not None
                                else None
                            ),
                            logical_path=str(blob_row["logical_cas_path"]),
                            integrity_state=str(blob_row["integrity_state"]),
                            availability_state=str(blob_row["availability_state"]),
                            quarantine_state=str(blob_row["quarantine_state"]),
                            quarantine_reason=None,
                            first_verified_at=(
                                str(blob_row["first_verified_at"])
                                if blob_row["first_verified_at"] is not None
                                else ""
                            ),
                            last_verified_at=(
                                str(blob_row["last_verified_at"])
                                if blob_row["last_verified_at"] is not None
                                else ""
                            ),
                        )
                        if not record.ordinary_available:
                            raise WorkspaceIntegrityError(
                                "native material Blob is not verified available"
                            )
                        records[digest] = record
                else:
                    if len(own_closures) != 1:
                        raise WorkspaceIntegrityError(
                            "Evidence revision requires exactly one own-root closure"
                        )
                    closure = self._load_verified_closure_bundle_from_connection(
                        connection,
                        cas=cas,
                        closure_id=own_closures[0],
                        metadata=metadata,
                    )
                    records = dict(closure.blob_records)

                blob_bytes: list[tuple[str, str, bytes]] = []
                for role, digest in evidence.blob_roles:
                    record = records.get(digest)
                    if record is None:
                        raise WorkspaceIntegrityError(
                            "Evidence Blob metadata is absent"
                        )
                    try:
                        raw = cas.path_for_digest(digest).read_bytes()
                    except OSError as exc:
                        raise WorkspaceIntegrityError(
                            "Evidence CAS bytes are unreadable"
                        ) from exc
                    if (
                        len(raw) != record.length
                        or hashlib.sha256(raw).hexdigest() != digest
                    ):
                        raise WorkspaceIntegrityError(
                            "Evidence CAS bytes changed after persistence"
                        )
                    blob_bytes.append((role, digest, raw))
                provenance = tuple(
                    deep_freeze(
                        {
                            "provenance_id": str(item["provenance_id"]),
                            "evidence_id": evidence_id,
                            "evidence_revision": selected_revision,
                            "origin": loads_strict_json(str(item["origin_json"])),
                            "activity": loads_strict_json(str(item["activity_json"])),
                            "agent": loads_strict_json(str(item["agent_json"])),
                            "tool": loads_strict_json(str(item["tool_json"])),
                            "input": loads_strict_json(str(item["input_json"])),
                            "transformation": loads_strict_json(
                                str(item["transformation_json"])
                            ),
                            "custody": loads_strict_json(str(item["custody_json"])),
                        }
                    )
                    for item in connection.execute(
                        "SELECT * FROM provenance_event WHERE evidence_id = ? "
                        "AND evidence_revision = ? ORDER BY provenance_id",
                        (evidence_id, selected_revision),
                    )
                )
                disclosures = tuple(
                    deep_freeze(
                        {
                            "disclosure_id": str(item["disclosure_id"]),
                            "evidence_id": evidence_id,
                            "evidence_revision": selected_revision,
                            "model": loads_strict_json(str(item["model_json"])),
                            "exposure": loads_strict_json(str(item["exposure_json"])),
                            "method": loads_strict_json(str(item["method_json"])),
                            "sources": loads_strict_json(str(item["sources_json"])),
                            "implementation": loads_strict_json(
                                str(item["implementation_json"])
                            ),
                            "environment": loads_strict_json(
                                str(item["environment_json"])
                            ),
                            "correlation": loads_strict_json(
                                str(item["correlation_json"])
                            ),
                        }
                    )
                    for item in connection.execute(
                        "SELECT * FROM independence_disclosure WHERE "
                        "evidence_id = ? AND evidence_revision = ? "
                        "ORDER BY disclosure_id",
                        (evidence_id, selected_revision),
                    )
                )
                if evidence.subtype == "native_material" and (
                    provenance or disclosures
                ):
                    raise WorkspaceIntegrityError(
                        "native material Evidence contains synthetic assurance rows"
                    )
                value = _issue_verified_evidence_revision(
                    project_id=self.project_id,
                    root_identity=self.paths.root_identity,
                    project_commit=observed_project_commit,
                    project_root_digest=observed_root_digest,
                    canonical_authority_digest=(observed_canonical_authority_digest),
                    evidence=evidence,
                    payload_digest=payload_digest,
                    is_current_head=(
                        selected_revision == int(head["revision"])
                        and payload_digest == str(head["payload_digest"])
                    ),
                    closure=closure,
                    blob_bytes=tuple(blob_bytes),
                    provenance=provenance,
                    independence_disclosures=disclosures,
                )
            finally:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
        return value

    def _derive_evidence_read_handle(
        self,
        *,
        cas: EvidenceCAS,
        closure_id: str,
        evidence_id: str,
        evidence_revision: int,
        role: str,
        ordinal: int,
        authorization: Mapping[str, Any],
    ) -> tuple[VerifiedEvidenceReadHandle, BlobRecord]:
        """Derive one read authority solely from a committed store snapshot."""

        if not isinstance(cas, EvidenceCAS) or cas.root != self.paths.root:
            raise WorkspaceIntegrityError(
                "Evidence CAS is not bound to this workspace root"
            )
        _require_text(closure_id, "closure_id")
        _require_text(evidence_id, "evidence_id")
        _require_text(role, "role")
        if evidence_revision < 1 or ordinal < 0:
            raise ValueError(
                "Evidence revision must be positive and ordinal nonnegative"
            )

        with self._connection(read_only=True) as connection:
            if not connection.in_transaction:
                connection.execute("BEGIN")
            self._reject_retired_observer_workspace(
                connection,
                operation="ordinary Evidence reads",
            )
            metadata = self._metadata(connection)
            if int(metadata["root_digest_version"]) == 6:
                self._verify_current_boundary(connection)
            bundle = self._load_verified_closure_bundle_from_connection(
                connection,
                cas=cas,
                closure_id=closure_id,
                metadata=metadata,
            )
            manifest = bundle.manifest
            evidence_member = next(
                (
                    member
                    for member in manifest.members
                    if member.kind == "evidence"
                    and member.member_id == evidence_id
                    and member.revision == evidence_revision
                ),
                None,
            )
            if evidence_member is None:
                raise WorkspaceIntegrityError(
                    "closure does not bind the committed Evidence revision"
                )

            link = connection.execute(
                "SELECT role, blob_sha256 FROM evidence_blob "
                "WHERE evidence_id = ? AND evidence_revision = ? AND ordinal = ?",
                (evidence_id, evidence_revision, ordinal),
            ).fetchone()
            if link is None or str(link["role"]) != role:
                raise WorkspaceIntegrityError("requested Evidence blob role is absent")
            blob_sha256 = str(link["blob_sha256"])
            closure_blob_refs = {
                reference.target_id
                for reference in evidence_member.references
                if reference.relation == "blob" and reference.target_kind == "blob"
            }
            if blob_sha256 not in closure_blob_refs:
                raise WorkspaceIntegrityError(
                    "Evidence blob role is outside the frozen closure"
                )
            selected_record = bundle.blob_records[blob_sha256]
            handle_body = {
                "project_id": self.project_id,
                "root_identity": self.paths.root_identity,
                "project_commit": int(metadata["current_project_commit"]),
                "project_root_digest": str(metadata["current_root_digest"]),
                "closure_id": closure_id,
                "closure_manifest_sha256": manifest.manifest_sha256,
                "evidence_id": evidence_id,
                "evidence_revision": evidence_revision,
                "role": role,
                "ordinal": ordinal,
                "blob_sha256": blob_sha256,
                "canonical_effect": "none",
            }
            handle = _issue_verified_evidence_read_handle(
                **handle_body,
                authorization=authorization,
            )
            return handle, selected_record

    def issue_evidence_read_handle(
        self,
        *,
        cas: EvidenceCAS,
        closure_id: str,
        evidence_id: str,
        evidence_revision: int,
        role: str,
        ordinal: int = 0,
        authorization: Mapping[str, Any],
    ) -> VerifiedEvidenceReadHandle:
        """Issue a typed handle only for one fully committed verified closure."""

        handle, _record = self._derive_evidence_read_handle(
            cas=cas,
            closure_id=closure_id,
            evidence_id=evidence_id,
            evidence_revision=evidence_revision,
            role=role,
            ordinal=ordinal,
            authorization=authorization,
        )
        return handle

    def authorize_evidence_read(
        self,
        handle: VerifiedEvidenceReadHandle,
        *,
        cas: EvidenceCAS,
        authorization: Mapping[str, Any] | None = None,
    ) -> BlobRecord:
        """Revalidate a handle against the current committed snapshot."""

        if type(handle) is not VerifiedEvidenceReadHandle:
            raise TypeError("VerifiedEvidenceReadHandle is required")
        handle.verify_issued(authorization=authorization)
        derived, record = self._derive_evidence_read_handle(
            cas=cas,
            closure_id=handle.closure_id,
            evidence_id=handle.evidence_id,
            evidence_revision=handle.evidence_revision,
            role=handle.role,
            ordinal=handle.ordinal,
            authorization=authorization,
        )
        if derived != handle:
            raise StaleCommandError("Evidence read handle is stale or fabricated")
        return record

    def discover_evidence_orphans(self, cas: EvidenceCAS) -> tuple[EvidenceOrphan, ...]:
        """Inventory physical CAS objects absent from committed Blob metadata."""

        if not isinstance(cas, EvidenceCAS) or cas.root != self.paths.root:
            raise WorkspaceIntegrityError(
                "Evidence CAS is not bound to this workspace root"
            )
        with self._connection(read_only=True) as connection:
            self._reject_retired_observer_workspace(
                connection,
                operation="ordinary Evidence orphan discovery",
            )
            metadata = self._metadata(connection)
            referenced = tuple(
                str(row["sha256"])
                for row in connection.execute("SELECT sha256 FROM blob ORDER BY sha256")
            )
            return tuple(
                EvidenceOrphan(
                    sha256=digest,
                    byte_length=cas.inspect_unreferenced_object(digest),
                    logical_path=f"cas/sha256/{digest[:2]}/{digest[2:]}",
                    project_id=self.project_id,
                    root_identity=self.paths.root_identity,
                    observed_project_commit=int(metadata["current_project_commit"]),
                    observed_root_digest=str(metadata["current_root_digest"]),
                )
                for digest in cas.discover_orphans(referenced)
            )

    def plan_evidence_orphan_disposition(
        self,
        orphan: EvidenceOrphan,
        *,
        cas: EvidenceCAS,
        action: str,
        authorization_sha256: str | None = None,
    ) -> EvidenceOrphanDisposition:
        """Return a bound non-executing disposition; never delete or adopt here."""

        current = {item.sha256: item for item in self.discover_evidence_orphans(cas)}
        if current.get(orphan.sha256) != orphan:
            raise StaleCommandError(
                "Evidence orphan observation is stale or fabricated"
            )
        next_boundary = {
            "quarantine": "quarantine_command",
            "adopt": "writer_metadata_command",
            "authorized_removal": "external_security_deletion_command",
        }.get(action)
        if next_boundary is None:
            raise ValueError("unsupported orphan disposition")
        return EvidenceOrphanDisposition(
            orphan=orphan,
            action=action,
            authorization_sha256=authorization_sha256,
            next_boundary=next_boundary,
        )

    def verify_integrity(
        self,
        *,
        _connection_override: sqlite3.Connection | None = None,
        _backup_scope_override: _RecoveryBackupIntegrityScope | None = None,
        _historical_schema6_authority: object | None = None,
        _historical_schema7_authority: object | None = None,
        _historical_schema8_authority: object | None = None,
        _allow_sealed_delete: bool = False,
    ) -> WorkspaceIntegrityReport:
        """Verify the live store or one caller-owned immutable SQLite snapshot.

        The private override exists so online-backup reporting can be derived
        entirely from the copied image.  It never exposes a mutation route and
        does not relax the project, root, schema, or authority bindings.
        """

        historical_schema6 = (
            _historical_schema6_authority
            is _HISTORICAL_SCHEMA6_IMMUTABLE_SNAPSHOT_AUTHORITY
        )
        historical_schema7 = (
            _historical_schema7_authority
            is _HISTORICAL_SCHEMA7_IMMUTABLE_SNAPSHOT_AUTHORITY
        )
        historical_schema8 = (
            _historical_schema8_authority
            is _HISTORICAL_SCHEMA8_IMMUTABLE_SNAPSHOT_AUTHORITY
        )
        if _historical_schema6_authority is not None and not historical_schema6:
            raise WorkspaceIntegrityError(
                "historical schema6 integrity authority is invalid"
            )
        if _historical_schema7_authority is not None and not historical_schema7:
            raise WorkspaceIntegrityError(
                "historical schema7 integrity authority is invalid"
            )
        if _historical_schema8_authority is not None and not historical_schema8:
            raise WorkspaceIntegrityError(
                "historical schema8 integrity authority is invalid"
            )
        if sum((historical_schema6, historical_schema7, historical_schema8)) > 1:
            raise WorkspaceIntegrityError(
                "historical schema authority cannot name two generations"
            )
        scoped_backup = _backup_scope_override is not None
        if scoped_backup:
            if type(_backup_scope_override) is not _RecoveryBackupIntegrityScope:
                raise WorkspaceIntegrityError(
                    "immutable backup integrity requires an exact issued scope"
                )
            try:
                _backup_scope_override.verify_issued()
            except (TypeError, ValueError) as exc:
                raise WorkspaceIntegrityError(
                    "immutable backup integrity scope was not issued"
                ) from exc
        if scoped_backup:
            assert _backup_scope_override is not None
            inventory_digests = tuple(
                item.sha256 for item in _backup_scope_override.inventory
            )
            if (
                inventory_digests != tuple(sorted(set(inventory_digests)))
                or not set(_backup_scope_override.closure.blob_sha256s).issubset(
                    inventory_digests
                )
                or (
                    _backup_scope_override.portable_materialization
                    and (
                        _backup_scope_override.database
                        != self.paths.database.resolve(strict=True)
                        or _backup_scope_override.cas_root
                        != self.paths.root.resolve(strict=True)
                    )
                )
                or (
                    not _backup_scope_override.portable_materialization
                    and (
                        _backup_scope_override.database
                        == self.paths.database.resolve(strict=False)
                        or _backup_scope_override.cas_root
                        == self.paths.root.resolve(strict=True)
                    )
                )
            ):
                raise WorkspaceIntegrityError(
                    "immutable backup scope differs from its database, CAS, or closure"
                )
        if (historical_schema6 or historical_schema7 or historical_schema8) and (
            _connection_override is None or not scoped_backup
        ):
            raise WorkspaceIntegrityError(
                "historical schema integrity requires immutable database and CAS overrides"
            )
        if scoped_backup and _connection_override is None:
            raise WorkspaceIntegrityError(
                "immutable backup scope requires a caller-owned immutable connection"
            )
        if scoped_backup and not _allow_sealed_delete:
            raise WorkspaceIntegrityError(
                "immutable backup integrity requires a sealed read-only connection"
            )

        scoped_database_identity: tuple[str, int] | None = None
        scoped_tree_digest: str | None = None
        audit_index_token = None
        try:
            connection_context = (
                self._connection(read_only=True)
                if _connection_override is None
                else nullcontext(_connection_override)
            )
            with connection_context as connection:
                if scoped_backup:
                    assert _backup_scope_override is not None
                    if connection.in_transaction:
                        raise WorkspaceIntegrityError(
                            "immutable backup integrity forbids an active transaction"
                        )
                    attached = tuple(connection.execute("PRAGMA database_list"))
                    if len(attached) != 1 or str(attached[0][1]) != "main":
                        raise WorkspaceIntegrityError(
                            "immutable backup integrity forbids attached databases"
                        )
                    try:
                        main_database = Path(str(attached[0][2])).resolve(strict=True)
                    except (OSError, ValueError) as exc:
                        raise WorkspaceIntegrityError(
                            "immutable backup integrity cannot resolve its main database"
                        ) from exc
                    if main_database != _backup_scope_override.database:
                        raise WorkspaceIntegrityError(
                            "immutable backup integrity scope names another database"
                        )
                    scoped_database_identity = _recovery_scope_file_identity(
                        main_database
                    )
                    scoped_tree_digest = _recovery_scope_tree_digest(
                        database=main_database,
                        cas_root=_backup_scope_override.cas_root,
                        inventory=_backup_scope_override.inventory,
                    )
                    if (
                        scoped_database_identity
                        != (
                            _backup_scope_override.database_sha256,
                            _backup_scope_override.database_length,
                        )
                        or scoped_tree_digest
                        != _backup_scope_override.snapshot_tree_sha256
                    ):
                        raise WorkspaceIntegrityError(
                            "immutable backup scope changed after issuance"
                        )
                    if int(
                        connection.execute(
                            "SELECT COUNT(*) FROM sqlite_temp_master"
                        ).fetchone()[0]
                    ):
                        raise WorkspaceIntegrityError(
                            "immutable backup integrity forbids temporary schema shadows"
                        )
                if historical_schema6:
                    schema = _verify_historical_schema6_snapshot(connection)
                elif historical_schema7:
                    schema = _verify_historical_schema7_snapshot(connection)
                elif historical_schema8:
                    schema = _verify_historical_schema8_snapshot(connection)
                else:
                    observed_schema_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
                    schema = verify_schema(
                        connection,
                        schema_version=9 if observed_schema_version == 9 else SCHEMA_VERSION,
                        allow_sealed_delete=_allow_sealed_delete,
                    )
                if _connection_override is None and not connection.in_transaction:
                    connection.execute("BEGIN")
                metadata = self._metadata(connection)
                historical_schema9 = schema.schema_version == 9
                if str(metadata["project_id"]) != self.project_id:
                    raise WorkspaceIntegrityError("workspace project identity changed")
                expected_root_identity = (
                    _backup_scope_override.source_root_identity
                    if scoped_backup
                    else self.paths.root_identity
                )
                if str(metadata["root_identity"]) != expected_root_identity:
                    raise WorkspaceIntegrityError("workspace root identity changed")
                authority_json = str(metadata["canonical_authority_json"])
                if historical_schema6 or historical_schema7 or historical_schema8:
                    loads_strict_json_object(authority_json)
                else:
                    _validated_current_canonical_authority_json(authority_json)
                if (
                    _digest(authority_json.encode("utf-8"))
                    != metadata["canonical_authority_digest"]
                ):
                    raise WorkspaceIntegrityError(
                        "canonical authority binding digest mismatch"
                    )
                expected_application_version = (
                    LEGACY_MISSION_RUNTIME_APPLICATION_VERSION
                    if historical_schema6 or historical_schema7 or historical_schema8
                    else APPLICATION_VERSION
                )
                if metadata["application_version"] != expected_application_version:
                    raise WorkspaceIntegrityError(
                        "workspace application version mismatch"
                    )
                expected_schema_version = (
                    6
                    if historical_schema6
                    else 7
                    if historical_schema7
                    else 8
                    if historical_schema8
                    else 9
                    if historical_schema9
                    else SCHEMA_VERSION
                )
                if int(metadata["schema_version"]) != expected_schema_version:
                    raise WorkspaceIntegrityError(
                        "workspace metadata schema version mismatch"
                    )

                operating_mode = str(metadata["operating_mode"])
                root_digest_version = int(metadata["root_digest_version"])
                allowed_mode_pairs = (
                    (
                        {("mission_runtime", 3)}
                        if historical_schema6
                        else {("mission_runtime", 4)}
                    )
                    if historical_schema6 or historical_schema7 or historical_schema8
                    else {
                        ("inactive_foundation", 1),
                        ("pre_cutover_observer", 2),
                        ("mission_runtime", 5 if historical_schema9 else 6),
                    }
                )
                if (operating_mode, root_digest_version) not in allowed_mode_pairs:
                    raise WorkspaceIntegrityError(
                        "workspace operating mode and root-digest version disagree"
                    )
                if (
                    historical_schema6 or historical_schema7 or historical_schema8
                ) and (
                    str(metadata["lifecycle"]) not in {"offline", "quiesced"}
                    or metadata["current_writer_epoch"] is not None
                ):
                    raise WorkspaceIntegrityError(
                        "historical recovery snapshot is not quiesced"
                    )
                journal_index = _validated_journal_index(connection, project_id=self.project_id)
                audit_index_token = _ACTIVE_AUDIT_JOURNAL_INDEX.set(journal_index)
                validated_journals = journal_index.journals
                integrity_auxiliary_specs = (
                    _ROOT3_AUXILIARY_SPECS
                    if historical_schema6
                    else _ROOT4_AUXILIARY_SPECS
                    if historical_schema7 or historical_schema8
                    else _ROOT6_AUXILIARY_SPECS
                    if root_digest_version == 6
                    else _ROOT5_AUXILIARY_SPECS
                    if root_digest_version == 5
                    else _ROOT4_AUXILIARY_SPECS
                )
                if root_digest_version in {5, 6}:
                    try:
                        _validate_successor_lifecycle_storage(connection)
                    except WorkspaceIntegrityError:
                        raise
                    except (KeyError, StaleCommandError, TypeError, ValueError) as exc:
                        raise WorkspaceIntegrityError(
                            "successor lifecycle/checkpoint cross-integrity is invalid"
                        ) from exc
                integrity_cas = (
                    EvidenceCAS(self.paths)
                    if not scoped_backup
                    else EvidenceCAS(
                        WorkspacePaths.from_root(_backup_scope_override.cas_root)
                    )
                )
                physical_closure_ids: frozenset[str] | None = None
                if scoped_backup:
                    assert _backup_scope_override is not None
                    physical_closure_ids = frozenset(
                        {_backup_scope_override.closure.closure_id}
                    )
                    try:
                        for expected_record in _backup_scope_override.inventory:
                            blob_row = connection.execute(
                                "SELECT * FROM blob WHERE sha256 = ?",
                                (expected_record.sha256,),
                            ).fetchone()
                            if blob_row is None:
                                raise WorkspaceIntegrityError(
                                    "backup-scoped Blob metadata is absent"
                                )
                            record = BlobRecord(
                                sha256=str(blob_row["sha256"]),
                                length=int(blob_row["byte_length"]),
                                media_type=str(blob_row["media_type"]),
                                encoding=(
                                    str(blob_row["encoding"])
                                    if blob_row["encoding"] is not None
                                    else None
                                ),
                                logical_path=str(blob_row["logical_cas_path"]),
                                integrity_state=str(blob_row["integrity_state"]),
                                availability_state=str(blob_row["availability_state"]),
                                quarantine_state=str(blob_row["quarantine_state"]),
                                quarantine_reason=(
                                    str(blob_row["quarantine_reason"])
                                    if "quarantine_reason" in blob_row.keys()
                                    and blob_row["quarantine_reason"] is not None
                                    else None
                                ),
                                first_verified_at=(
                                    str(blob_row["first_verified_at"])
                                    if blob_row["first_verified_at"] is not None
                                    else ""
                                ),
                                last_verified_at=(
                                    str(blob_row["last_verified_at"])
                                    if blob_row["last_verified_at"] is not None
                                    else ""
                                ),
                            )
                            if (
                                record.integrity_state != "verified"
                                or record.availability_state != "verified_available"
                                or record != expected_record
                            ):
                                raise WorkspaceIntegrityError(
                                    "backup-scoped Blob metadata is inconsistent"
                                )
                            integrity_cas.verify_record(record)
                    except EvidenceStoreError as exc:
                        raise WorkspaceIntegrityError(
                            "immutable backup CAS differs from scoped Blob metadata"
                        ) from exc
                    verified_scope = self._load_verified_closure_bundle_from_connection(
                        connection,
                        cas=integrity_cas,
                        closure_id=_backup_scope_override.closure.closure_id,
                        metadata=metadata,
                        auxiliary_specs=integrity_auxiliary_specs,
                        journal_index=journal_index,
                    )
                    if verified_scope.manifest != _backup_scope_override.closure:
                        raise WorkspaceIntegrityError(
                            "immutable backup closure differs from persisted scope"
                        )
                    for closure_row in connection.execute(
                        "SELECT closure_id FROM closure_manifest ORDER BY closure_id"
                    ):
                        if (
                            str(closure_row["closure_id"])
                            == _backup_scope_override.closure.closure_id
                        ):
                            continue
                        _validated_persisted_closure_authority_at_write(
                            connection,
                            closure_id=str(closure_row["closure_id"]),
                            auxiliary_specs=integrity_auxiliary_specs,
                            journal_index=journal_index,
                        )
                if root_digest_version in {1, 2, 3, 4}:
                    activation_records = tuple(
                        connection.execute(
                            "SELECT * FROM card11_activation_record "
                            "ORDER BY operation_id, record_kind"
                        )
                    )
                    activation_operations: set[str] = set()
                    activation_kinds: list[str] = []
                    for row in activation_records:
                        values = {
                            "operation_id": row["operation_id"],
                            "record_kind": row["record_kind"],
                            "payload_json": row["payload_json"],
                            "payload_digest": row["payload_digest"],
                            "created_at": row["created_at"],
                        }
                        payload_document = loads_strict_json_object(
                            str(row["payload_json"])
                        )
                        payload = canonical_payload(payload_document)
                        if (
                            payload.text != str(row["payload_json"])
                            or payload.sha256 != str(row["payload_digest"])
                            or _row_digest("card11_activation_record", values)
                            != str(row["row_digest"])
                            or str(payload_document.get("operation_id"))
                            != str(row["operation_id"])
                        ):
                            raise WorkspaceIntegrityError(
                                "Card11 activation record integrity mismatch"
                            )
                        activation_operations.add(str(row["operation_id"]))
                        activation_kinds.append(str(row["record_kind"]))
                    capability_rows = tuple(
                        connection.execute(
                            "SELECT * FROM card11_capability_consumption "
                            "ORDER BY consumed_at, nonce"
                        )
                    )
                    for row in capability_rows:
                        values = {
                            "nonce": row["nonce"],
                            "operation_id": row["operation_id"],
                            "capability_kind": row["capability_kind"],
                            "capability_digest": row["capability_digest"],
                            "command_id": row["command_id"],
                            "writer_epoch": row["writer_epoch"],
                            "consumed_at": row["consumed_at"],
                        }
                        if _row_digest("card11_capability_consumption", values) != str(
                            row["row_digest"]
                        ):
                            raise WorkspaceIntegrityError(
                                "Card11 capability-consumption integrity mismatch"
                            )
                        activation_operations.add(str(row["operation_id"]))
                    if operating_mode in {"inactive_foundation", "mission_runtime"}:
                        if activation_records or capability_rows:
                            raise WorkspaceIntegrityError(
                                "ordinary workspace contains Card11 lifecycle state"
                            )
                    else:
                        if (
                            len(activation_operations) != 1
                            or activation_kinds.count("genesis") != 1
                            or activation_kinds.count("source_quiesced") > 1
                            or activation_kinds.count("failed") > 1
                            or (
                                "source_quiesced" in activation_kinds
                                and "failed" in activation_kinds
                            )
                            or sum(
                                1
                                for row in capability_rows
                                if str(row["capability_kind"]) == "provisioning"
                            )
                            != 1
                        ):
                            raise WorkspaceIntegrityError(
                                "Card11 lifecycle chain is incomplete or ambiguous"
                            )
                        binding_count = int(
                            connection.execute(
                                "SELECT COUNT(*) FROM card11_activation_binding"
                            ).fetchone()[0]
                        )
                        observation_count = int(
                            connection.execute(
                                "SELECT COUNT(*) FROM card11_campaign_observation"
                            ).fetchone()[0]
                        )
                        writer_high_watermark = int(
                            connection.execute(
                                "SELECT COALESCE(MAX(epoch), 0) FROM writer_epoch"
                            ).fetchone()[0]
                        )
                        if (
                            binding_count not in {0, 1}
                            or observation_count != binding_count
                            or writer_high_watermark > 1
                            or int(metadata["current_project_commit"]) > 1
                        ):
                            raise WorkspaceIntegrityError(
                                "Card11 exceeds its one-observation or one-writer ceiling"
                            )
                        if str(metadata["lifecycle"]) == "quiesced" and (
                            "source_quiesced" not in activation_kinds
                            or binding_count != 1
                            or metadata["current_writer_epoch"] is not None
                        ):
                            raise WorkspaceIntegrityError(
                                "quiesced Card11 workspace lacks its complete source chain"
                            )

                current_epoch = (
                    int(metadata["current_writer_epoch"])
                    if metadata["current_writer_epoch"] is not None
                    else None
                )
                _validated_writer_epoch_chain(
                    connection,
                    project_id=self.project_id,
                    current_writer_epoch=current_epoch,
                )

                if root_digest_version in {1, 2, 3, 4}:
                    mission_snapshots = tuple(
                        connection.execute(
                            "SELECT * FROM mission_bundle_snapshot "
                            "ORDER BY project_commit_no"
                        )
                    )
                    for row in mission_snapshots:
                        bundle_json = str(row["bundle_json"])
                        bundle_document = loads_strict_json_object(bundle_json)
                        bundle_payload = canonical_payload(bundle_document)
                        if (
                            bundle_payload.text != bundle_json
                            or bundle_payload.sha256 != str(row["bundle_digest"])
                        ):
                            raise WorkspaceIntegrityError(
                                "Mission snapshot payload digest mismatch"
                            )
                        if (
                            not isinstance(bundle_document.get("missions"), list)
                            or not isinstance(bundle_document.get("sessions"), list)
                            or not isinstance(bundle_document.get("reservations"), list)
                        ):
                            raise WorkspaceIntegrityError(
                                "historical Mission snapshot has no aggregate topology"
                            )
                        snapshot_values = {
                            column: row[column]
                            for column in _MISSION_SNAPSHOT_DIGEST_COLUMNS
                        }
                        if _row_digest("mission_bundle_snapshot", snapshot_values) != str(
                            row["row_digest"]
                        ):
                            raise WorkspaceIntegrityError(
                                "Mission snapshot full-row digest mismatch"
                            )
                        if str(row["project_id"]) != self.project_id:
                            raise WorkspaceIntegrityError(
                                "Mission snapshot belongs to another project"
                            )
                    if root_digest_version in {1, 2, 3, 4}:
                        current_reservations = _stored_reservation_state_projection(
                            connection
                        )
                        if mission_snapshots:
                            current_document = loads_strict_json_object(
                                str(mission_snapshots[-1]["bundle_json"])
                            )
                            expected_reservations = _mission_reservation_projection_with_current_store_settlements(
                                connection,
                                current_document,
                            )
                            if (
                                canonical_payload(current_reservations).sha256
                                != canonical_payload(expected_reservations).sha256
                            ):
                                raise WorkspaceIntegrityError(
                                    "durable Reservations do not match the current Mission snapshot"
                                )
                        elif current_reservations:
                            raise WorkspaceIntegrityError(
                                "durable Reservations exist without a Mission snapshot"
                            )
                if operating_mode == "mission_runtime":
                    for candidate_row in connection.execute(
                        "SELECT payload_json, payload_digest "
                        "FROM candidate_revision "
                        "ORDER BY object_id, revision"
                    ):
                        candidate = loads_strict_json_object(
                            str(candidate_row["payload_json"])
                        )
                        if canonical_payload(candidate).sha256 != str(
                            candidate_row["payload_digest"]
                        ):
                            raise WorkspaceIntegrityError(
                                "Candidate revision payload digest mismatch"
                            )
                        _validate_durable_candidate_document(
                            self,
                            connection,
                            candidate=candidate,
                            require_open_a1=False,
                            cas=integrity_cas,
                            auxiliary_specs=integrity_auxiliary_specs,
                            journal_index=journal_index,
                            physical_closure_ids=physical_closure_ids,
                        )

                revision_count = 0
                revision_rows: dict[tuple[IdentityKind, str, int], sqlite3.Row] = {}
                for kind, (revision_table, head_table) in _REVISION_TABLES.items():
                    rows = tuple(
                        connection.execute(
                            f"SELECT * FROM {revision_table} ORDER BY object_id, revision"
                        )
                    )
                    revision_count += len(rows)
                    previous_by_object: dict[str, int | None] = {}
                    for row in rows:
                        if (
                            _digest(str(row["payload_json"]).encode("utf-8"))
                            != row["payload_digest"]
                        ):
                            raise WorkspaceIntegrityError(
                                f"{kind.value} revision payload digest mismatch"
                            )
                        loads_strict_json_object(str(row["payload_json"]))
                        loads_strict_json_object(str(row["authorization_json"]))
                        loads_strict_json_object(str(row["terminal_history_json"]))
                        revision_values = {
                            column: row[column] for column in _REVISION_DIGEST_COLUMNS
                        }
                        if (
                            _row_digest(revision_table, revision_values)
                            != row["row_digest"]
                        ):
                            raise WorkspaceIntegrityError(
                                f"{kind.value} revision full-row digest mismatch"
                            )
                        object_id = str(row["object_id"])
                        expected_predecessor = previous_by_object.get(object_id)
                        if row["predecessor_revision"] != expected_predecessor:
                            raise WorkspaceIntegrityError(
                                f"{kind.value} revision predecessor chain mismatch"
                            )
                        expected_revision = (
                            1
                            if expected_predecessor is None
                            else expected_predecessor + 1
                        )
                        if int(row["revision"]) != expected_revision:
                            raise WorkspaceIntegrityError(
                                f"{kind.value} revision sequence is not contiguous"
                            )
                        previous_by_object[object_id] = int(row["revision"])
                        revision_rows[(kind, object_id, int(row["revision"]))] = row
                    for row in connection.execute(
                        f"SELECT h.object_id, h.revision, h.payload_digest, r.payload_digest AS actual "
                        f"FROM {head_table} h JOIN {revision_table} r "
                        "ON r.object_id = h.object_id AND r.revision = h.revision"
                    ):
                        if row["payload_digest"] != row["actual"]:
                            raise WorkspaceIntegrityError(
                                f"{kind.value} head digest mismatch"
                            )

                expected_root = self._head_root_digest(
                    connection,
                    canonical_authority_digest=str(
                        metadata["canonical_authority_digest"]
                    ),
                )
                if expected_root != metadata["current_root_digest"]:
                    raise WorkspaceIntegrityError("current head root digest mismatch")
                commit = connection.execute(
                    "SELECT * FROM project_commit WHERE commit_no = ?",
                    (metadata["current_project_commit"],),
                ).fetchone()
                if commit is None or commit["root_digest"] != expected_root:
                    raise WorkspaceIntegrityError(
                        "current project commit is missing or mismatched"
                    )

                root5_cutover_project_commit = (
                    _root5_auxiliary_cutover_project_commit(validated_journals)
                    if root_digest_version in {5, 6}
                    else None
                )
                root_transition_rows: tuple[sqlite3.Row, ...] = ()
                schema7_execution_rows: tuple[sqlite3.Row, ...] = ()
                schema8_execution_rows: tuple[sqlite3.Row, ...] = ()
                if not historical_schema6:
                    root_transition_rows = tuple(
                        connection.execute(
                            "SELECT migration_execution_id, migration_attempt_id "
                            "FROM workspace_root_contract_transition WHERE target_schema_version = 7"
                        )
                    )
                    schema7_execution_rows = tuple(
                        connection.execute(
                            "SELECT execution_id, attempt_id FROM migration_execution "
                            "WHERE target_schema_version = 7"
                        )
                    )
                    schema8_execution_rows = tuple(
                        connection.execute(
                            "SELECT execution_id, attempt_id FROM migration_execution "
                            "WHERE target_schema_version = 8"
                        )
                    )
                if root_transition_rows or schema7_execution_rows:
                    if (
                        operating_mode != "mission_runtime"
                        or root_digest_version not in {4, 5, 6}
                        or len(root_transition_rows) != 1
                        or len(schema7_execution_rows) != 1
                        or tuple(root_transition_rows[0])
                        != tuple(schema7_execution_rows[0])
                    ):
                        raise WorkspaceIntegrityError(
                            "schema7/root4 migration transition is absent, extra, or unlinked"
                        )
                    _validated_schema_v7_root_transition(connection, validated_journals=validated_journals)
                if schema8_execution_rows:
                    if (
                        operating_mode != "mission_runtime"
                        or root_digest_version not in {4, 5, 6}
                        or len(schema8_execution_rows) != 1
                    ):
                        raise WorkspaceIntegrityError(
                            "schema8/root4 refresh is absent or ambiguous"
                        )
                    _validated_schema_v8_root_refresh(connection, validated_journals=validated_journals)
                root6_start = 0
                root6_schema_contract = None
                if root_digest_version == 6:
                    root6_rows = tuple(connection.execute(
                        "SELECT * FROM workspace_root_contract_transition WHERE target_schema_version = 10"
                    ))
                    root6_executions = tuple(connection.execute(
                        "SELECT execution_id, attempt_id FROM migration_execution WHERE target_schema_version = 10"
                    ))
                    if root6_rows or root6_executions:
                        if len(root6_rows) != 1 or len(root6_executions) != 1 or (
                            root6_rows[0]["migration_execution_id"], root6_rows[0]["migration_attempt_id"]
                        ) != tuple(root6_executions[0]):
                            raise WorkspaceIntegrityError("schema10/root6 migration transition is absent, extra, or unlinked")
                        transition = _validated_schema_v10_root_transition(
                            connection, validated_journals=validated_journals
                        )
                        root6_start = transition.project_commit_no
                    root6_schema_contract = {
                        "schema_version": 10,
                        "migration_set_digest": _applied_migration_set_digest(connection),
                        "schema_object_digest": schema_object_digest(connection),
                    }
                    recovery_facts = _direct_recovery_facts_from_connection(
                        connection, project_id=self.project_id,
                        cut_project_commit=None, journal_index=journal_index,
                    )
                    _validate_root6_retained_auxiliary_rows(
                        connection, journal_index=journal_index,
                        recovery_facts=recovery_facts,
                        source_commit_no=None if root6_start == 0 else root6_start - 1,
                        root5_cutover_project_commit=root5_cutover_project_commit,
                    )
                validated_admission_transactions = (
                    _validated_historical_admission_transactions(
                        connection,
                        validated_journals=validated_journals,
                    )
                    if root_digest_version in {1, 2, 3, 4}
                    else {}
                )
                journal_count = len(validated_journals)
                evidence_replayed: dict[str, tuple[int, str]] = {}
                for validated_journal in validated_journals:
                    row = validated_journal.row
                    if (
                        root_digest_version == 6
                        and int(row["project_commit_no"]) >= root6_start
                        and validated_journal.changed_head_rows is None
                    ):
                        raise WorkspaceIntegrityError("root6 transition lacks typed-row digest bindings")
                    for binding in validated_journal.changed_head_rows or ():
                        reference = _parse_journal_revision_reference(binding["reference"])
                        persisted = revision_rows.get((
                            reference.object_id.kind, reference.object_id.value, reference.revision,
                        ))
                        if persisted is None or (
                            str(persisted["payload_digest"]) != binding["payload_digest"]
                            or str(persisted["row_digest"]) != binding["row_digest"]
                        ):
                            raise WorkspaceIntegrityError("journaled typed revision digest binding mismatch")
                    journal_auxiliary_specs = _auxiliary_specs_for_journal(
                        validated_journal,
                        current_root_digest_version=root_digest_version,
                        current_specs=integrity_auxiliary_specs,
                        root5_cutover_project_commit=root5_cutover_project_commit,
                    )
                    auxiliary_references = list(validated_journal.auxiliary_writes)
                    for reference in auxiliary_references:
                        table = AuxiliaryTable(str(reference["table"]))
                        if table not in journal_auxiliary_specs:
                            if str(row["command_kind"]) in _SUCCESSOR_STORAGE_COMMAND_KINDS:
                                raise WorkspaceIntegrityError(
                                    "direct successor command cites a retired auxiliary table"
                                )
                            continue
                        spec = journal_auxiliary_specs[table]
                        primary_key = reference["primary_key"]
                        if table is AuxiliaryTable.ADMISSION_CANONICAL_TRANSACTION:
                            continue
                        persisted_columns = spec.columns + (
                            ("row_digest",) if spec.stored_row_digest else ()
                        )
                        columns_sql = ", ".join(persisted_columns)
                        if table is AuxiliaryTable.CAPTURE_SCOPE_ANNOTATION_HEAD:
                            stored = _annotation_head_at_journal(
                                connection, journal_index=journal_index, journal=validated_journal,
                                annotation_id=str(primary_key["annotation_id"]),
                            )
                        elif table is AuxiliaryTable.RESERVATION:
                            stored = connection.execute(
                                f"SELECT {columns_sql} FROM reservation_revision "
                                "WHERE reservation_id = ? AND project_commit_no = ?",
                                (
                                    primary_key["reservation_id"],
                                    int(reference["history_project_commit"]),
                                ),
                            ).fetchone()
                        else:
                            where_sql = " AND ".join(
                                f"{column} = ?" for column in spec.primary_key
                            )
                            stored = connection.execute(
                                f"SELECT {columns_sql} FROM {table.value} WHERE {where_sql}",
                                tuple(
                                    primary_key[column] for column in spec.primary_key
                                ),
                            ).fetchone()
                        if stored is None:
                            raise WorkspaceIntegrityError(
                                "journaled auxiliary row is missing"
                            )
                        actual_row_digest = _digest(
                            canonical_json_bytes(
                                {
                                    "table": table.value,
                                    "values": {
                                        column: stored[column]
                                        for column in spec.columns
                                    },
                                }
                            )
                        )
                        if actual_row_digest != reference["row_digest"]:
                            raise WorkspaceIntegrityError(
                                "journaled auxiliary row digest mismatch"
                            )
                        if (
                            spec.stored_row_digest
                            and str(stored["row_digest"]) != actual_row_digest
                        ):
                            raise WorkspaceIntegrityError(
                                "stored auxiliary row digest mismatch"
                            )
                    advances = list(validated_journal.evidence_head_advances)
                    for advance in advances:
                        evidence_id = str(advance["evidence_id"])
                        expected = evidence_replayed.get(evidence_id)
                        declared_expected = (
                            (
                                int(advance["expected_revision"]),
                                str(advance["expected_payload_digest"]),
                            )
                            if advance["expected_revision"] is not None
                            else None
                        )
                        if expected != declared_expected:
                            raise WorkspaceIntegrityError(
                                "Evidence-head historical expectation mismatch"
                            )
                        target = (
                            int(advance["target_revision"]),
                            str(advance["target_payload_digest"]),
                        )
                        if target[0] != (1 if expected is None else expected[0] + 1):
                            raise WorkspaceIntegrityError(
                                "Evidence-head historical sequence is not contiguous"
                            )
                        target_row = connection.execute(
                            "SELECT payload_digest FROM evidence_item_revision "
                            "WHERE evidence_id = ? AND revision = ?",
                            (evidence_id, target[0]),
                        ).fetchone()
                        if (
                            target_row is None
                            or str(target_row["payload_digest"]) != target[1]
                        ):
                            raise WorkspaceIntegrityError(
                                "Evidence-head target revision is missing or mismatched"
                            )
                        evidence_replayed[evidence_id] = target
                transition_head = (
                    None
                    if not validated_journals
                    else str(validated_journals[-1].row["digest_sha256"])
                )
                if commit["transition_head_digest"] != transition_head:
                    raise WorkspaceIntegrityError(
                        "current commit transition binding mismatch"
                    )
                actual_evidence_heads = {
                    str(row["evidence_id"]): (
                        int(row["revision"]),
                        str(row["payload_digest"]),
                    )
                    for row in connection.execute(
                        "SELECT evidence_id, revision, payload_digest FROM evidence_item_head"
                    )
                }
                if actual_evidence_heads != evidence_replayed:
                    raise WorkspaceIntegrityError(
                        "Evidence heads do not equal their journaled advancement history"
                    )

                command_count = 0
                for row in journal_index.results.values():
                    command_count += 1
                    if (
                        _digest(str(row["result_json"]).encode("utf-8"))
                        != row["result_digest"]
                    ):
                        raise WorkspaceIntegrityError(
                            "command replay result digest mismatch"
                        )
                    journal_item = journal_index.journals_by_command.get(str(row["command_id"]))
                    journal = None if journal_item is None else journal_item.row
                    if journal is None or (
                        journal["request_digest"] != row["request_digest"]
                        or int(journal["writer_epoch"]) != int(row["writer_epoch"])
                        or int(journal["project_commit_no"])
                        != int(row["project_commit_no"])
                    ):
                        raise WorkspaceIntegrityError(
                            "command result is not bound to its transition"
                        )
                    result_object = loads_strict_json_object(str(row["result_json"]))
                    transition_result_fields = _command_result_transition_fields(journal_item)
                    if (
                        canonical_json_bytes(result_object).decode("utf-8") != str(row["result_json"])
                        or set(result_object) != {
                            "result", "project_commit", "root_digest", "transition_digest",
                            *transition_result_fields,
                        }
                        or row["actor"] != journal["actor"]
                        or row["created_at"] != journal["created_at"]
                        or any(result_object.get(key) != value for key, value in transition_result_fields.items())
                    ):
                        raise WorkspaceIntegrityError("command result envelope differs from its exact transition")
                    bound_commit = journal_index.commits.get(int(row["project_commit_no"]))
                    if bound_commit is None or (
                        result_object.get("project_commit")
                        != int(row["project_commit_no"])
                        or result_object.get("root_digest")
                        != bound_commit["root_digest"]
                        or result_object.get("transition_digest")
                        != bound_commit["transition_head_digest"]
                        or bound_commit["command_id"] != row["command_id"]
                        or bound_commit["created_by"] != row["actor"]
                        or bound_commit["created_at"] != row["created_at"]
                    ):
                        raise WorkspaceIntegrityError(
                            "command result does not match its historical project commit"
                        )

                commits = tuple(journal_index.commits.values())
                current_commit_no = int(metadata["current_project_commit"])
                if len(commits) != current_commit_no + 1:
                    raise WorkspaceIntegrityError(
                        "project commit history is not contiguous"
                    )
                authority_at_commit: str | None = None
                validated_journals_by_digest = {
                    str(item.row["digest_sha256"]): item for item in validated_journals
                }
                for expected_no, historical_commit in enumerate(commits):
                    if int(historical_commit["commit_no"]) != expected_no:
                        raise WorkspaceIntegrityError(
                            "project commit numbering has a gap"
                        )
                    historical_authority = str(
                        historical_commit["canonical_authority_digest"]
                    )
                    if (
                        historical_commit["project_id"] != self.project_id
                        or re.fullmatch(r"[0-9a-f]{64}", historical_authority) is None
                    ):
                        raise WorkspaceIntegrityError(
                            "project commit authority binding mismatch"
                        )
                    if root_digest_version == 6 and expected_no >= root6_start:
                        predecessor_commit = journal_index.commits.get(expected_no - 1)
                        historical_root = _root6_commitment(
                            project_id=self.project_id,
                            schema_contract=root6_schema_contract,
                            project_commit_no=expected_no,
                            canonical_authority_digest=historical_authority,
                            predecessor_project_commit_no=None if predecessor_commit is None else expected_no - 1,
                            predecessor_root_digest=None if predecessor_commit is None else str(predecessor_commit["root_digest"]),
                            predecessor_transition_head_digest=None if predecessor_commit is None else predecessor_commit["transition_head_digest"],
                            transition_head_digest=historical_commit["transition_head_digest"],
                        )
                        if historical_root != str(historical_commit["root_digest"]):
                            raise WorkspaceIntegrityError("historical root6 commitment mismatch")
                    if expected_no == 0:
                        if (
                            historical_commit["command_id"] is not None
                            or historical_commit["transition_head_digest"] is not None
                        ):
                            raise WorkspaceIntegrityError(
                                "genesis commit is not command-free"
                            )
                        authority_at_commit = historical_authority
                        continue
                    historical_journal = journal_index.journals_by_commit.get(expected_no, ())
                    historical_result = journal_index.results_by_commit.get(expected_no, ())
                    if len(historical_journal) != 1 or len(historical_result) != 1:
                        raise WorkspaceIntegrityError(
                            "each historical commit must have exactly one journal and result"
                        )
                    journal_row = historical_journal[0].row
                    result_row = historical_result[0]
                    if not (
                        historical_commit["command_id"]
                        == journal_row["command_id"]
                        == result_row["command_id"]
                        and historical_commit["transition_head_digest"]
                        == journal_row["digest_sha256"]
                        and historical_commit["root_digest"]
                        == loads_strict_json_object(str(result_row["result_json"]))[
                            "root_digest"
                        ]
                    ):
                        raise WorkspaceIntegrityError(
                            "historical commit/journal/result correspondence mismatch"
                        )
                    if str(
                        journal_row["canonical_effect"]
                    ) != _command_canonical_effect(str(journal_row["command_kind"])):
                        raise WorkspaceIntegrityError(
                            "historical commit canonical effect is not command-owned"
                        )
                    validated_journal = validated_journals_by_digest.get(
                        str(journal_row["digest_sha256"])
                    )
                    if validated_journal is None:
                        raise WorkspaceIntegrityError(
                            "historical commit is absent from the validated journal chain"
                        )
                    command_kind = str(journal_row["command_kind"])
                    if command_kind == _ADMITTED_RESULT_REBIND_COMMAND_KIND:
                        rebind_authorization = (
                            _admitted_result_rebind_authorization(
                                connection,
                                project_id=self.project_id,
                                journal=validated_journal,
                                expected_source_authority_digest=(
                                    authority_at_commit
                                ),
                                expected_target_authority_digest=(
                                    historical_authority
                                ),
                            )
                        )
                        result_document = loads_strict_json_object(
                            str(result_row["result_json"])
                        )
                        rebind_result = result_document.get("result")
                        decision_ref = rebind_authorization[
                            "admitted_result"
                        ]["admission_decision_ref"]
                        checkpoint_ref = rebind_authorization[
                            "predecessor_checkpoint_ref"
                        ]
                        if (
                            root_digest_version not in {5, 6}
                            or str(journal_row["actor"])
                            != _ADMITTED_RESULT_REBIND_ACTOR
                            or not isinstance(rebind_result, Mapping)
                            or set(rebind_result)
                            != {
                                "schema_version",
                                "mission_id",
                                "project_id",
                                "workspace_root",
                                "selected_release_sha",
                                "admission_decision_ref",
                                "source_canonical_authority_digest",
                                "target_canonical_authority_digest",
                                "predecessor_checkpoint_ref",
                                "successor_admitted",
                            }
                            or rebind_result.get("schema_version")
                            != "mathematical_research.admitted_result_rebind_result.v1"
                            or rebind_result.get("mission_id")
                            != rebind_authorization["mission_id"]
                            or rebind_result.get("project_id") != self.project_id
                            or rebind_result.get("selected_release_sha")
                            != rebind_authorization["selected_release_sha"]
                            or rebind_result.get("admission_decision_ref")
                            != {
                                "id": decision_ref["decision_id"],
                                "digest_sha256": decision_ref["digest_sha256"],
                            }
                            or rebind_result.get(
                                "source_canonical_authority_digest"
                            )
                            != authority_at_commit
                            or rebind_result.get(
                                "target_canonical_authority_digest"
                            )
                            != historical_authority
                            or rebind_result.get("predecessor_checkpoint_ref")
                            != checkpoint_ref["checkpoint_id"]
                            or rebind_result.get("successor_admitted") is not False
                        ):
                            raise WorkspaceIntegrityError(
                                "admitted-result rebind result differs from its exact authority delta"
                            )
                    if root_digest_version in {1, 2, 3, 4} and command_kind in {
                        "persist_admission_canonical_receipt",
                        "complete_admission_canonical_rebind",
                    }:
                        transaction_references = [
                            reference
                            for reference in validated_journal.auxiliary_writes
                            if isinstance(reference, Mapping)
                            and reference.get("table")
                            == AuxiliaryTable.ADMISSION_CANONICAL_TRANSACTION.value
                        ]
                        if len(transaction_references) != 1:
                            raise WorkspaceIntegrityError(
                                "canonical rebind commit lacks one exact Admission transaction"
                            )
                        primary_key = transaction_references[0].get("primary_key")
                        if not isinstance(primary_key, Mapping) or set(primary_key) != {
                            "transaction_id"
                        }:
                            raise WorkspaceIntegrityError(
                                "canonical rebind commit has an invalid transaction identity"
                            )
                        transaction = validated_admission_transactions.get(
                            str(primary_key["transaction_id"])
                        )
                        intent_prestate = (
                            None
                            if transaction is None
                            else transaction["intent"].get("workspace_prestate")
                        )
                        if (
                            transaction is None
                            or transaction["receipt"] is None
                            or not isinstance(intent_prestate, Mapping)
                            or intent_prestate.get("authority_digest")
                            != authority_at_commit
                        ):
                            raise WorkspaceIntegrityError(
                                "canonical Admission commit does not inherit its exact pre-authority"
                            )
                    if (
                        root_digest_version in {1, 2, 3, 4}
                        and command_kind == "complete_admission_canonical_rebind"
                    ):
                        rebind = transaction["workspace_rebind"]
                        if (
                            transaction["lifecycle"] != "rebound"
                            or rebind is None
                            or rebind.get("post_canonical_authority_digest")
                            != historical_authority
                            or rebind.get("workspace_prestate", {}).get(
                                "canonical_authority_digest"
                            )
                            != authority_at_commit
                        ):
                            raise WorkspaceIntegrityError(
                                "canonical rebind commit authority is not its exact transaction"
                            )
                    elif (
                        command_kind != _ADMITTED_RESULT_REBIND_COMMAND_KIND
                        and historical_authority != authority_at_commit
                        and str(
                        journal_row["canonical_effect"]
                        )
                        != "exact_authorized_delta"
                    ):
                        raise WorkspaceIntegrityError(
                            "ordinary project commit changed canonical authority"
                        )
                    authority_at_commit = historical_authority
                if authority_at_commit != str(metadata["canonical_authority_digest"]):
                    raise WorkspaceIntegrityError(
                        "current canonical authority does not equal the final project commit"
                    )
                if (
                    journal_count != current_commit_no
                    or command_count != current_commit_no
                ):
                    raise WorkspaceIntegrityError(
                        "journal/result cardinality does not equal non-genesis commits"
                    )
                if scoped_backup:
                    assert _backup_scope_override is not None
                    if (
                        _recovery_scope_file_identity(_backup_scope_override.database)
                        != scoped_database_identity
                        or _recovery_scope_tree_digest(
                            database=_backup_scope_override.database,
                            cas_root=_backup_scope_override.cas_root,
                            inventory=_backup_scope_override.inventory,
                        )
                        != scoped_tree_digest
                    ):
                        raise WorkspaceIntegrityError(
                            "immutable backup scope changed during integrity verification"
                        )
        except WorkspaceSchemaError as exc:
            raise WorkspaceIntegrityError(str(exc)) from exc
        finally:
            if audit_index_token is not None:
                _ACTIVE_AUDIT_JOURNAL_INDEX.reset(audit_index_token)

        report = WorkspaceIntegrityReport(
            project_id=self.project_id,
            schema_version=schema.schema_version,
            current_writer_epoch=int(current_epoch)
            if current_epoch is not None
            else None,
            current_project_commit=int(metadata["current_project_commit"]),
            current_root_digest=str(metadata["current_root_digest"]),
            transition_head_digest=(
                str(metadata["transition_head_digest"])
                if metadata["transition_head_digest"] is not None
                else None
            ),
            revision_count=revision_count,
            command_count=command_count,
            journal_count=journal_count,
        )
        attributes: dict[str, Any] = {
            "project_id": self.project_id,
            "project_commit": report.current_project_commit,
            "count": report.revision_count,
            "status": "passed",
        }
        if report.current_writer_epoch is not None:
            attributes["writer_epoch"] = report.current_writer_epoch
        self._observe_event(EventKind.SQLITE_INTEGRITY_CHECKED, attributes)
        return report

    def _metadata(self, connection: sqlite3.Connection) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM workspace_metadata WHERE singleton = 1"
        ).fetchone()
        if row is None:
            raise WorkspaceNotInitializedError("workspace metadata is absent")
        return row

    def _assert_writer(
        self, connection: sqlite3.Connection, lease: WriterLease
    ) -> None:
        if type(lease) is not WriterLease:
            raise StaleWriterError("writer lease has an invalid type")
        lease.verify_issued()
        if lease.project_id != self.project_id:
            raise StaleWriterError("writer lease belongs to another project")
        metadata = self._metadata(connection)
        self._verify_current_generation_if_required(connection, metadata)
        if (
            metadata["current_writer_epoch"] is None
            or int(metadata["current_writer_epoch"]) != lease.epoch
        ):
            raise StaleWriterError("writer lease has been fenced")
        row = connection.execute(
            "SELECT * FROM writer_epoch WHERE epoch = ?",
            (lease.epoch,),
        ).fetchone()
        if row is None or row["owner"] != lease.owner or row["lifecycle"] != "active":
            raise StaleWriterError("writer lease is not the active owner")
        if (
            str(row["project_id"]) != self.project_id
            or _writer_digest({key: row[key] for key in _WRITER_DIGEST_COLUMNS})
            != str(row["row_digest"])
        ):
            raise WorkspaceIntegrityError("active writer full-row digest mismatch")

    def _head_root_digest(
        self,
        connection: sqlite3.Connection,
        *,
        canonical_authority_digest: str,
        overrides: Mapping[tuple[IdentityKind, str], tuple[int, str]] | None = None,
        root_digest_version: int | None = None,
        operating_mode: str | None = None,
    ) -> str:
        return _workspace_root_digest_for_connection(
            connection,
            project_id=self.project_id,
            canonical_authority_digest=canonical_authority_digest,
            overrides=overrides,
            root_digest_version=root_digest_version,
            operating_mode=operating_mode,
        )

    def _replay_if_present(
        self,
        connection: sqlite3.Connection,
        *,
        command_id: str,
        actor: str,
        request_digest: str,
    ) -> CommandOutcome | None:
        row = connection.execute(
            "SELECT * FROM command_result WHERE command_id = ?",
            (command_id,),
        ).fetchone()
        if row is None:
            return None
        metadata = self._metadata(connection)
        self._verify_current_generation_if_required(connection, metadata)
        _validated_commit_envelope(
            connection, project_id=self.project_id, commit_no=int(row["project_commit_no"]),
        )
        if row["actor"] != actor or row["request_digest"] != request_digest:
            raise CommandConflictError(
                "command ID was already used with a different complete command envelope"
            )
        if _digest(str(row["result_json"]).encode("utf-8")) != row["result_digest"]:
            raise WorkspaceIntegrityError("stored command replay result is corrupt")
        journal = connection.execute(
            "SELECT digest_sha256, changed_heads_json FROM transition_journal "
            "WHERE command_id = ?",
            (command_id,),
        ).fetchone()
        commit = connection.execute(
            "SELECT root_digest FROM project_commit WHERE commit_no = ?",
            (row["project_commit_no"],),
        ).fetchone()
        if journal is None or commit is None:
            raise WorkspaceIntegrityError(
                "stored command replay has no journal or commit"
            )
        changed_raw = loads_strict_json_object(
            '{"items":' + str(journal["changed_heads_json"]) + "}"
        )["items"]
        changed = tuple(
            RevisionRef(
                TypedWorkspaceId.parse(str(item).rsplit("@", 1)[0]),
                int(str(item).rsplit("@", 1)[1]),
            )
            for item in changed_raw
        )
        return CommandOutcome(
            command_id=command_id,
            writer_epoch=int(row["writer_epoch"]),
            replayed=True,
            project_commit=int(row["project_commit_no"]),
            root_digest=str(commit["root_digest"]),
            transition_digest=str(journal["digest_sha256"]),
            changed_heads=changed,
            result=_object_from_json(str(row["result_json"])),
        )

    def _insert_command_result(
        self,
        connection: sqlite3.Connection,
        *,
        command_id: str,
        actor: str,
        request_digest: str,
        writer_epoch: int,
        result_payload: Any,
        project_commit_no: int,
        created_at: str,
    ) -> None:
        connection.execute(
            "INSERT INTO command_result("
            "command_id, actor, request_digest, writer_epoch, result_digest, result_json, "
            "project_commit_no, created_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                command_id,
                actor,
                request_digest,
                writer_epoch,
                result_payload.sha256,
                result_payload.text,
                project_commit_no,
                created_at,
            ),
        )

    @staticmethod
    def _stored_revision(
        object_id: TypedWorkspaceId, row: sqlite3.Row
    ) -> StoredRevision:
        _validate_typed_revision_row(object_id, row)
        return StoredRevision(
            reference=RevisionRef(object_id, int(row["revision"])),
            payload=_object_from_json(str(row["payload_json"])),
            payload_digest=str(row["payload_digest"]),
            predecessor_revision=(
                int(row["predecessor_revision"])
                if row["predecessor_revision"] is not None
                else None
            ),
            created_actor=str(row["created_actor"]),
            created_at=str(row["created_at"]),
        )
