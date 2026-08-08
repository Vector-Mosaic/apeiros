"""Sole SQLite writer boundary for the inactive Research Workspace.

Higher-level Mission, operator, and worker code must use typed methods here;
this module intentionally exposes no public raw-SQL mutation hook.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import sqlite3
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from time import perf_counter
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Callable, Iterator, Mapping, Sequence

from .evidence_store import (
    BlobRecord,
    ClosureManifest,
    DeletionDirective,
    EvidenceCAS,
    EvidenceItemRevision,
    EvidenceOrphan,
    EvidenceOrphanDisposition,
    EvidenceSecurityDisposition,
    EvidenceTombstone,
    VerifiedEvidenceReadHandle,
    ResolutionRequirementScope,
    ResolutionRequirementSatisfactionScope,
    _issue_verified_evidence_read_handle,
    closure_manifest_from_payload,
    verify_closure_manifest,
)
from .json_support import canonical_json_bytes, loads_strict_json, loads_strict_json_object
from .qualification_controller import purported_complete_route_ids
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
from .research_model import OperationFailure, OperationResult, deep_freeze, deep_thaw
from .research_control import (
    CARD11_RESEARCH_CONTROL_SOURCE_SCHEMA_VERSION,
    CARD13_NONSECRET_RESEARCH_CONTROL_SOURCE_SCHEMA_VERSION,
    RESEARCH_CONTROL_SOURCE_SCHEMA_VERSION,
    ResearchControlProjection,
    ResearchControlSourceSnapshot,
    bind_research_control_source_snapshot,
    derive_research_control,
)
from .workspace_paths import WorkspacePaths, normalize_logical_path
from .workspace_operation_lease import HeldKernelLease
from .workspace_schema import (
    APPLICATION_VERSION,
    SCHEMA_VERSION,
    CanonicalPayload,
    IdentityKind,
    RevisionRef,
    TypedWorkspaceId,
    WorkspaceSchemaError,
    _apply_migrations,
    _connect_workspace,
    _genesis_migration_capability,
    canonical_payload,
    open_snapshot_connection,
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


class StaleWriterError(WorkspaceStoreError):
    pass


class StaleCommandError(WorkspaceStoreError):
    pass


class CommandConflictError(WorkspaceStoreError):
    pass


class RevisionCommandFamily(str, Enum):
    """Closed semantic owners allowed to submit one exact writer command.

    The store deliberately knows only coarse persistence ownership.  The
    validating domain remains responsible for producing the research decision;
    the store only prevents a generic lease holder from selecting another
    domain's identity or auxiliary tables.
    """

    MISSION = "mission_controller"
    EVIDENCE = "evidence"
    ATTEMPT = "attempt"
    ADMISSION = "admission"
    OPERATOR = "operator"
    RECOVERY = "recovery"
    COMPATIBILITY = "campaign_compatibility"
    CARD11 = "card11_activation"
    CARD13 = "card13_lifecycle"


class AuxiliaryTable(str, Enum):
    BLOB = "blob"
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
    SESSION_SETTLEMENT = "session_settlement"
    ATTEMPT_REFERENCE = "attempt_reference"
    OUTBOX_INTENT = "outbox_intent"
    INBOX_RECEIPT = "inbox_receipt"
    ALERT_EVENT = "alert_event"
    ALERT_SCOPE = "alert_scope"
    ALERT_DELIVERY_INTENT = "alert_delivery_intent"
    ALERT_ACKNOWLEDGEMENT = "alert_acknowledgement"
    HOLD = "hold"
    HOLD_RESOLUTION = "hold_resolution"
    ADMISSION_CASE_PREPARATION = "admission_case_preparation"
    ADMISSION_OBJECTION = "admission_objection"
    ADMISSION_REVIEW_BINDING = "admission_review_binding"
    ADMISSION_DECISION_BINDING = "admission_decision_binding"
    CARD11_ACTIVATION_BINDING = "card11_activation_binding"
    CARD11_CAMPAIGN_OBSERVATION = "card11_campaign_observation"
    CARD13_SHADOW_QUALIFICATION_BINDING = "card13_shadow_qualification_binding"
    CARD13_LIFECYCLE_TRANSITION = "card13_lifecycle_transition"


@dataclass(frozen=True, slots=True)
class WriterLease:
    project_id: str
    epoch: int
    owner: str


_CARD13_NONSECRET_PROVISIONING_SEAL = object()
_CARD13_NONSECRET_PROVISIONING_KEY = os.urandom(32)


@dataclass(frozen=True, slots=True)
class _Card13NonsecretProvisioningCapability:
    """Process-sealed one-use input consumed by the typed Card13 initializer."""

    body: Mapping[str, Any]
    digest_sha256: str
    _seal: object = field(repr=False, compare=False)
    _issuance_tag: bytes | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if self._seal is not _CARD13_NONSECRET_PROVISIONING_SEAL:
            raise TypeError("Card13 nonsecret provisioning is store-issued only")
        object.__setattr__(self, "body", deep_freeze(deep_thaw(self.body)))
        if self.digest_sha256 != _digest(canonical_json_bytes(self.body)):
            raise ValueError("Card13 nonsecret provisioning digest is stale")

    def verify_issued(self) -> None:
        expected = hmac.new(
            _CARD13_NONSECRET_PROVISIONING_KEY,
            self.digest_sha256.encode("ascii"),
            hashlib.sha256,
        ).digest()
        if (
            type(self) is not _Card13NonsecretProvisioningCapability
            or self._seal is not _CARD13_NONSECRET_PROVISIONING_SEAL
            or self._issuance_tag is None
            or not hmac.compare_digest(self._issuance_tag, expected)
        ):
            raise WorkspaceIntegrityError(
                "Card13 nonsecret provisioning capability is absent or stale"
            )


def _issue_card13_nonsecret_provisioning_capability(
    body: Mapping[str, Any],
) -> _Card13NonsecretProvisioningCapability:
    capability = _Card13NonsecretProvisioningCapability(
        body=body,
        digest_sha256=_digest(canonical_json_bytes(body)),
        _seal=_CARD13_NONSECRET_PROVISIONING_SEAL,
    )
    object.__setattr__(
        capability,
        "_issuance_tag",
        hmac.new(
            _CARD13_NONSECRET_PROVISIONING_KEY,
            capability.digest_sha256.encode("ascii"),
            hashlib.sha256,
        ).digest(),
    )
    capability.verify_issued()
    return capability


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
                len(value) != 64 or any(character not in "0123456789abcdef" for character in value)
            ):
                raise ValueError(f"{name} must be a lowercase SHA-256 digest")
        if (self.expected_revision is None) != (self.expected_payload_digest is None):
            raise ValueError("expected Evidence revision and digest must be supplied together")
        expected_target = 1 if self.expected_revision is None else self.expected_revision + 1
        if self.target_revision != expected_target:
            raise ValueError("Evidence head advancement must be contiguous")


_REVISION_COMMAND_AUTHORITY_SEAL = object()
_REVISION_COMMAND_AUTHORITY_KEY = os.urandom(32)
_CARD11_SNAPSHOT_KEY = os.urandom(32)
_CARD13_QUALIFICATION_EVIDENCE_SEAL = object()
_CARD13_QUALIFICATION_EVIDENCE_KEY = os.urandom(32)


@dataclass(frozen=True, slots=True)
class Card13QualificationEvidenceSource:
    """Exact Card13 A-F wrapper over the canonical Evidence revision source.

    The wrapper grants no independent Evidence authority.  It binds one typed,
    proof-neutral qualification seal or barrier to the disposable Card13
    operation, authorization, writer epoch, and ordinary Evidence projection.
    """

    operation_id: str
    authorization_digest: str
    writer_epoch: int
    evidence: EvidenceItemRevision
    qualification_object: object
    digest_sha256: str
    _seal: object = field(repr=False, compare=False)
    _issuance_tag: bytes | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        from .qualification_controller import (
            QualificationArmSeal,
            QualificationArmStage,
            QualificationCaseBarrier,
        )

        _require_text(self.operation_id, "Card13 Evidence operation_id")
        if not re.fullmatch(r"[0-9a-f]{64}", self.authorization_digest):
            raise ValueError(
                "Card13 Evidence authorization_digest must be lowercase SHA-256"
            )
        if not isinstance(self.writer_epoch, int) or self.writer_epoch < 1:
            raise ValueError("Card13 Evidence writer_epoch must be positive")
        if type(self.evidence) is not EvidenceItemRevision:
            raise TypeError("Card13 qualification Evidence requires an exact revision")
        if type(self.qualification_object) is QualificationArmSeal:
            stage_revision = {
                QualificationArmStage.PRESELECTION_SEALED: 1,
                QualificationArmStage.OUTPUT_SEALED: 2,
                QualificationArmStage.POST_DISPOSITION_SEALED: 3,
            }[self.qualification_object.stage]
            expected_id = (
                "evidence.card13.qualification-seal."
                f"{self.qualification_object.case_id}."
                f"{self.qualification_object.arm_id}"
            )
            expected_subtype = "qualification_arm_seal"
            expected_revision = stage_revision
            object_digest = self.qualification_object.seal_digest
        elif type(self.qualification_object) is QualificationCaseBarrier:
            expected_id = (
                "evidence.card13.qualification-barrier."
                f"{self.qualification_object.case_id}"
            )
            expected_subtype = "qualification_case_barrier"
            expected_revision = 1
            object_digest = self.qualification_object.barrier_digest
        else:
            raise TypeError(
                "Card13 qualification Evidence accepts only an arm seal or case barrier"
            )
        expected_subject = {
            "qualification_object": deep_thaw(
                self.qualification_object.to_mapping()
            ),
            "qualification_object_sha256": object_digest,
        }
        if (
            self.evidence.evidence_id != expected_id
            or self.evidence.revision != expected_revision
            or self.evidence.subtype != expected_subtype
            or deep_thaw(self.evidence.subject) != expected_subject
            or self.evidence.exact_scope
            != "C13-F synthetic/public qualification object at one frozen configuration"
            or self.evidence.rigor != "exact_typed_owner_output"
            or self.evidence.limitations
            != (
                "nonsecret software-composition fixture only",
                "metadata revision remains pending a complete Evidence closure",
            )
            or self.evidence.non_inferences
            != (
                "does not authenticate external custody or establish C13-G",
                "does not establish either Hankel ladder or RH",
            )
            or self.evidence.security_classification != "internal_nonsecret"
            or self.evidence.retention
            != "retain_with_card13_nonsecret_qualification"
            or self.evidence.blob_roles
            or self.evidence.availability_state != "pending_closure"
        ):
            raise ValueError(
                "Card13 qualification Evidence exceeds its exact nonsecret A-F contract"
            )
        if not re.fullmatch(r"[0-9a-f]{64}", self.digest_sha256):
            raise ValueError("Card13 Evidence source digest must be lowercase SHA-256")
        if self.digest_sha256 != _digest(canonical_json_bytes(self.to_mapping())):
            raise ValueError("Card13 qualification Evidence source digest is stale")
        if self._seal is not _CARD13_QUALIFICATION_EVIDENCE_SEAL:
            raise TypeError(
                "Card13 qualification Evidence source is issued only by its owner"
            )

    def to_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "card13_qualification_evidence_source",
            "operation_id": self.operation_id,
            "authorization_digest": self.authorization_digest,
            "writer_epoch": self.writer_epoch,
            "evidence": self.evidence.to_payload(),
            "qualification_object": deep_thaw(
                self.qualification_object.to_mapping()
            ),
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }

    def verify_issued(self) -> None:
        if type(self) is not Card13QualificationEvidenceSource:
            raise WorkspaceIntegrityError(
                "Card13 qualification Evidence subclasses have no authority"
            )
        expected = hmac.new(
            _CARD13_QUALIFICATION_EVIDENCE_KEY,
            canonical_json_bytes(self.to_mapping()),
            hashlib.sha256,
        ).digest()
        if self._issuance_tag is None or not hmac.compare_digest(
            self._issuance_tag, expected
        ):
            raise WorkspaceIntegrityError(
                "Card13 qualification Evidence source is absent or stale"
            )


def issue_card13_qualification_evidence_source(
    *,
    operation_id: str,
    authorization_digest: str,
    writer_epoch: int,
    evidence: EvidenceItemRevision,
    qualification_object: object,
) -> Card13QualificationEvidenceSource:
    """Issue the exact source wrapper consumed by the existing Evidence writer."""

    body = {
        "kind": "card13_qualification_evidence_source",
        "operation_id": operation_id,
        "authorization_digest": authorization_digest,
        "writer_epoch": writer_epoch,
        "evidence": evidence.to_payload(),
        "qualification_object": deep_thaw(qualification_object.to_mapping()),
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }
    source = Card13QualificationEvidenceSource(
        operation_id=operation_id,
        authorization_digest=authorization_digest,
        writer_epoch=writer_epoch,
        evidence=evidence,
        qualification_object=qualification_object,
        digest_sha256=_digest(canonical_json_bytes(body)),
        _seal=_CARD13_QUALIFICATION_EVIDENCE_SEAL,
    )
    object.__setattr__(
        source,
        "_issuance_tag",
        hmac.new(
            _CARD13_QUALIFICATION_EVIDENCE_KEY,
            canonical_json_bytes(source.to_mapping()),
            hashlib.sha256,
        ).digest(),
    )
    source.verify_issued()
    return source


@dataclass(frozen=True, slots=True)
class RevisionCommandAuthority:
    """Opaque internal-package capability for one exact persistence envelope.

    Construction is sealed to this module.  This is an internal Python package
    boundary, not a hostile-code sandbox: callers outside the validating domain
    must not import the underscored issuer.
    """

    family: RevisionCommandFamily
    source_kind: str
    source_digest: str
    envelope_digest: str
    required_head_digests: tuple[tuple[str, str], ...]
    mission_snapshot_before_digest: str | None
    mission_snapshot_before_json: str | None
    mission_snapshot_after_digest: str | None
    mission_snapshot_after_json: str | None
    bound_root_identity: str
    bound_writer_epoch: int | None
    operator_capability_digest: str | None
    card11_capability_digest: str | None
    card11_capability_nonce: str | None
    card13_authorization_digest: str | None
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
        if self.source_kind == "operator_command_capability":
            if (
                self.bound_writer_epoch is None
                or self.bound_writer_epoch < 1
                or not re.fullmatch(
                    r"[0-9a-f]{64}", self.operator_capability_digest or ""
                )
                or self.card11_capability_digest is not None
                or self.card11_capability_nonce is not None
            ):
                raise ValueError(
                    "operator command capability authority lacks its exact writer binding"
                )
        elif self.family is RevisionCommandFamily.CARD11:
            if (
                self.source_kind != "card11_activation_command_source"
                or self.bound_writer_epoch is None
                or self.bound_writer_epoch < 1
                or self.operator_capability_digest is not None
                or not re.fullmatch(
                    r"[0-9a-f]{64}", self.card11_capability_digest or ""
                )
                or not self.card11_capability_nonce
            ):
                raise ValueError(
                    "Card11 command authority lacks its exact store-capability binding"
                )
        elif self.family is RevisionCommandFamily.CARD13:
            if (
                self.source_kind != "card13_lifecycle_transition"
                or self.bound_writer_epoch is None
                or self.bound_writer_epoch < 1
                or self.operator_capability_digest is not None
                or self.card11_capability_digest is not None
                or self.card11_capability_nonce is not None
                or not re.fullmatch(
                    r"[0-9a-f]{64}", self.card13_authorization_digest or ""
                )
            ):
                raise ValueError(
                    "Card13 command authority lacks its exact writer binding"
                )
        elif (
            self.family is RevisionCommandFamily.EVIDENCE
            and self.source_kind == "card13_qualification_evidence"
        ):
            if (
                self.bound_writer_epoch is None
                or self.bound_writer_epoch < 1
                or self.operator_capability_digest is not None
                or self.card11_capability_digest is not None
                or self.card11_capability_nonce is not None
                or not re.fullmatch(
                    r"[0-9a-f]{64}", self.card13_authorization_digest or ""
                )
            ):
                raise ValueError(
                    "Card13 qualification Evidence authority lacks its exact writer binding"
                )
        elif (
            self.family is RevisionCommandFamily.OPERATOR
            and self.source_kind
            in {
                "card13_lifecycle_alert",
                "card13_lifecycle_hold_resolution",
            }
        ):
            if (
                self.bound_writer_epoch is None
                or self.bound_writer_epoch < 1
                or self.operator_capability_digest is not None
                or self.card11_capability_digest is not None
                or self.card11_capability_nonce is not None
                or not re.fullmatch(
                    r"[0-9a-f]{64}", self.card13_authorization_digest or ""
                )
            ):
                raise ValueError(
                    "Card13 operator authority lacks its exact writer binding"
                )
        elif (
            self.bound_writer_epoch is not None
            or self.operator_capability_digest is not None
            or self.card11_capability_digest is not None
            or self.card11_capability_nonce is not None
            or self.card13_authorization_digest is not None
        ):
            raise ValueError(
                "only operator, Card11, or Card13 authorities bind a writer epoch"
            )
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
                "bound_writer_epoch": authority.bound_writer_epoch,
                "operator_capability_digest": authority.operator_capability_digest,
                "card11_capability_digest": authority.card11_capability_digest,
                "card11_capability_nonce": authority.card11_capability_nonce,
                "card13_authorization_digest": (
                    authority.card13_authorization_digest
                ),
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
class Card11WorkspaceSnapshot:
    """One atomic, safe-metadata-only Card-11 store readback."""

    project_id: str
    schema_version: int
    operating_mode: str
    lifecycle: str
    root_identity: str
    current_writer_epoch: int | None
    writer_epoch_high_watermark: int
    project_commit: int
    root_digest: str
    transition_head_digest: str | None
    canonical_authority_digest: str
    operation_id: str
    activation_plan_digest: str
    genesis_digest: str
    permit_digest: str
    grant_digest: str
    provisioning_capability_digest: str
    lease_scope_digest: str
    lease_id: str
    trusted_base_identity: str
    direct_parent_identity: str
    source_commit: str
    campaign_sha256: str
    protocol_sha256: str
    import_manifest_digest: str
    source_quiesced_digest: str | None
    campaign_observation_digest: str | None
    administrative_closure_digest: str | None
    strategy_record_count: int
    launch_capable_record_counts: Mapping[str, int]
    alert_count: int
    open_hold_count: int
    zero_launch_reasons: tuple[str, ...]
    snapshot_sha256: str
    _issuance_tag: bytes | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError("Card11 snapshot schema version is stale")
        if self.operating_mode != "pre_cutover_observer":
            raise ValueError("Card11 snapshot belongs to another operating mode")
        if self.lifecycle not in {
            "offline",
            "active",
            "quiesced",
            "blocked_read_only",
        }:
            raise ValueError("Card11 snapshot lifecycle is unsupported")
        for name in (
            "root_identity",
            "root_digest",
            "canonical_authority_digest",
            "activation_plan_digest",
            "genesis_digest",
            "permit_digest",
            "grant_digest",
            "provisioning_capability_digest",
            "lease_scope_digest",
            "trusted_base_identity",
            "direct_parent_identity",
            "campaign_sha256",
            "protocol_sha256",
            "import_manifest_digest",
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError(f"Card11 snapshot {name} is not a SHA-256 digest")
        if not re.fullmatch(r"[0-9a-f]{40}", self.source_commit):
            raise ValueError("Card11 snapshot source_commit is not a Git object ID")
        if not isinstance(self.lease_id, str) or not self.lease_id.startswith("lease-"):
            raise ValueError("Card11 snapshot lease_id is invalid")
        for name in (
            "transition_head_digest",
            "source_quiesced_digest",
            "campaign_observation_digest",
            "administrative_closure_digest",
        ):
            value = getattr(self, name)
            if value is not None and not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError(f"Card11 snapshot {name} is not a SHA-256 digest")
        if any(
            value < 0
            for value in (
                self.writer_epoch_high_watermark,
                self.project_commit,
                self.strategy_record_count,
                self.alert_count,
                self.open_hold_count,
            )
        ):
            raise ValueError("Card11 snapshot counts cannot be negative")
        object.__setattr__(
            self,
            "launch_capable_record_counts",
            MappingProxyType(dict(sorted(self.launch_capable_record_counts.items()))),
        )
        object.__setattr__(self, "zero_launch_reasons", tuple(sorted(self.zero_launch_reasons)))
        if self.snapshot_sha256 != _digest(canonical_json_bytes(self.to_mapping())):
            raise ValueError("Card11 snapshot digest does not match its body")

    def to_mapping(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "schema_version": self.schema_version,
            "operating_mode": self.operating_mode,
            "lifecycle": self.lifecycle,
            "root_identity": self.root_identity,
            "current_writer_epoch": self.current_writer_epoch,
            "writer_epoch_high_watermark": self.writer_epoch_high_watermark,
            "project_commit": self.project_commit,
            "root_digest": self.root_digest,
            "transition_head_digest": self.transition_head_digest,
            "canonical_authority_digest": self.canonical_authority_digest,
            "operation_id": self.operation_id,
            "activation_plan_digest": self.activation_plan_digest,
            "genesis_digest": self.genesis_digest,
            "permit_digest": self.permit_digest,
            "grant_digest": self.grant_digest,
            "provisioning_capability_digest": self.provisioning_capability_digest,
            "lease_scope_digest": self.lease_scope_digest,
            "lease_id": self.lease_id,
            "trusted_base_identity": self.trusted_base_identity,
            "direct_parent_identity": self.direct_parent_identity,
            "source_commit": self.source_commit,
            "campaign_sha256": self.campaign_sha256,
            "protocol_sha256": self.protocol_sha256,
            "import_manifest_digest": self.import_manifest_digest,
            "source_quiesced_digest": self.source_quiesced_digest,
            "campaign_observation_digest": self.campaign_observation_digest,
            "administrative_closure_digest": self.administrative_closure_digest,
            "strategy_record_count": self.strategy_record_count,
            "launch_capable_record_counts": dict(self.launch_capable_record_counts),
            "alert_count": self.alert_count,
            "open_hold_count": self.open_hold_count,
            "zero_launch_reasons": list(self.zero_launch_reasons),
        }

    def verify_issued(self) -> None:
        expected = hmac.new(
            _CARD11_SNAPSHOT_KEY,
            self.snapshot_sha256.encode("ascii"),
            hashlib.sha256,
        ).digest()
        if type(self) is not Card11WorkspaceSnapshot or self._issuance_tag is None or not hmac.compare_digest(
            self._issuance_tag, expected
        ):
            raise WorkspaceIntegrityError("Card11 workspace snapshot is not store-issued")


@dataclass(frozen=True, slots=True)
class OperatorControlSnapshot:
    """Safe read-only alert/hold state derived from one SQLite snapshot."""

    project_id: str
    project_commit: int
    root_digest: str
    canonical_authority_digest: str
    current_writer_epoch: int | None
    writer_epoch_high_watermark: int
    alerts: tuple[Mapping[str, Any], ...]
    delivery_intents: tuple[Mapping[str, Any], ...]
    acknowledgements: tuple[Mapping[str, Any], ...]
    holds: tuple[Mapping[str, Any], ...]
    resolutions: tuple[Mapping[str, Any], ...]
    _issuance_tag: bytes | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        _require_text(self.project_id, "operator control snapshot project_id")
        if self.project_commit < 0 or self.writer_epoch_high_watermark < 0:
            raise ValueError("operator control snapshot commit must be nonnegative")
        if self.current_writer_epoch is not None and (
            self.current_writer_epoch < 1
            or self.current_writer_epoch > self.writer_epoch_high_watermark
        ):
            raise ValueError("operator control snapshot writer epoch is invalid")
        for digest, label in (
            (self.root_digest, "operator control snapshot root digest"),
            (
                self.canonical_authority_digest,
                "operator control snapshot canonical authority digest",
            ),
        ):
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError(f"{label} must be a lowercase SHA-256 digest")
        for field_name in (
            "alerts",
            "delivery_intents",
            "acknowledgements",
            "holds",
            "resolutions",
        ):
            values = getattr(self, field_name)
            object.__setattr__(
                self,
                field_name,
                tuple(deep_freeze(deep_thaw(item)) for item in values),
            )

    def verify_issued(self) -> None:
        if type(self) is not OperatorControlSnapshot:
            raise WorkspaceIntegrityError("operator control snapshot subclasses are not issued")
        expected = _operator_control_snapshot_tag(self)
        if self._issuance_tag is None or not hmac.compare_digest(
            self._issuance_tag, expected
        ):
            raise WorkspaceIntegrityError(
                "operator control snapshot was not issued by this store process"
            )

    def to_mapping(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "project_commit": self.project_commit,
            "root_digest": self.root_digest,
            "canonical_authority_digest": self.canonical_authority_digest,
            "current_writer_epoch": self.current_writer_epoch,
            "writer_epoch_high_watermark": self.writer_epoch_high_watermark,
            "alerts": [deep_thaw(item) for item in self.alerts],
            "delivery_intents": [deep_thaw(item) for item in self.delivery_intents],
            "acknowledgements": [deep_thaw(item) for item in self.acknowledgements],
            "holds": [deep_thaw(item) for item in self.holds],
            "resolutions": [deep_thaw(item) for item in self.resolutions],
        }

    @property
    def digest_sha256(self) -> str:
        return _digest(canonical_json_bytes(self.to_mapping()))


@dataclass(frozen=True, slots=True)
class ResearchControlStoreSnapshot:
    """One store-issued pinned Mission/control read for every P11-D consumer.

    The source snapshot and its pure projection are derived inside one SQLite
    read transaction.  This process seal is an integrity boundary only: it
    grants no writer, launch, provider, Campaign, canonical, or mathematical
    authority.
    """

    project_id: str
    project_commit: int
    root_digest: str
    canonical_authority_digest: str
    current_writer_epoch: int | None
    writer_epoch_high_watermark: int
    mission_bundle_sha256: str | None
    card13_lifecycle_heads: tuple[Mapping[str, Any], ...]
    card13_shadow_activation_quiescent: bool
    effective_coordination_owner: str
    source_snapshot: ResearchControlSourceSnapshot
    projection: ResearchControlProjection
    adapter_state: str = "inactive"
    mathematical_effect: str = "none"
    _issuance_tag: bytes | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        _require_text(self.project_id, "research-control project_id")
        if self.project_commit < 0 or self.writer_epoch_high_watermark < 0:
            raise ValueError("research-control commit/epoch must be nonnegative")
        if self.current_writer_epoch is not None and (
            self.current_writer_epoch < 1
            or self.current_writer_epoch > self.writer_epoch_high_watermark
        ):
            raise ValueError("research-control current writer epoch is invalid")
        for value, label in (
            (self.root_digest, "research-control root digest"),
            (
                self.canonical_authority_digest,
                "research-control canonical authority digest",
            ),
        ):
            if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError(f"{label} must be a lowercase SHA-256 digest")
        if type(self.source_snapshot) is not ResearchControlSourceSnapshot or type(
            self.projection
        ) is not ResearchControlProjection:
            raise TypeError(
                "research-control store snapshot requires exact shared value objects"
            )
        heads = tuple(
            deep_freeze(deep_thaw(item)) for item in self.card13_lifecycle_heads
        )
        operation_ids: set[str] = set()
        for head in heads:
            if set(head) != {
                "operation_id",
                "authorization_digest",
                "state_sequence",
                "snapshot",
                "snapshot_sha256",
                "record_sha256",
            }:
                raise ValueError("research-control Card13 lifecycle head is malformed")
            operation_id = head["operation_id"]
            if not isinstance(operation_id, str) or not operation_id:
                raise ValueError("research-control Card13 operation ID is invalid")
            if operation_id in operation_ids:
                raise ValueError("research-control Card13 lifecycle heads repeat an operation")
            operation_ids.add(operation_id)
            if not isinstance(head["state_sequence"], int) or head["state_sequence"] < 1:
                raise ValueError("research-control Card13 lifecycle sequence is invalid")
            for key in (
                "authorization_digest",
                "snapshot_sha256",
                "record_sha256",
            ):
                if not isinstance(head[key], str) or not re.fullmatch(
                    r"[0-9a-f]{64}", head[key]
                ):
                    raise ValueError("research-control Card13 lifecycle digest is invalid")
            if (
                not isinstance(head["snapshot"], Mapping)
                or canonical_payload(head["snapshot"]).sha256 != head["snapshot_sha256"]
            ):
                raise ValueError("research-control Card13 lifecycle snapshot is invalid")
        object.__setattr__(self, "card13_lifecycle_heads", heads)
        if not isinstance(self.card13_shadow_activation_quiescent, bool):
            raise TypeError("research-control Card13 quiescence must be boolean")
        shadow_owners = [
            item
            for item in heads
            if item["snapshot"].get("active_coordination_epoch", {}).get("owner")
            == "shadow_qualification"
        ]
        if len(shadow_owners) > 1:
            raise ValueError("research-control has competing Card13 shadow owners")
        source = self.source_snapshot.document
        source_schema_version = source.get("schema_version")
        if source_schema_version == RESEARCH_CONTROL_SOURCE_SCHEMA_VERSION:
            expected_owner = "mission"
        elif source_schema_version == CARD11_RESEARCH_CONTROL_SOURCE_SCHEMA_VERSION:
            expected_owner = "campaign_v4"
        elif (
            source_schema_version
            == CARD13_NONSECRET_RESEARCH_CONTROL_SOURCE_SCHEMA_VERSION
        ):
            expected_owner = (
                "card13_shadow_qualification"
                if shadow_owners
                else "card13_nonsecret_campaign_premise"
            )
        else:
            raise ValueError("research-control source schema is unsupported")
        if heads and (
            source_schema_version
            != CARD13_NONSECRET_RESEARCH_CONTROL_SOURCE_SCHEMA_VERSION
        ):
            raise ValueError(
                "Card13 lifecycle heads belong only to the disposable Card13 control source"
            )
        if self.effective_coordination_owner != expected_owner:
            raise ValueError("research-control effective coordination owner is stale")
        if (
            self.card13_shadow_activation_quiescent
            and self.effective_coordination_owner
            != "card13_nonsecret_campaign_premise"
        ):
            raise ValueError("research-control quiescence and effective owner disagree")
        if self.card13_shadow_activation_quiescent is not (
            source_schema_version
            == CARD13_NONSECRET_RESEARCH_CONTROL_SOURCE_SCHEMA_VERSION
            and not shadow_owners
            and self.current_writer_epoch == 1
            and self.writer_epoch_high_watermark == 1
            and source.get("workspace_lifecycle") == "active"
            and all(
                item["operation_id"]
                == source.get("qualification_binding", {}).get("operation_id")
                and item["authorization_digest"]
                == source.get("qualification_binding", {}).get(
                    "authorization_digest"
                )
                for item in heads
            )
        ):
            raise ValueError("research-control Card13 quiescence premise is stale")
        binding = self.projection.payload["source_binding"]
        mission_owned = source_schema_version == RESEARCH_CONTROL_SOURCE_SCHEMA_VERSION
        if mission_owned and (
            not isinstance(self.mission_bundle_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", self.mission_bundle_sha256)
        ):
            raise ValueError(
                "Mission-owned research control requires a Mission bundle digest"
            )
        if not mission_owned and (
            self.mission_bundle_sha256 is not None or source.get("mission") is not None
        ):
            raise ValueError(
                "Campaign-premise research control cannot bind a Mission digest"
            )
        if (
            self.projection.source_snapshot_sha256
            != self.source_snapshot.digest_sha256
            or self.projection.project_id != self.project_id
            or source["project_id"] != self.project_id
            or source["project_commit"] != self.project_commit
            or source["root_digest"] != self.root_digest
            or source["canonical_authority_digest"]
            != self.canonical_authority_digest
            or binding["project_commit"] != self.project_commit
            or binding["root_digest"] != self.root_digest
            or binding["canonical_authority_digest"]
            != self.canonical_authority_digest
        ):
            raise ValueError("research-control store/source/projection binding is stale")
        if self.adapter_state != "inactive" or self.mathematical_effect != "none":
            raise ValueError("pre-Card-11 research control remains inactive and inert")

    def to_mapping(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "project_commit": self.project_commit,
            "root_digest": self.root_digest,
            "canonical_authority_digest": self.canonical_authority_digest,
            "current_writer_epoch": self.current_writer_epoch,
            "writer_epoch_high_watermark": self.writer_epoch_high_watermark,
            "mission_bundle_sha256": self.mission_bundle_sha256,
            "card13_lifecycle_heads": [
                deep_thaw(item) for item in self.card13_lifecycle_heads
            ],
            "card13_shadow_activation_quiescent": (
                self.card13_shadow_activation_quiescent
            ),
            "effective_coordination_owner": self.effective_coordination_owner,
            "source_snapshot_sha256": self.source_snapshot.digest_sha256,
            "projection_sha256": self.projection.digest_sha256,
            "adapter_state": self.adapter_state,
            "mathematical_effect": self.mathematical_effect,
        }

    @property
    def digest_sha256(self) -> str:
        return _digest(canonical_json_bytes(self.to_mapping()))

    def verify_issued(self) -> None:
        if type(self) is not ResearchControlStoreSnapshot:
            raise WorkspaceIntegrityError(
                "research-control snapshot subclasses are not store-issued"
            )
        expected = _research_control_store_snapshot_tag(self)
        if self._issuance_tag is None or not hmac.compare_digest(
            self._issuance_tag, expected
        ):
            raise WorkspaceIntegrityError(
                "research-control snapshot was not issued by this store process"
            )


@dataclass(frozen=True, slots=True)
class ResearchControlBoundSessionCreation:
    """Process-sealed atomic creation admitted by the shared control projection.

    The value is deliberately not a launch permit.  Its only authority is to
    let the Mission model prove that one schema-v3 planned-Session transition
    consumed the exact store-issued source/projection snapshot it names.
    """

    creation: object
    mission_bundle_sha256: str
    research_control_snapshot_sha256: str
    research_control_source_sha256: str
    research_control_projection_sha256: str
    adapter_state: str = "inactive"
    mathematical_effect: str = "none"
    _issuance_tag: bytes | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        from .mission_model import AtomicSessionCreation

        if type(self.creation) is not AtomicSessionCreation:
            raise TypeError(
                "research-control binding requires an exact atomic Session creation"
            )
        for value, label in (
            (self.mission_bundle_sha256, "Mission bundle"),
            (self.research_control_snapshot_sha256, "control snapshot"),
            (self.research_control_source_sha256, "control source"),
            (self.research_control_projection_sha256, "control projection"),
        ):
            if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError(f"{label} digest must be a lowercase SHA-256")
        if self.adapter_state != "inactive" or self.mathematical_effect != "none":
            raise ValueError(
                "pre-Card-11 control-bound Session creation remains inactive and inert"
            )

    def to_mapping(self) -> dict[str, Any]:
        return {
            "creation_sha256": self.creation.digest_sha256,
            "mission_bundle_sha256": self.mission_bundle_sha256,
            "research_control_snapshot_sha256": (
                self.research_control_snapshot_sha256
            ),
            "research_control_source_sha256": self.research_control_source_sha256,
            "research_control_projection_sha256": (
                self.research_control_projection_sha256
            ),
            "adapter_state": self.adapter_state,
            "mathematical_effect": self.mathematical_effect,
        }

    @property
    def digest_sha256(self) -> str:
        return _digest(canonical_json_bytes(self.to_mapping()))

    def verify_issued(self) -> None:
        if type(self) is not ResearchControlBoundSessionCreation:
            raise WorkspaceIntegrityError(
                "control-bound Session creation subclasses are not store-issued"
            )
        expected = _research_control_bound_session_creation_tag(self)
        if self._issuance_tag is None or not hmac.compare_digest(
            self._issuance_tag, expected
        ):
            raise WorkspaceIntegrityError(
                "control-bound Session creation was not issued by this store process"
            )


_OPERATOR_CONTROL_SNAPSHOT_KEY = os.urandom(32)
_RESEARCH_CONTROL_STORE_SNAPSHOT_KEY = os.urandom(32)
_RESEARCH_CONTROL_SESSION_CREATION_KEY = os.urandom(32)


def _research_control_store_snapshot_tag(
    snapshot: ResearchControlStoreSnapshot,
) -> bytes:
    return hmac.new(
        _RESEARCH_CONTROL_STORE_SNAPSHOT_KEY,
        canonical_json_bytes(snapshot.to_mapping()),
        hashlib.sha256,
    ).digest()


def _issue_research_control_store_snapshot(
    **values: Any,
) -> ResearchControlStoreSnapshot:
    snapshot = ResearchControlStoreSnapshot(**values)
    object.__setattr__(
        snapshot,
        "_issuance_tag",
        _research_control_store_snapshot_tag(snapshot),
    )
    snapshot.verify_issued()
    return snapshot


def _research_control_bound_session_creation_tag(
    value: ResearchControlBoundSessionCreation,
) -> bytes:
    return hmac.new(
        _RESEARCH_CONTROL_SESSION_CREATION_KEY,
        canonical_json_bytes(value.to_mapping()),
        hashlib.sha256,
    ).digest()


def _issue_research_control_bound_session_creation(
    **values: Any,
) -> ResearchControlBoundSessionCreation:
    admitted = ResearchControlBoundSessionCreation(**values)
    object.__setattr__(
        admitted,
        "_issuance_tag",
        _research_control_bound_session_creation_tag(admitted),
    )
    admitted.verify_issued()
    return admitted


def _research_control_failure(
    code: str,
    location: str,
    message: str,
) -> OperationResult[Any]:
    return OperationResult(
        value=None,
        failure=OperationFailure(code, location, message),
    )


def validate_atomic_session_creation_against_research_control(
    payload: Mapping[str, Any],
    *,
    existing: object,
    control_snapshot: ResearchControlStoreSnapshot,
) -> OperationResult[ResearchControlBoundSessionCreation]:
    """Apply the existing atomic validator plus the shared P11-D control gate.

    This remains a pure pre-writer validation.  The store's existing command
    compare-and-swap still owns any later persistence transaction.
    """

    from .mission_model import MissionBundle, validate_atomic_session_creation

    if type(control_snapshot) is not ResearchControlStoreSnapshot:
        return _research_control_failure(
            "research_control_binding_invalid",
            "atomic_session_creation.control_snapshot",
            "requires an exact store-issued research-control snapshot",
        )
    try:
        control_snapshot.verify_issued()
    except (TypeError, ValueError, WorkspaceIntegrityError) as exc:
        return _research_control_failure(
            "research_control_binding_invalid",
            "atomic_session_creation.control_snapshot",
            str(exc),
        )
    if type(existing) is not MissionBundle:
        return _research_control_failure(
            "research_control_binding_invalid",
            "atomic_session_creation.existing",
            "requires an exact MissionBundle",
        )
    if (
        existing.document.get("schema_version") != 3
        or existing.digest_sha256 != control_snapshot.mission_bundle_sha256
        or existing.document.get("project_id") != control_snapshot.project_id
    ):
        return _research_control_failure(
            "research_control_binding_stale",
            "atomic_session_creation.existing",
            "Mission bundle is not the snapshot-bound schema-v3 source",
        )
    validated = validate_atomic_session_creation(payload, existing=existing)
    if not validated.ok or validated.value is None:
        return validated
    session = validated.value.session
    projection = control_snapshot.projection.payload
    if projection["ambiguity"]["present"]:
        return _research_control_failure(
            "research_control_ambiguous",
            "atomic_session_creation.control_snapshot",
            "ambiguous research control cannot authorize another Session",
        )
    if projection["a1_intake_incomplete"]["present"]:
        return _research_control_failure(
            "research_control_a1_incomplete",
            "atomic_session_creation.control_snapshot",
            "purported-complete-route Evidence has no persisted A1 hold",
        )
    if any(item["status"] == "active" for item in projection["holds"]):
        return _research_control_failure(
            "research_control_hold_active",
            "atomic_session_creation.control_snapshot",
            "an active Mission/Session/A1 hold blocks Session creation",
        )
    requirement = session.get("resolution_requirement_ref")
    requirement_id = _requirement_relation_id(requirement)
    if projection["mission"]["ceiling_saturated"] and requirement_id is None:
        return _research_control_failure(
            "research_control_backpressure",
            "atomic_session_creation.session.resolution_requirement_ref",
            "the unresolved-bundle ceiling permits only exact debt-clearing work",
        )
    if requirement_id is not None:
        eligible = next(
            (
                item
                for item in projection["debt_clearing_eligibility"]
                if item["requirement_id"] == requirement_id
            ),
            None,
        )
        if eligible is None or session["session_function"] not in eligible[
            "eligible_session_functions"
        ]:
            return _research_control_failure(
                "research_control_debt_ineligible",
                "atomic_session_creation.session.resolution_requirement_ref",
                "Session does not bind a current requirement it may clear",
            )
    if session["topology"] == "branch_work":
        selected = next(
            (
                item
                for item in projection["selected_ready_units"]
                if item["strategy_id"] == session["strategy_id"]
                and item["digest_sha256"] == session["ready_unit_digest"]
            ),
            None,
        )
        if selected is None or not selected["selection_eligible"]:
            return _research_control_failure(
                "research_control_ready_unit_ineligible",
                "atomic_session_creation.session.ready_unit_digest",
                "Session does not bind the current eligible Strategy capsule",
            )
    admitted = _issue_research_control_bound_session_creation(
        creation=validated.value,
        mission_bundle_sha256=existing.digest_sha256,
        research_control_snapshot_sha256=control_snapshot.digest_sha256,
        research_control_source_sha256=(
            control_snapshot.source_snapshot.digest_sha256
        ),
        research_control_projection_sha256=(
            control_snapshot.projection.digest_sha256
        ),
    )
    return OperationResult(
        value=admitted,
        metrics={
            **dict(validated.metrics),
            "research_control_snapshot_sha256": control_snapshot.digest_sha256,
            "research_control_projection_sha256": (
                control_snapshot.projection.digest_sha256
            ),
            "dispatch_authorized": False,
        },
    )


def _operator_control_snapshot_tag(snapshot: OperatorControlSnapshot) -> bytes:
    material = {
        "project_id": snapshot.project_id,
        "project_commit": snapshot.project_commit,
        "root_digest": snapshot.root_digest,
        "canonical_authority_digest": snapshot.canonical_authority_digest,
        "current_writer_epoch": snapshot.current_writer_epoch,
        "writer_epoch_high_watermark": snapshot.writer_epoch_high_watermark,
        "alerts": deep_thaw(snapshot.alerts),
        "delivery_intents": deep_thaw(snapshot.delivery_intents),
        "acknowledgements": deep_thaw(snapshot.acknowledgements),
        "holds": deep_thaw(snapshot.holds),
        "resolutions": deep_thaw(snapshot.resolutions),
    }
    return hmac.new(
        _OPERATOR_CONTROL_SNAPSHOT_KEY,
        canonical_json_bytes(material),
        hashlib.sha256,
    ).digest()


_OPERATOR_COMMAND_CAPABILITY_KEY = os.urandom(32)


@dataclass(frozen=True, slots=True)
class OperatorCommandCapability:
    """Store-issued current-state authority for pre-writer operator evaluation.

    This process-local seal is an integrity boundary, not external principal
    authentication.  It prevents caller-constructed state from qualifying as
    a persistence source.
    """

    root_identity: str
    state: object
    control_snapshot_digest: str
    source_view_digest: str
    source_view_kind: str
    mission_snapshot_digest: str
    requested_target: object
    _issuance_tag: bytes | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        from .workspace_commands import CommandTarget, OperatorStateSnapshot

        _require_text(self.root_identity, "operator capability root_identity")
        if type(self.state) is not OperatorStateSnapshot:
            raise TypeError(
                "operator capability state must be an exact OperatorStateSnapshot"
            )
        if type(self.requested_target) is not CommandTarget:
            raise TypeError(
                "operator capability requested target must be an exact CommandTarget"
            )
        if self.requested_target not in self.state.current_targets:
            raise ValueError(
                "operator capability requested target is not in current state"
            )
        for label, value in (
            ("operator capability control snapshot", self.control_snapshot_digest),
            ("operator capability source view", self.source_view_digest),
            ("operator capability Mission snapshot", self.mission_snapshot_digest),
        ):
            if not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError(f"{label} must be a lowercase SHA-256 digest")
        if self.source_view_kind != "task_presentation":
            raise ValueError("operator capability source view kind is unsupported")

    @property
    def digest_sha256(self) -> str:
        return _digest(
            canonical_json_bytes(
                {
                    "root_identity": self.root_identity,
                    "state": self.state.to_mapping(),
                    "control_snapshot_digest": self.control_snapshot_digest,
                    "source_view_digest": self.source_view_digest,
                    "source_view_kind": self.source_view_kind,
                    "mission_snapshot_digest": self.mission_snapshot_digest,
                    "requested_target": {
                        "target_kind": self.requested_target.target_kind,
                        "target_id": self.requested_target.target_id,
                        "target_revision": self.requested_target.target_revision,
                    },
                }
            )
        )

    def verify_issued(self) -> None:
        if type(self) is not OperatorCommandCapability:
            raise WorkspaceIntegrityError(
                "operator command capability subclasses are not issued"
            )
        expected = hmac.new(
            _OPERATOR_COMMAND_CAPABILITY_KEY,
            self.digest_sha256.encode("ascii"),
            hashlib.sha256,
        ).digest()
        if self._issuance_tag is None or not hmac.compare_digest(
            self._issuance_tag, expected
        ):
            raise WorkspaceIntegrityError(
                "operator command capability was not issued by this store process"
            )


def _issue_operator_command_capability(
    **values: Any,
) -> OperatorCommandCapability:
    capability = OperatorCommandCapability(**values)
    object.__setattr__(
        capability,
        "_issuance_tag",
        hmac.new(
            _OPERATOR_COMMAND_CAPABILITY_KEY,
            capability.digest_sha256.encode("ascii"),
            hashlib.sha256,
        ).digest(),
    )
    capability.verify_issued()
    return capability


def _issue_operator_control_snapshot(**values: Any) -> OperatorControlSnapshot:
    snapshot = OperatorControlSnapshot(**values)
    object.__setattr__(snapshot, "_issuance_tag", _operator_control_snapshot_tag(snapshot))
    return snapshot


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
            raise ValueError("verified closure bundles are proof-neutral committed snapshots")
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
    object.__setattr__(
        bundle, "_issuance_tag", _verified_evidence_bundle_tag(bundle)
    )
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
                    "persist_validated_inactive_topology",
                    "mission_state_transition",
                }
            ),
            RevisionCommandFamily.EVIDENCE: frozenset(
                {
                    "commit_verified_evidence_bundle",
                    "commit_evidence_security_disposition",
                    "evidence_revision",
                }
            ),
            RevisionCommandFamily.ATTEMPT: frozenset(
                {
                    "persist_inactive_attempt_result",
                    "attempt_state_transition",
                }
            ),
            RevisionCommandFamily.ADMISSION: frozenset(
                {
                    "persist_admission_preparation_only",
                }
            ),
            RevisionCommandFamily.OPERATOR: frozenset(
                {
                    "persist_alert_bundle",
                    "acknowledge_alert",
                    "handoff_alert",
                    "pause_after_checkpoint",
                    "drain_then_pause",
                    "stop_now",
                    "narrow_scope",
                    "resolve_a1_hold",
                    "resolve_a2_hold",
                    "resolve_b_hold",
                    "resume",
                    "select_b_option",
                    "revise_authorization",
                    "closeout",
                }
            ),
            RevisionCommandFamily.RECOVERY: frozenset(
                {
                    "persist_unknown_external_effect",
                    "recovery_reconciliation",
                }
            ),
            RevisionCommandFamily.COMPATIBILITY: frozenset(
                {
                    "persist_campaign_observation",
                }
            ),
            RevisionCommandFamily.CARD11: frozenset(
                {
                    "activate_campaign_observer",
                }
            ),
            RevisionCommandFamily.CARD13: frozenset(
                {
                    "persist_card13_lifecycle_transition",
                }
            ),
        }
    )
)

_FAMILY_IDENTITY_KINDS: Mapping[
    RevisionCommandFamily, frozenset[IdentityKind]
] = MappingProxyType(
    {
        RevisionCommandFamily.MISSION: frozenset(IdentityKind),
        RevisionCommandFamily.EVIDENCE: frozenset(),
        RevisionCommandFamily.ATTEMPT: frozenset(
            {IdentityKind.MISSION, IdentityKind.SESSION}
        ),
        RevisionCommandFamily.ADMISSION: frozenset(),
        RevisionCommandFamily.OPERATOR: frozenset(),
        RevisionCommandFamily.RECOVERY: frozenset(),
        RevisionCommandFamily.COMPATIBILITY: frozenset(),
        RevisionCommandFamily.CARD11: frozenset(),
        RevisionCommandFamily.CARD13: frozenset(),
    }
)

_EVIDENCE_AUXILIARY_TABLES = frozenset(
    {
        AuxiliaryTable.BLOB,
        AuxiliaryTable.EVIDENCE_ITEM_REVISION,
        AuxiliaryTable.EVIDENCE_BLOB,
        AuxiliaryTable.PROVENANCE_EVENT,
        AuxiliaryTable.INDEPENDENCE_DISCLOSURE,
        AuxiliaryTable.EVIDENCE_RELATION,
        AuxiliaryTable.CLOSURE_MANIFEST,
        AuxiliaryTable.DELETION_DIRECTIVE,
        AuxiliaryTable.EVIDENCE_TOMBSTONE,
    }
)
_ATTEMPT_AUXILIARY_TABLES = frozenset(
    {
        AuxiliaryTable.RESERVATION,
        AuxiliaryTable.SESSION_SETTLEMENT,
        AuxiliaryTable.ATTEMPT_REFERENCE,
        AuxiliaryTable.OUTBOX_INTENT,
        AuxiliaryTable.INBOX_RECEIPT,
    }
)
_OPERATOR_AUXILIARY_TABLES = frozenset(
    {
        AuxiliaryTable.ALERT_EVENT,
        AuxiliaryTable.ALERT_SCOPE,
        AuxiliaryTable.ALERT_DELIVERY_INTENT,
        AuxiliaryTable.ALERT_ACKNOWLEDGEMENT,
        AuxiliaryTable.HOLD,
        AuxiliaryTable.HOLD_RESOLUTION,
    }
)
_ADMISSION_AUXILIARY_TABLES = frozenset(
    {
        AuxiliaryTable.ADMISSION_CASE_PREPARATION,
        AuxiliaryTable.ADMISSION_OBJECTION,
        AuxiliaryTable.ADMISSION_REVIEW_BINDING,
        AuxiliaryTable.ADMISSION_DECISION_BINDING,
    }
)
_FAMILY_AUXILIARY_TABLES: Mapping[
    RevisionCommandFamily, frozenset[AuxiliaryTable]
] = MappingProxyType(
    {
        RevisionCommandFamily.MISSION: frozenset({AuxiliaryTable.RESERVATION}),
        RevisionCommandFamily.EVIDENCE: _EVIDENCE_AUXILIARY_TABLES,
        RevisionCommandFamily.ATTEMPT: _ATTEMPT_AUXILIARY_TABLES,
        RevisionCommandFamily.ADMISSION: frozenset(
            {AuxiliaryTable.ADMISSION_CASE_PREPARATION}
        ),
        RevisionCommandFamily.OPERATOR: _OPERATOR_AUXILIARY_TABLES,
        RevisionCommandFamily.RECOVERY: frozenset(
            {
                AuxiliaryTable.RESERVATION,
                AuxiliaryTable.ATTEMPT_REFERENCE,
                AuxiliaryTable.OUTBOX_INTENT,
                AuxiliaryTable.INBOX_RECEIPT,
            }
        ),
        RevisionCommandFamily.COMPATIBILITY: frozenset(),
        RevisionCommandFamily.CARD11: frozenset(
            {
                AuxiliaryTable.BLOB,
                AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                AuxiliaryTable.EVIDENCE_BLOB,
                AuxiliaryTable.PROVENANCE_EVENT,
                AuxiliaryTable.INDEPENDENCE_DISCLOSURE,
                AuxiliaryTable.CLOSURE_MANIFEST,
                AuxiliaryTable.CARD11_ACTIVATION_BINDING,
                AuxiliaryTable.CARD11_CAMPAIGN_OBSERVATION,
            }
        ),
        RevisionCommandFamily.CARD13: frozenset(
            {
                AuxiliaryTable.CARD13_SHADOW_QUALIFICATION_BINDING,
                AuxiliaryTable.CARD13_LIFECYCLE_TRANSITION,
            }
        ),
    }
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
    )


_AUXILIARY_SPECS: Mapping[AuxiliaryTable, _AuxiliarySpec] = MappingProxyType(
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
        AuxiliaryTable.SESSION_SETTLEMENT: _spec(
            "settlement_id session_id session_revision attempt_references_json charge_basis_json release_conversion_json command_id created_at",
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
        AuxiliaryTable.OUTBOX_INTENT: _spec(
            "intent_id session_id session_revision envelope_digest envelope_json lifecycle created_at",
            "intent_id session_id session_revision envelope_digest envelope_json",
            "intent_id",
            json_columns="envelope_json",
            constants={"lifecycle": "inactive"},
            auto_created_at=True,
        ),
        AuxiliaryTable.INBOX_RECEIPT: _spec(
            "receipt_id attempt_id envelope_digest envelope_json lifecycle created_at",
            "receipt_id attempt_id envelope_digest envelope_json",
            "receipt_id",
            json_columns="envelope_json",
            constants={"lifecycle": "inactive"},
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
        AuxiliaryTable.ADMISSION_CASE_PREPARATION: _spec(
            "case_id subject_json evidence_closure_digest delta_preview_digest delta_preview_json lifecycle canonical_effect created_at",
            "case_id subject_json evidence_closure_digest delta_preview_digest delta_preview_json lifecycle",
            "case_id",
            json_columns="subject_json delta_preview_json",
            constants={"canonical_effect": "none"},
            auto_created_at=True,
        ),
        AuxiliaryTable.ADMISSION_OBJECTION: _spec(
            "objection_id case_id objection_json evidence_digest created_at",
            "objection_id case_id objection_json",
            "objection_id",
            json_columns="objection_json",
            auto_created_at=True,
        ),
        AuxiliaryTable.ADMISSION_REVIEW_BINDING: _spec(
            "review_binding_id case_id reviewer_json evidence_digest created_at",
            "review_binding_id case_id reviewer_json evidence_digest",
            "review_binding_id",
            json_columns="reviewer_json",
            auto_created_at=True,
        ),
        AuxiliaryTable.ADMISSION_DECISION_BINDING: _spec(
            "decision_binding_id case_id canonical_pre_digest canonical_post_digest incumbent_decision_digest projection_only created_at",
            "decision_binding_id case_id canonical_pre_digest canonical_post_digest incumbent_decision_digest",
            "decision_binding_id",
            constants={"projection_only": 1},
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
        AuxiliaryTable.CARD13_LIFECYCLE_TRANSITION: _spec(
            "operation_id authorization_digest state_sequence transition_kind transition_at writer_epoch control_snapshot_sha256 expected_project_commit expected_root_digest expected_canonical_authority_digest previous_record_sha256 previous_snapshot_sha256 capability_digest capability_json snapshot_json snapshot_sha256 record_sha256 project_commit_no canonical_effect mathematical_effect created_at",
            "operation_id authorization_digest state_sequence transition_kind transition_at writer_epoch control_snapshot_sha256 expected_project_commit expected_root_digest expected_canonical_authority_digest snapshot_json snapshot_sha256 record_sha256",
            "operation_id state_sequence",
            json_columns="capability_json snapshot_json",
            constants={"canonical_effect": "none", "mathematical_effect": "none"},
            auto_created_at=True,
            auto_project_commit=True,
        ),
        AuxiliaryTable.CARD13_SHADOW_QUALIFICATION_BINDING: _spec(
            "operation_id authorization_digest authorization_json project_id source_commit source_tree_sha256 configuration_digest qualification_plan_digest provider_id provider_profile budget_digest arm_keys_json campaign_epoch_json campaign_observation_sha256 canonical_authority_digest root_identity writer_epoch writer_owner provisioning_capability_digest qualification_scope provider_execution stage_ceiling mission_effect strategy_effect canonical_effect mathematical_effect live_effects_permitted created_at row_digest",
            "operation_id authorization_digest authorization_json project_id source_commit source_tree_sha256 configuration_digest qualification_plan_digest provider_id provider_profile budget_digest arm_keys_json campaign_epoch_json campaign_observation_sha256 canonical_authority_digest root_identity writer_epoch writer_owner provisioning_capability_digest qualification_scope provider_execution stage_ceiling mission_effect strategy_effect canonical_effect mathematical_effect live_effects_permitted created_at row_digest",
            "operation_id",
            json_columns="authorization_json arm_keys_json campaign_epoch_json",
            constants={
                "qualification_scope": "nonsecret",
                "provider_execution": "fake_inert",
                "stage_ceiling": "C13-F",
                "mission_effect": "none",
                "strategy_effect": "none",
                "canonical_effect": "none",
                "mathematical_effect": "none",
                "live_effects_permitted": 0,
            },
        ),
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
    missing = sorted(column for column in spec.required if write.values.get(column) is None)
    if missing:
        raise ValueError(
            f"{write.table.value} auxiliary row is missing columns: {', '.join(missing)}"
        )

    values: dict[str, Any] = {column: write.values.get(column) for column in spec.columns}
    for column, expected in spec.constants.items():
        supplied_value = values.get(column)
        if supplied_value is not None and supplied_value != expected:
            raise ValueError(
                f"{write.table.value}.{column} must remain {expected!r}"
            )
        values[column] = expected
    if spec.auto_created_at and values.get("created_at") is None:
        values["created_at"] = created_at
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
            column == "sha256" or column.endswith("_digest") or column.endswith("_sha256")
        ):
            digest = str(value).casefold()
            if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
                raise ValueError(f"{write.table.value}.{column} must be a SHA-256 hex digest")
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
    if connection.execute(
        "SELECT 1 FROM session_settlement WHERE session_id = ? LIMIT 1",
        (scope.session_id,),
    ).fetchone() is None:
        raise StaleCommandError(
            "resolution requirement source Session has no persisted settlement"
        )
    target_subject = target["subject"]
    if (
        target["subtype"] != "resolution_requirement"
        or target_subject.get("relation_id") != values["relation_id"]
        or target_subject.get("session_id") != scope.session_id
        or target_subject.get("requirement_kind")
        != scope.requirement_kind.value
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


def _resolve_attempt_ingress_replays(
    connection: sqlite3.Connection,
    prepared: Sequence[_PreparedAuxiliary],
    *,
    family: RevisionCommandFamily,
    command_kind: str,
) -> tuple[tuple[_PreparedAuxiliary, ...], frozenset[tuple[AuxiliaryTable, tuple[Any, ...]]]]:
    """Reuse exact immutable ingress rows during the sealed settlement transition.

    A result may first be persisted as inactive ingress and later consumed by
    the separately sealed settlement transition.  The outbox, Attempt
    reference, and inbox rows describe that immutable ingress fact; settlement
    is represented by the SessionSettlement row and Mission/Session revisions,
    not by rewriting those facts.  Only the settlement command may reuse an
    existing ingress row, and every non-generated column must match exactly.
    """

    if (
        family is not RevisionCommandFamily.ATTEMPT
        or command_kind != "attempt_state_transition"
    ):
        return tuple(prepared), frozenset()

    resolved: list[_PreparedAuxiliary] = []
    reused: set[tuple[AuxiliaryTable, tuple[Any, ...]]] = set()
    for item in prepared:
        if item.table not in _ATTEMPT_INGRESS_REPLAY_TABLES:
            resolved.append(item)
            continue
        spec = _AUXILIARY_SPECS[item.table]
        primary_key = tuple(item.values[column] for column in spec.primary_key)
        where_sql = " AND ".join(f"{column} = ?" for column in spec.primary_key)
        columns_sql = ", ".join(spec.columns)
        existing = connection.execute(
            f"SELECT {columns_sql} FROM {item.table.value} WHERE {where_sql}",
            primary_key,
        ).fetchone()
        if existing is None:
            resolved.append(item)
            continue

        existing_values = {
            column: existing[column]
            for column in spec.columns
        }
        comparison_columns = tuple(
            column
            for column in spec.columns
            if not (spec.auto_created_at and column == "created_at")
        )
        mismatched = tuple(
            column
            for column in comparison_columns
            if existing_values[column] != item.values[column]
        )
        if mismatched:
            raise StaleCommandError(
                f"Attempt settlement conflicts with immutable {item.table.value} "
                f"columns: {', '.join(mismatched)}"
            )

        row_payload = {
            "table": item.table.value,
            "values": existing_values,
        }
        resolved.append(
            _PreparedAuxiliary(
                table=item.table,
                values=MappingProxyType(existing_values),
                row_digest=_digest(canonical_json_bytes(row_payload)),
            )
        )
        reused.add((item.table, primary_key))
    return tuple(resolved), frozenset(reused)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _require_text(value: str, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    if "\x00" in value:
        raise ValueError(f"{label} cannot contain a NUL byte")
    return value.strip()


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _object_from_json(text: str) -> Mapping[str, Any]:
    return deep_freeze(loads_strict_json_object(text))


def _typed_command_source_binding(
    family: RevisionCommandFamily,
    source: object,
) -> tuple[str, str]:
    """Return the store-verifiable type and digest of one validated source."""

    if family is RevisionCommandFamily.MISSION:
        from .mission_model import (
            MissionBundle,
            MissionStateTransitionCertificate,
            validate_mission_bundle,
        )

        if type(source) is MissionStateTransitionCertificate:
            source.verify_issued()
            return "mission_state_transition_certificate", source.transition_sha256

        if type(source) is not MissionBundle:
            raise TypeError(
                "Mission commands require an exact MissionBundle or issued transition certificate"
            )
        validated = validate_mission_bundle(deep_thaw(source.document))
        if (
            not validated.ok
            or validated.value is None
            or validated.value.digest_sha256 != source.digest_sha256
        ):
            raise ValueError("Mission command source is not a validated MissionBundle")
        return "mission_bundle", source.digest_sha256

    if family is RevisionCommandFamily.EVIDENCE:
        if type(source) is ClosureManifest:
            source.verify_issued(for_commit=True)
            return "evidence_closure_manifest", source.manifest_sha256
        if type(source) is Card13QualificationEvidenceSource:
            source.verify_issued()
            return "card13_qualification_evidence", source.digest_sha256
        if type(source) is EvidenceItemRevision:
            return (
                "evidence_item_revision",
                _digest(canonical_json_bytes(source.to_payload())),
            )
        if (
            isinstance(source, tuple)
            and len(source) == 2
            and type(source[0]) is EvidenceItemRevision
            and type(source[1]) is EvidenceSecurityDisposition
        ):
            evidence, disposition = source
            disposition.verify_issued()
            directive = disposition.directive
            tombstone = disposition.tombstone
            if (
                tombstone.evidence_id != evidence.evidence_id
                or tombstone.evidence_revision != evidence.revision
                or tombstone.directive_id != directive.directive_id
                or (evidence.evidence_id, evidence.revision)
                not in directive.evidence_references
                or evidence.availability_state != "unavailable"
                or disposition.evidence_payload_sha256
                != _digest(canonical_json_bytes(evidence.to_payload()))
            ):
                raise ValueError("Evidence security disposition objects do not bind exactly")
            return "evidence_security_disposition", _digest(
                canonical_json_bytes(
                    {
                        "evidence": evidence.to_payload(),
                        "directive": {
                            "directive_id": directive.directive_id,
                            "authorization_sha256": directive.authorization_sha256,
                            "reason": directive.reason,
                            "blob_sha256s": list(directive.blob_sha256s),
                            "evidence_references": [
                                list(item) for item in directive.evidence_references
                            ],
                            "lifecycle": directive.lifecycle,
                        },
                        "tombstone": {
                            "tombstone_id": tombstone.tombstone_id,
                            "evidence_id": tombstone.evidence_id,
                            "evidence_revision": tombstone.evidence_revision,
                            "directive_id": tombstone.directive_id,
                            "reason_sha256": tombstone.reason_sha256,
                        },
                    }
                )
            )
        raise TypeError(
            "Evidence commands require an exact ClosureManifest, EvidenceItemRevision, "
            "or issued security-disposition tuple"
        )

    if family is RevisionCommandFamily.ATTEMPT:
        from .attempt_contract import (
            AttemptSettlementTransition,
            ResearchAttemptResultEnvelope,
            ResearchSessionExecutionIntent,
            validate_attempt_result_envelope,
            validate_session_execution_intent,
        )
        if type(source) is AttemptSettlementTransition:
            source.verify_issued()
            intent, result = source.intent, source.result
            source_kind = "attempt_settlement_transition"
            source_digest = source.transition_sha256
        elif (
            isinstance(source, tuple)
            and len(source) == 2
            and type(source[0]) is ResearchSessionExecutionIntent
            and type(source[1]) is ResearchAttemptResultEnvelope
        ):
            intent, result = source
            source_kind = "session_intent_and_attempt_result"
            source_digest = _digest(
                canonical_json_bytes(
                    {
                        "intent_sha256": intent.digest_sha256,
                        "result_sha256": result.digest_sha256,
                    }
                )
            )
        else:
            raise TypeError(
                "Attempt commands require exact intent/result or an issued settlement transition"
            )

        repo_root = Path(__file__).resolve().parents[5]
        validated_intent = validate_session_execution_intent(
            deep_thaw(intent.document), repo_root=repo_root
        )
        if (
            not validated_intent.ok
            or validated_intent.value is None
            or validated_intent.value.digest_sha256 != intent.digest_sha256
        ):
            raise ValueError("Attempt command intent is not contract-valid")
        validated_result = validate_attempt_result_envelope(
            deep_thaw(result.document), repo_root=repo_root, intent=intent
        )
        if (
            not validated_result.ok
            or validated_result.value is None
            or validated_result.value.digest_sha256 != result.digest_sha256
        ):
            raise ValueError("Attempt command result is not contract-valid")
        return source_kind, source_digest

    if family is RevisionCommandFamily.ADMISSION:
        from .admission_preparation import (
            AdmissionCasePreparation,
            AdmissionSimulation,
            preparation_evidence_refs_are_exact_closure_members,
            prepare_admission_case,
        )

        if type(source) is AdmissionCasePreparation:
            validated = prepare_admission_case(deep_thaw(source.document))
            if (
                not validated.ok
                or validated.value is None
                or validated.value.digest_sha256 != source.digest_sha256
            ):
                raise ValueError("Admission source is not a validated preparation")
            return "admission_case_preparation", source.digest_sha256
        if (
            isinstance(source, tuple)
            and len(source) in {2, 3}
            and type(source[0]) is AdmissionCasePreparation
            and type(source[1]) is AdmissionSimulation
        ):
            preparation, simulation = source[:2]
            if not simulation.verify_issued():
                raise ValueError("Admission simulation was not issued by the simulator")
            validated = prepare_admission_case(deep_thaw(preparation.document))
            if (
                not validated.ok
                or validated.value is None
                or validated.value.digest_sha256 != preparation.digest_sha256
            ):
                raise ValueError("Admission source is not a validated preparation")
            if len(source) == 3 and type(source[2]) is not VerifiedEvidenceClosureBundle:
                raise TypeError(
                    "Admission Evidence source must be a store-issued verified closure bundle"
                )
            if len(source) == 3:
                source[2].verify_issued()
            if preparation.document["case_id"] != simulation.case_id:
                raise ValueError("Admission preparation and simulation case IDs differ")
            if len(source) == 3 and not preparation_evidence_refs_are_exact_closure_members(
                preparation, source[2].manifest
            ):
                raise ValueError(
                    "Admission preparation Evidence references are not exact closure members"
                )
            return (
                (
                    "admission_preparation_simulation_and_closure"
                    if len(source) == 3
                    else "admission_preparation_and_simulation"
                ),
                _digest(
                    canonical_json_bytes(
                        {
                            "preparation_sha256": preparation.digest_sha256,
                            "simulation": {
                                "case_id": simulation.case_id,
                                "before_sha256": simulation.before_sha256,
                                "after_sha256": simulation.after_sha256,
                                "changed_pointers": simulation.changed_pointers,
                                "expected_post_state_sha256": (
                                    simulation.expected_post_state_sha256
                                ),
                                "adapter_sha256": simulation.simulation_adapter_sha256,
                                "canonical_write_performed": (
                                    simulation.canonical_write_performed
                                ),
                                "mathematical_effect": simulation.mathematical_effect,
                            },
                            "closure_sha256": (
                                source[2].manifest.manifest_sha256
                                if len(source) == 3
                                else None
                            ),
                        }
                    )
                ),
            )
        raise TypeError(
            "Admission commands require an exact preparation or preparation/simulation tuple"
        )

    if family is RevisionCommandFamily.OPERATOR:
        from .card13_lifecycle import (
            Card13LifecycleAlertSource,
            Card13LifecycleHoldResolutionSource,
        )
        from .workspace_commands import (
            AlertBundle,
            CommandEnvelope,
            CommandValidation,
            validate_operator_command,
        )

        if type(source) is AlertBundle:
            source.verify_issued()
            return "alert_bundle", _digest(canonical_json_bytes(source.to_mapping()))
        if type(source) is Card13LifecycleAlertSource:
            source.verify_issued()
            return "card13_lifecycle_alert", source.digest_sha256
        if type(source) is Card13LifecycleHoldResolutionSource:
            source.verify_issued()
            return "card13_lifecycle_hold_resolution", source.digest_sha256
        if (
            not isinstance(source, tuple)
            or len(source) != 3
            or type(source[0]) is not CommandEnvelope
            or type(source[1]) is not CommandValidation
            or type(source[2]) is not OperatorCommandCapability
        ):
            raise TypeError(
                "Operator persistence requires an issued AlertBundle or exact "
                "command/validation/capability tuple"
            )
        command, validation, capability = source
        capability.verify_issued()
        validation.verify_issued()
        if not validation.accepted or validation.writer_authority_granted:
            raise ValueError(
                "Operator source must be accepted for pre-writer evaluation only"
            )
        expected_validation = validate_operator_command(
            command,
            capability=capability,
        )
        if (
            validation.request_digest != command.request_digest
            or validation.operator_capability_digest != capability.digest_sha256
            or canonical_payload(validation.to_mapping()).sha256
            != canonical_payload(expected_validation.to_mapping()).sha256
        ):
            raise ValueError(
                "Operator validation does not bind the exact command and capability"
            )
        material: dict[str, Any] = {
            "command": command.to_mapping(),
            "validation": validation.to_mapping(),
            "operator_capability_digest": capability.digest_sha256,
        }
        return "operator_command_capability", _digest(canonical_json_bytes(material))

    if family is RevisionCommandFamily.RECOVERY:
        from .workspace_recovery import ExternalReconciliation

        if type(source) is not ExternalReconciliation:
            raise TypeError(
                "Recovery commands require an exact ExternalReconciliation source"
            )
        return "external_reconciliation", _digest(
            canonical_json_bytes(source.to_payload())
        )

    if family is RevisionCommandFamily.COMPATIBILITY:
        from .campaign_compatibility import CampaignObservation

        if type(source) is not CampaignObservation:
            raise TypeError(
                "Compatibility commands require an exact CampaignObservation source"
            )
        return "campaign_observation", source.digest_sha256

    if family is RevisionCommandFamily.CARD11:
        from .card11_activation import Card11ActivationCommandSource

        if type(source) is not Card11ActivationCommandSource:
            raise TypeError(
                "Card11 commands require an exact Card11ActivationCommandSource"
            )
        source.capability.verify_issued()
        return "card11_activation_command_source", source.digest_sha256

    if family is RevisionCommandFamily.CARD13:
        from .card13_lifecycle import Card13LifecycleTransitionSource

        if type(source) is not Card13LifecycleTransitionSource:
            raise TypeError(
                "Card13 commands require an exact Card13LifecycleTransitionSource"
            )
        source.verify_issued()
        return "card13_lifecycle_transition", source.digest_sha256

    raise TypeError("unsupported revision command family")


def _validate_family_scope(
    *,
    family: RevisionCommandFamily,
    source_kind: str,
    command_kind: str,
    writes: Sequence[RevisionWrite],
    auxiliary_writes: Sequence[AuxiliaryWrite],
    evidence_head_advances: Sequence[EvidenceHeadAdvance],
) -> None:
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
            f"{family.value} cannot write identity kinds: {', '.join(forbidden_identities)}"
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
            f"{family.value} cannot write auxiliary tables: {', '.join(forbidden_tables)}"
        )
    if evidence_head_advances and family not in {
        RevisionCommandFamily.EVIDENCE,
        RevisionCommandFamily.CARD11,
    }:
        raise ValueError("only Evidence-owning commands may advance Evidence heads")
    if (
        family is RevisionCommandFamily.EVIDENCE
        and command_kind == "commit_verified_evidence_bundle"
        and source_kind != "evidence_closure_manifest"
    ):
        raise ValueError("verified Evidence commit requires a ClosureManifest source")
    if (
        family is RevisionCommandFamily.EVIDENCE
        and command_kind == "commit_evidence_security_disposition"
        and source_kind != "evidence_security_disposition"
    ):
        raise ValueError(
            "Evidence security disposition requires its exact typed source tuple"
        )
    if (
        family is RevisionCommandFamily.EVIDENCE
        and source_kind == "card13_qualification_evidence"
        and command_kind != "evidence_revision"
    ):
        raise ValueError(
            "Card13 qualification Evidence may only append its exact revision"
        )
    if family is RevisionCommandFamily.OPERATOR:
        if command_kind == "persist_alert_bundle":
            if source_kind not in {"alert_bundle", "card13_lifecycle_alert"}:
                raise ValueError(
                    "alert origination requires its exact issued AlertBundle source"
                )
        elif (
            command_kind == "resolve_a2_hold"
            and source_kind == "card13_lifecycle_hold_resolution"
        ):
            pass
        elif source_kind != "operator_command_capability":
            raise ValueError(
                "operator controls require an exact accepted store-issued capability"
            )
        allowed_operator_rows = {
            "persist_alert_bundle": {
                AuxiliaryTable.ALERT_EVENT,
                AuxiliaryTable.ALERT_SCOPE,
                AuxiliaryTable.ALERT_DELIVERY_INTENT,
                AuxiliaryTable.HOLD,
            },
            "acknowledge_alert": {AuxiliaryTable.ALERT_ACKNOWLEDGEMENT},
            "resolve_a1_hold": {AuxiliaryTable.HOLD_RESOLUTION},
            "resolve_a2_hold": {AuxiliaryTable.HOLD_RESOLUTION},
            "resolve_b_hold": {AuxiliaryTable.HOLD_RESOLUTION},
        }.get(command_kind, set())
        if any(write.table not in allowed_operator_rows for write in auxiliary_writes):
            raise ValueError(
                "operator persistence rows exceed the exact command lifecycle boundary"
            )
    if (
        family is RevisionCommandFamily.ADMISSION
        and command_kind == "persist_admission_preparation_only"
        and source_kind != "admission_preparation_simulation_and_closure"
    ):
        raise ValueError(
            "Admission persistence requires preparation, issued simulation, and Evidence closure"
        )
    if family is RevisionCommandFamily.ATTEMPT:
        required_source_kind = {
            "persist_inactive_attempt_result": "session_intent_and_attempt_result",
            "attempt_state_transition": "attempt_settlement_transition",
        }[command_kind]
        if source_kind != required_source_kind:
            raise ValueError(
                f"{command_kind} requires source kind {required_source_kind}"
            )
    if family is RevisionCommandFamily.MISSION:
        required_source_kind = {
            "persist_validated_inactive_topology": "mission_bundle",
            "mission_state_transition": "mission_state_transition_certificate",
        }[command_kind]
        if source_kind != required_source_kind:
            raise ValueError(
                f"{command_kind} requires source kind {required_source_kind}"
            )
    if family is RevisionCommandFamily.CARD11:
        required_tables = {
            AuxiliaryTable.BLOB,
            AuxiliaryTable.EVIDENCE_ITEM_REVISION,
            AuxiliaryTable.EVIDENCE_BLOB,
            AuxiliaryTable.PROVENANCE_EVENT,
            AuxiliaryTable.INDEPENDENCE_DISCLOSURE,
            AuxiliaryTable.CLOSURE_MANIFEST,
            AuxiliaryTable.CARD11_ACTIVATION_BINDING,
            AuxiliaryTable.CARD11_CAMPAIGN_OBSERVATION,
        }
        if source_kind != "card11_activation_command_source":
            raise ValueError("Card11 activation requires its exact composite source")
        if writes or len(auxiliary_writes) != len(required_tables):
            raise ValueError("Card11 activation has an exact eight-row ceiling")
        if {item.table for item in auxiliary_writes} != required_tables:
            raise ValueError("Card11 activation rows are incomplete or out of scope")
        if len(evidence_head_advances) != 1:
            raise ValueError("Card11 activation requires one Evidence head advance")
    if family is RevisionCommandFamily.CARD13:
        if source_kind != "card13_lifecycle_transition":
            raise ValueError("Card13 lifecycle requires its exact transition source")
        if writes or evidence_head_advances or len(auxiliary_writes) != 1:
            raise ValueError("Card13 lifecycle requires exactly one control transition row")
        if auxiliary_writes[0].table is not AuxiliaryTable.CARD13_LIFECYCLE_TRANSITION:
            raise ValueError("Card13 lifecycle cannot write another auxiliary table")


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
    """Bind the named domain's typed source to this exact command request."""

    if family is RevisionCommandFamily.MISSION:
        from .mission_model import MissionStateTransitionCertificate

        if type(source) is MissionStateTransitionCertificate:
            expected_request = {
                "transition_digest": source.transition_sha256,
                "before_mission_sha256": source.before_mission.digest_sha256,
                "after_mission_sha256": source.after_mission.digest_sha256,
                "transition_kind": source.transition_kind.value,
            }
            if canonical_payload(request).sha256 != canonical_payload(
                expected_request
            ).sha256:
                raise ValueError(
                    "Mission command request does not bind its exact transition certificate"
                )
        elif request.get("bundle_digest") != source_digest:
            raise ValueError("Mission command request does not bind its MissionBundle")
    elif family is RevisionCommandFamily.EVIDENCE:
        if type(source) is ClosureManifest:
            if request.get("closure_id") != source.closure_id:
                raise ValueError("Evidence command request does not bind its closure")
        elif type(source) is Card13QualificationEvidenceSource:
            object_mapping = source.qualification_object.to_mapping()
            object_digest = object_mapping.get(
                "seal_digest", object_mapping.get("barrier_digest")
            )
            if request != {
                "evidence_id": source.evidence.evidence_id,
                "revision": source.evidence.revision,
                "operation_id": source.operation_id,
                "authorization_digest": source.authorization_digest,
                "writer_epoch": source.writer_epoch,
                "qualification_object_sha256": object_digest,
            }:
                raise ValueError(
                    "Card13 Evidence command does not bind its exact qualification source"
                )
            if authorization != {
                "card13_authorization_digest": source.authorization_digest,
                "operation_id": source.operation_id,
                "qualification_scope": "nonsecret",
            }:
                raise ValueError(
                    "Card13 Evidence command authorization differs from its source"
                )
        elif type(source) is EvidenceItemRevision:
            if request.get("evidence_id") != source.evidence_id or request.get(
                "revision"
            ) != source.revision:
                raise ValueError(
                    "Evidence command request does not bind its Evidence revision"
                )
        else:
            evidence, disposition = source
            directive = disposition.directive
            tombstone = disposition.tombstone
            if request != {
                "evidence_id": evidence.evidence_id,
                "revision": evidence.revision,
                "directive_id": directive.directive_id,
                "tombstone_id": tombstone.tombstone_id,
            }:
                raise ValueError(
                    "Evidence security command does not bind its exact disposition"
                )
            if canonical_payload(authorization or {}).sha256 != (
                disposition.authorization_sha256
            ):
                raise ValueError(
                    "Evidence security command authorization does not bind its disposition"
                )
    elif family is RevisionCommandFamily.ATTEMPT:
        from .attempt_contract import AttemptSettlementTransition

        if type(source) is AttemptSettlementTransition:
            intent, result = source.intent, source.result
        else:
            intent, result = source
        if (
            request.get("intent") != intent.digest_sha256
            or request.get("result") != result.digest_sha256
        ):
            raise ValueError("Attempt command request does not bind its exact envelopes")
    elif family is RevisionCommandFamily.ADMISSION:
        preparation = source[0] if isinstance(source, tuple) else source
        if request.get("case_digest") != preparation.digest_sha256:
            raise ValueError("Admission command request does not bind its preparation")
        if isinstance(source, tuple) and len(source) == 3:
            closure_bundle = source[2]
            if (
                closure_bundle.project_id != project_id
                or closure_bundle.root_identity != root_identity
                or closure_bundle.project_commit != expected_project_commit
                or closure_bundle.project_root_digest != expected_root_digest
            ):
                raise ValueError(
                    "Admission closure bundle is stale or belongs to another workspace"
                )
    elif family is RevisionCommandFamily.OPERATOR:
        from .card13_lifecycle import (
            Card13LifecycleAlertSource,
            Card13LifecycleHoldResolutionSource,
        )
        from .workspace_commands import AlertBundle

        if type(source) is AlertBundle:
            if (
                command_kind != "persist_alert_bundle"
                or request != {"alert_bundle_digest": source_digest}
                or source.event.project_id != project_id
            ):
                raise ValueError(
                    "alert origination does not bind its exact issued AlertBundle"
                )
        elif type(source) is Card13LifecycleAlertSource:
            expected_request = {
                "kind": "card13_lifecycle_alert_persistence",
                "source": source.to_mapping(),
                "canonical_effect": "none",
                "mathematical_effect": "none",
            }
            if (
                command_kind != "persist_alert_bundle"
                or canonical_payload(request).sha256
                != canonical_payload(expected_request).sha256
                or source.bundle.event.project_id != project_id
                or authorization
                != {"authorization_digest": source.authorization_digest}
            ):
                raise ValueError(
                    "Card13 alert persistence does not bind its exact lifecycle source"
                )
        elif type(source) is Card13LifecycleHoldResolutionSource:
            expected_request = {
                "kind": "card13_lifecycle_a2_resolution",
                "operation_id": source.operation_id,
                "authorization_digest": source.authorization_digest,
                "fence_generation": source.fence_generation,
                "lifecycle_record_sha256": source.lifecycle_record_sha256,
                "lifecycle_snapshot_sha256": source.lifecycle_snapshot_sha256,
                "payload": {
                    "hold_id": source.hold_id,
                    "alert_id": source.alert_id,
                    "target_scope": list(source.target_scope),
                    "closure_digest": source.closure_digest,
                    "integrity_reconciliation_digest": source.body_mapping()[
                        "integrity_reconciliation_digest"
                    ],
                    "resolution_authorization_digest": (
                        source.resolution_authorization_digest
                    ),
                },
                "target": {
                    "target_kind": "hold",
                    "target_id": source.hold_id,
                    "target_revision": 1,
                },
                "source": source.to_mapping(),
                "source_digest": source.digest_sha256,
                "canonical_effect": "none",
                "mathematical_effect": "none",
            }
            if (
                command_kind != "resolve_a2_hold"
                or canonical_payload(request).sha256
                != canonical_payload(expected_request).sha256
                or authorization
                != {"authorization_digest": source.authorization_digest}
            ):
                raise ValueError(
                    "Card13 A2 resolution does not bind its exact lifecycle source"
                )
        else:
            command, validation, capability = source
            capability.verify_issued()
            validation.verify_issued()
            state = capability.state
            if (
                command_id != command.command_id
                or command_kind != command.kind.value
                or canonical_payload(request).sha256
                != canonical_payload(command.to_mapping()).sha256
            ):
                raise ValueError("Operator persistence does not bind its exact typed command")
            if (
                command.project_id != project_id
                or state.project_id != project_id
                or command.principal.principal_id != actor
                or capability.root_identity != root_identity
                or command.writer_epoch != state.writer_epoch
                or command.expected_project_commit != expected_project_commit
                or state.project_commit != expected_project_commit
                or command.expected_root_digest != expected_root_digest
                or state.root_digest != expected_root_digest
                or command.canonical_authority_digest
                != expected_canonical_authority_digest
                or state.canonical_authority_digest
                != expected_canonical_authority_digest
            ):
                raise ValueError(
                    "Operator persistence source is cross-project, cross-actor, "
                    "cross-root, or stale"
                )
            if (
                command.mission_id != state.mission_id
                or command.mission_revision != state.mission_revision
                or command.authorization_revision != state.authorization_revision
                or command.control_revision != state.control_revision
                or command.target not in state.current_targets
                or command.target != capability.requested_target
                or command.source_view_digest != capability.source_view_digest
                or command.source_view_digest not in state.current_views
                or validation.operator_capability_digest
                != capability.digest_sha256
            ):
                raise ValueError(
                    "Operator persistence source does not bind its current "
                    "Mission/control/target/view capability"
                )
            if canonical_payload(authorization or {}).sha256 != canonical_payload(
                deep_thaw(state.current_authorization)
            ).sha256:
                raise ValueError(
                    "Operator persistence authorization does not bind the current Mission authority"
                )
    elif family is RevisionCommandFamily.RECOVERY:
        if request.get("reconciliation_digest") != source.persisted_state_sha256:
            raise ValueError("Recovery command request does not bind reconciliation state")
    elif family is RevisionCommandFamily.COMPATIBILITY:
        if request.get("observation_digest") != source.digest_sha256:
            raise ValueError("Compatibility command request does not bind its observation")
    elif family is RevisionCommandFamily.CARD11:
        capability = source.capability
        capability.verify_issued()
        expected_request = {
            "operation_id": source.operation_id,
            "activation_plan_digest": source.activation_plan_digest,
            "observation_digest": source.observation.digest_sha256,
            "closure_id": source.closure.closure_id,
            "closure_digest": source.closure.manifest_sha256,
            "evidence_id": source.evidence.evidence_id,
            "evidence_revision": source.evidence.revision,
            "source_blob_sha256": source.blob.sha256,
            "import_manifest_digest": source.import_manifest_digest,
            "canonical_effect": "none",
            "coordination_effect": "none",
            "mathematical_effect": "none",
        }
        if canonical_payload(request).sha256 != canonical_payload(
            expected_request
        ).sha256:
            raise ValueError(
                "Card11 command request does not bind its exact activation source"
            )
        if (
            command_id != capability.command_id
            or command_kind != "activate_campaign_observer"
            or capability.project_id != project_id
            or capability.root_identity != root_identity
            or capability.expected_project_commit != expected_project_commit
            or capability.expected_root_digest != expected_root_digest
            or capability.canonical_authority_digest
            != expected_canonical_authority_digest
            or capability.operation_id != source.operation_id
            or source.observation.card11_binding["source_blob_sha256"]
            != source.blob.sha256
            or source.observation.card11_binding[
                "administrative_evidence_ref"
            ]
            != f"{source.evidence.evidence_id}@{source.evidence.revision}"
            or source.observation.card11_binding[
                "administrative_closure_ref"
            ]
            != source.closure.closure_id
            or source.observation.card11_binding[
                "administrative_closure_sha256"
            ]
            != source.closure.manifest_sha256
        ):
            raise ValueError(
                "Card11 activation source is stale, cross-root, or cross-operation"
            )
    elif family is RevisionCommandFamily.CARD13:
        expected_request = {
            "operation_id": source.snapshot.operation_id,
            "authorization_digest": source.snapshot.authorization_digest,
            "state_sequence": source.snapshot.state_sequence,
            "transition": source.transition,
            "transition_at": source.to_mapping()["transition_at"],
            "writer_epoch": source.writer_epoch,
            "control_snapshot_sha256": source.control_snapshot.digest_sha256,
            "expected_project_commit": source.control_snapshot.project_commit,
            "expected_root_digest": source.control_snapshot.root_digest,
            "expected_canonical_authority_digest": (
                source.control_snapshot.canonical_authority_digest
            ),
            "previous_record_sha256": source.previous_record_sha256,
            "previous_snapshot_sha256": source.to_mapping()[
                "previous_snapshot_sha256"
            ],
            "capability_digest": source.to_mapping()["capability_digest"],
            "capability": source.to_mapping()["capability"],
            "snapshot_sha256": source.snapshot.digest_sha256,
            "record_sha256": source.record_sha256,
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }
        if (
            command_kind != "persist_card13_lifecycle_transition"
            or canonical_payload(request).sha256
            != canonical_payload(expected_request).sha256
            or canonical_payload(authorization or {}).sha256
            != canonical_payload(
                {"authorization_digest": source.snapshot.authorization_digest}
            ).sha256
        ):
            raise ValueError(
                "Card13 lifecycle command does not bind its exact transition source"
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
                raise ValueError("MissionBundle persistence projection has duplicate IDs")
            records[key] = record
    return MappingProxyType(records)


def _mission_bundle_snapshot_material(source: object) -> tuple[str, str]:
    """Return one exact canonical full-Mission snapshot for store CAS authority."""

    payload = canonical_payload(deep_thaw(source.document))
    if payload.sha256 != source.digest_sha256:
        raise ValueError("MissionBundle snapshot digest is stale")
    return payload.sha256, payload.text


def _load_current_mission_bundle_snapshot(
    connection: sqlite3.Connection,
    *,
    project_id: str,
) -> tuple[object, str]:
    """Load and validate the one current complete Mission snapshot."""

    row = connection.execute(
        "SELECT project_commit_no, project_id, bundle_digest, bundle_json, "
        "source_kind, created_at, row_digest FROM mission_bundle_snapshot "
        "ORDER BY project_commit_no DESC LIMIT 1"
    ).fetchone()
    if row is None:
        raise StaleCommandError(
            "operator command capability requires a current Mission snapshot"
        )
    values = {column: row[column] for column in _MISSION_SNAPSHOT_DIGEST_COLUMNS}
    if _row_digest("mission_bundle_snapshot", values) != str(row["row_digest"]):
        raise WorkspaceIntegrityError("Mission snapshot full-row digest mismatch")
    document = loads_strict_json_object(str(row["bundle_json"]))
    payload = canonical_payload(document)
    if (
        payload.text != str(row["bundle_json"])
        or payload.sha256 != str(row["bundle_digest"])
        or str(row["project_id"]) != project_id
    ):
        raise WorkspaceIntegrityError(
            "current Mission snapshot payload/project binding is invalid"
        )
    from .mission_model import validate_mission_bundle

    validated = validate_mission_bundle(document)
    if (
        not validated.ok
        or validated.value is None
        or validated.value.digest_sha256 != payload.sha256
    ):
        raise WorkspaceIntegrityError(
            "current Mission snapshot is not a validated MissionBundle"
        )
    return validated.value, payload.sha256


def _requirement_relation_id(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise WorkspaceIntegrityError("resolution-requirement reference is not an object")
    relation_id = value.get("relation_id")
    if not isinstance(relation_id, str) or not relation_id:
        raise WorkspaceIntegrityError("resolution-requirement reference has no relation ID")
    return relation_id


def _select_research_control_mission(
    document: Mapping[str, Any],
) -> Mapping[str, Any]:
    missions = tuple(document.get("missions", ()))
    effective = tuple(item for item in missions if item["effective"])
    if len(effective) == 1:
        return effective[0]
    if len(missions) == 1:
        return missions[0]
    if not missions:
        raise StaleCommandError("research control requires one Mission")
    raise WorkspaceIntegrityError(
        "research-control Mission selection is ambiguous without one effective Mission"
    )


def _research_control_context_record(
    *,
    context: Mapping[str, Any],
    session: Mapping[str, Any],
    mission: Mapping[str, Any],
    current_canonical_baseline_sha256: str,
    branch_by_id: Mapping[str, Mapping[str, Any]],
    strategy_by_id: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    bound_heads: dict[str, Any] = {
        "canonical_baseline_sha256": context["canonical_baseline_sha256"],
        "mission_revision": context["mission_revision"],
    }
    current_heads: dict[str, Any] = {
        "canonical_baseline_sha256": current_canonical_baseline_sha256,
        "mission_revision": mission["revision"],
    }
    if session["topology"] == "branch_work":
        branch = branch_by_id.get(str(session["branch_id"]))
        strategy = strategy_by_id.get(str(session["strategy_id"]))
        bound_heads.update(
            {
                "branch_revision": context["branch_revision"],
                "strategy_revision": context["strategy_revision"],
                "ready_unit_digest": context["ready_unit_digest"],
            }
        )
        if branch is not None:
            current_heads["branch_revision"] = branch["revision"]
        if strategy is not None:
            current_heads.update(
                {
                    "strategy_revision": strategy["revision"],
                    "ready_unit_digest": strategy["decision_capsule_sha256"],
                }
            )
    requirement_id = _requirement_relation_id(
        context.get("resolution_requirement_ref")
    )
    if requirement_id is not None:
        bound_heads["resolution_requirement_relation"] = requirement_id
        current_heads["resolution_requirement_relation"] = requirement_id
    return {
        "context_id": context["context_id"],
        "session_id": session["session_id"],
        "topology": session["topology"],
        "bound_heads": bound_heads,
        "current_heads": current_heads,
        "invalidation_keys": sorted(bound_heads),
    }


def _research_control_relation_records(
    connection: sqlite3.Connection,
    *,
    session_ids: set[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    requirements: list[dict[str, Any]] = []
    satisfactions: list[dict[str, Any]] = []
    for row in connection.execute(
        "SELECT relation_id, source_evidence_id, source_revision, "
        "target_evidence_id, target_revision, relation_kind, scope_json "
        "FROM evidence_relation ORDER BY relation_id"
    ):
        relation_kind = str(row["relation_kind"])
        if relation_kind == "resolution_requirement":
            try:
                scope = ResolutionRequirementScope.from_payload(
                    loads_strict_json_object(str(row["scope_json"]))
                )
            except (TypeError, ValueError) as exc:
                raise WorkspaceIntegrityError(
                    "persisted resolution-requirement scope is invalid"
                ) from exc
            if scope.session_id not in session_ids:
                continue
            requirements.append(
                {
                    "requirement_id": str(row["relation_id"]),
                    "session_id": scope.session_id,
                    "requirement_kind": scope.requirement_kind.value,
                    "source_evidence_ref": (
                        f"{row['source_evidence_id']}@{int(row['source_revision'])}"
                    ),
                    "target_evidence_ref": (
                        f"{row['target_evidence_id']}@{int(row['target_revision'])}"
                    ),
                    "authored_trigger_basis": deep_thaw(scope.authored_trigger_basis),
                    "subject_scope": deep_thaw(scope.subject_scope),
                }
            )
        elif relation_kind == "consumer_use":
            raw_scope = loads_strict_json(str(row["scope_json"]))
            if not isinstance(raw_scope, Mapping):
                continue
            try:
                scope = ResolutionRequirementSatisfactionScope.from_payload(
                    raw_scope
                )
            except ValueError:
                continue
            satisfactions.append(
                {
                    "satisfaction_id": str(row["relation_id"]),
                    "requirement_id": scope.requirement_relation_id,
                    "consumer_evidence_ref": (
                        f"{row['source_evidence_id']}@{int(row['source_revision'])}"
                    ),
                    "target_evidence_ref": (
                        f"{row['target_evidence_id']}@{int(row['target_revision'])}"
                    ),
                    "satisfaction_scope": scope.to_payload(),
                }
            )
    retained_requirement_ids = {item["requirement_id"] for item in requirements}
    satisfactions = [
        item
        for item in satisfactions
        if item["requirement_id"] in retained_requirement_ids
    ]
    return requirements, satisfactions


_PURPORTED_COMPLETE_EVIDENCE_PREFIX = "evidence:purported-complete:"
_PURPORTED_COMPLETE_ALERT_PREFIX = "alert:purported-complete:"
_PURPORTED_COMPLETE_ARTIFACT_ROLE = "purported_complete_route_artifact"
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


def _validated_purported_complete_evidence(
    connection: sqlite3.Connection,
    *,
    evidence_id: str,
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
    route_ids = purported_complete_route_ids(package_sha256)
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
            "WHERE evidence_id = ? AND evidence_revision = 1 ORDER BY ordinal",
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
        "SELECT root_kind, root_digest, members_json, contract_json "
        "FROM closure_manifest WHERE closure_id = ?",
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
        != canonical_json_bytes(
            [member.to_payload() for member in manifest.members]
        )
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
    metadata = connection.execute(
        "SELECT canonical_authority_digest FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    if metadata is None or (
        canonical_payload(manifest.canonical_pre_state).sha256
        != str(metadata["canonical_authority_digest"])
    ):
        raise WorkspaceIntegrityError(
            "purported-complete-route closure has stale canonical pre-state"
        )
    return {
        "package_sha256": package_sha256,
        "route_ids": route_ids,
        "evidence_payload_sha256": str(row["payload_digest"]),
        "artifact_sha256": artifact_digest,
        "candidate_id": candidate_id,
        "claimed_scope": tuple(claimed_scope),
        "closure_manifest_sha256": manifest.manifest_sha256,
    }


def _research_control_a1_intakes(
    connection: sqlite3.Connection,
) -> list[dict[str, Any]]:
    intakes: list[dict[str, Any]] = []
    for row in connection.execute(
        "SELECT h.evidence_id "
        "FROM evidence_item_head h JOIN evidence_item_revision r "
        "ON r.evidence_id = h.evidence_id AND r.revision = h.revision "
        "WHERE r.subtype = 'purported_complete_route' ORDER BY h.evidence_id"
    ):
        evidence_id = str(row["evidence_id"])
        validated = _validated_purported_complete_evidence(
            connection,
            evidence_id=evidence_id,
        )
        route_ids = validated["route_ids"]
        intakes.append(
            {
                "intake_id": route_ids.intake_id,
                "evidence_commit_sha256": validated[
                    "evidence_payload_sha256"
                ],
                "expected_hold_id": route_ids.hold_id,
            }
        )
    package_digests = {
        str(item["intake_id"]).removeprefix("intake:purported-complete:")
        for item in intakes
    }
    for row in connection.execute(
        "SELECT alert_id FROM alert_event "
        "WHERE alert_id LIKE 'alert:purported-complete:%' ORDER BY alert_id"
    ):
        alert_id = str(row["alert_id"])
        package_sha256 = alert_id.removeprefix(_PURPORTED_COMPLETE_ALERT_PREFIX)
        if (
            re.fullmatch(r"[0-9a-f]{64}", package_sha256) is None
            or purported_complete_route_ids(package_sha256).alert_id != alert_id
            or package_sha256 not in package_digests
        ):
            raise WorkspaceIntegrityError(
                "purported-complete-route A1 alert is orphaned from verified Evidence"
            )
    return intakes


def _research_control_source_document(
    connection: sqlite3.Connection,
    *,
    metadata: sqlite3.Row,
    mission_bundle: object,
) -> dict[str, Any]:
    document = mission_bundle.document
    if document.get("schema_version") != 3:
        raise StaleCommandError(
            "research-control projection requires a current Mission schema-v3 snapshot"
        )
    mission = _select_research_control_mission(document)
    mission_id = str(mission["mission_id"])
    strategies = tuple(
        item for item in document["strategies"] if item["mission_id"] == mission_id
    )
    strategy_by_id = {str(item["strategy_id"]): item for item in strategies}
    branch_by_id = {
        str(item["branch_id"]): item for item in document["branches"]
    }
    sessions = tuple(
        item for item in document["sessions"] if item["mission_id"] == mission_id
    )
    context_by_id = {
        str(item["context_id"]): item for item in document["contexts"]
    }
    authority = loads_strict_json_object(str(metadata["canonical_authority_json"]))
    current_canonical_baseline_sha256 = authority.get("canonical_state_sha256")
    if not isinstance(current_canonical_baseline_sha256, str) or not re.fullmatch(
        r"[0-9a-f]{64}", current_canonical_baseline_sha256
    ):
        raise WorkspaceIntegrityError(
            "canonical authority has no current canonical-state SHA-256"
        )
    projected_contexts: list[dict[str, Any]] = []
    for session in sessions:
        context = context_by_id.get(str(session["context_id"]))
        if context is None:
            raise WorkspaceIntegrityError(
                "research-control Session has no current Context"
            )
        projected_contexts.append(
            _research_control_context_record(
                context=context,
                session=session,
                mission=mission,
                current_canonical_baseline_sha256=current_canonical_baseline_sha256,
                branch_by_id=branch_by_id,
                strategy_by_id=strategy_by_id,
            )
        )

    session_ids = {str(item["session_id"]) for item in sessions}
    requirements, satisfactions = _research_control_relation_records(
        connection,
        session_ids=session_ids,
    )
    projected_holds: dict[str, dict[str, Any]] = {}
    for hold in document["holds"]:
        if str(hold["session_id"]) not in session_ids:
            continue
        projected_holds[str(hold["hold_id"])] = {
            "hold_id": str(hold["hold_id"]),
            "mission_id": mission_id,
            "session_id": str(hold["session_id"]),
            "status": str(hold["status"]),
            "reason": str(hold["reason"]),
        }
    for row in connection.execute(
        "SELECT h.hold_id, h.lifecycle, e.severity, "
        "EXISTS(SELECT 1 FROM hold_resolution r WHERE r.hold_id = h.hold_id) AS resolved "
        "FROM hold h JOIN alert_event e ON e.alert_id = h.alert_id "
        "ORDER BY h.hold_id"
    ):
        hold_id = str(row["hold_id"])
        persisted = {
            "hold_id": hold_id,
            "mission_id": mission_id,
            "session_id": None,
            "status": (
                "released"
                if bool(row["resolved"]) or str(row["lifecycle"]) != "open"
                else "active"
            ),
            "reason": f"alert:{row['severity']}",
        }
        previous = projected_holds.get(hold_id)
        if previous is not None and canonical_json_bytes(previous) != canonical_json_bytes(
            persisted
        ):
            raise WorkspaceIntegrityError(
                "Mission and alert-control holds disagree in research-control projection"
            )
        projected_holds[hold_id] = persisted

    lifecycle = str(metadata["lifecycle"])
    recovery_mode = lifecycle in {
        "recovering",
        "verified_read_only",
        "takeover_pending",
        "blocked_read_only",
    }
    return {
        "schema_version": 1,
        "kind": "research_control_source_snapshot",
        "authority_class": "non_authoritative",
        "mathematical_effect": "none",
        "project_id": str(metadata["project_id"]),
        "project_commit": int(metadata["current_project_commit"]),
        "root_digest": str(metadata["current_root_digest"]),
        "canonical_authority_digest": str(metadata["canonical_authority_digest"]),
        "mission": {
            "mission_id": mission_id,
            "lifecycle": str(mission["lifecycle"]),
            "effective": bool(mission["effective"]),
            "unresolved_decision_bundle_ceiling": int(
                mission["unresolved_decision_bundle_ceiling"]
            ),
        },
        "strategies": [
            {
                "strategy_id": str(strategy["strategy_id"]),
                "mission_id": mission_id,
                "branch_id": str(strategy["branch_id"]),
                "lifecycle": str(strategy["lifecycle"]),
                "is_current": bool(strategy["is_current"]),
                "attention_state": str(strategy["attention_state"]),
                "selected_action": str(
                    strategy["decision_capsule"]["selected_action"]
                ),
                "rationale": str(
                    strategy["decision_capsule"]["concise_rationale"]
                ),
                "ready_unit": (
                    {
                        "ready_unit_ref": str(
                            strategy["decision_capsule"]["selected_ready_unit"][
                                "exact_reference"
                            ]
                        ),
                        "digest_sha256": str(strategy["decision_capsule_sha256"]),
                        "session_function": str(
                            strategy["decision_capsule"]["selected_ready_unit"][
                                "unit_kind"
                            ]
                        ),
                        "bound_requirement_id": _requirement_relation_id(
                            strategy["decision_capsule"]["selected_ready_unit"].get(
                                "resolution_requirement_ref"
                            )
                        ),
                    }
                    if strategy["decision_capsule"]["selected_ready_unit"] is not None
                    else None
                ),
                "no_unit_reason": strategy["decision_capsule"][
                    "exact_no_unit_reason"
                ],
            }
            for strategy in sorted(strategies, key=lambda item: item["strategy_id"])
        ],
        "contexts": projected_contexts,
        "sessions": [
            {
                "session_id": str(session["session_id"]),
                "mission_id": mission_id,
                "context_id": str(session["context_id"]),
                "topology": str(session["topology"]),
                "session_function": str(session["session_function"]),
                "branch_id": session["branch_id"],
                "strategy_id": session["strategy_id"],
                "ready_unit_digest": session["ready_unit_digest"],
                "bound_requirement_id": _requirement_relation_id(
                    session.get("resolution_requirement_ref")
                ),
                "lifecycle": str(session["lifecycle"]),
            }
            for session in sorted(sessions, key=lambda item: item["session_id"])
        ],
        "settlements": [
            {
                "settlement_id": str(item["settlement_id"]),
                "session_id": str(item["session_id"]),
            }
            for item in sorted(
                document["settlements"], key=lambda item: item["settlement_id"]
            )
            if str(item["session_id"]) in session_ids
        ],
        "resolution_requirements": requirements,
        "satisfaction_uses": satisfactions,
        "holds": [projected_holds[key] for key in sorted(projected_holds)],
        "reservations": [
            {
                "reservation_id": str(item["reservation_id"]),
                "session_id": str(item["session_id"]),
                "resource_kind": str(item["resource_kind"]),
                "amount": item["amount"],
                "status": str(item["status"]),
            }
            for item in sorted(
                document["reservations"], key=lambda item: item["reservation_id"]
            )
            if str(item["session_id"]) in session_ids
        ],
        "a1_intakes": _research_control_a1_intakes(connection),
        "launch_control": {
            "adapter_state": "inactive",
            "recovery_mode": recovery_mode,
            "explicit_resume_authorized": False,
        },
    }


def _card13_lifecycle_heads(
    connection: sqlite3.Connection,
) -> tuple[Mapping[str, Any], ...]:
    """Verify every Card13 domain-chain row and return exact operation heads."""

    heads_by_operation: dict[str, Mapping[str, Any]] = {}
    prior_by_operation: dict[
        str, tuple[int, str, str, str, Mapping[str, Any]]
    ] = {}
    lifecycle_rows = tuple(connection.execute(
        "SELECT operation_id, authorization_digest, state_sequence, "
        "transition_kind, transition_at, writer_epoch, control_snapshot_sha256, "
        "expected_project_commit, expected_root_digest, "
        "expected_canonical_authority_digest, previous_record_sha256, "
        "previous_snapshot_sha256, capability_digest, capability_json, snapshot_json, "
        "snapshot_sha256, record_sha256, project_commit_no "
        "FROM card13_lifecycle_transition ORDER BY operation_id, state_sequence"
    ))
    authorization_mapping = (
        _card13_nonsecret_qualification_binding(connection)["authorization"]
        if lifecycle_rows
        else None
    )
    for row in lifecycle_rows:
        try:
            snapshot = loads_strict_json_object(str(row["snapshot_json"]))
            capability = (
                loads_strict_json_object(str(row["capability_json"]))
                if row["capability_json"] is not None
                else None
            )
        except (TypeError, ValueError) as exc:
            raise WorkspaceIntegrityError(
                "persisted Card13 lifecycle snapshot is not strict JSON"
            ) from exc
        operation_id = str(row["operation_id"])
        authorization_digest = str(row["authorization_digest"])
        state_sequence = int(row["state_sequence"])
        snapshot_sha256 = str(row["snapshot_sha256"])
        record_sha256 = str(row["record_sha256"])
        project_commit_no = int(row["project_commit_no"])
        prior = prior_by_operation.get(operation_id)
        if prior is None:
            chain_valid = (
                state_sequence == 1
                and row["previous_record_sha256"] is None
                and row["previous_snapshot_sha256"] is None
            )
        else:
            chain_valid = (
                state_sequence == prior[0] + 1
                and authorization_digest == prior[1]
                and row["previous_record_sha256"] == prior[2]
                and row["previous_snapshot_sha256"] == prior[3]
            )
        record_material = {
            "kind": "card13_lifecycle_transition",
            "operation_id": operation_id,
            "authorization_digest": authorization_digest,
            "state_sequence": state_sequence,
            "transition": str(row["transition_kind"]),
            "transition_at": str(row["transition_at"]),
            "writer_epoch": int(row["writer_epoch"]),
            "control_snapshot_sha256": str(row["control_snapshot_sha256"]),
            "expected_project_commit": int(row["expected_project_commit"]),
            "expected_root_digest": str(row["expected_root_digest"]),
            "expected_canonical_authority_digest": str(
                row["expected_canonical_authority_digest"]
            ),
            "previous_record_sha256": row["previous_record_sha256"],
            "previous_snapshot_sha256": row["previous_snapshot_sha256"],
            "capability_digest": row["capability_digest"],
            "capability": capability,
            "snapshot": snapshot,
            "snapshot_sha256": snapshot_sha256,
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }
        if (
            not chain_valid
            or canonical_payload(snapshot).sha256 != snapshot_sha256
            or canonical_payload(record_material).sha256 != record_sha256
            or snapshot.get("operation_id") != operation_id
            or snapshot.get("authorization_digest") != authorization_digest
            or snapshot.get("state_sequence") != state_sequence
        ):
            raise WorkspaceIntegrityError(
                "persisted Card13 lifecycle domain chain is internally inconsistent"
            )
        from .card13_lifecycle import (
            Card13LifecycleError,
            _validate_persisted_card13_lifecycle_delta,
        )

        try:
            _validate_persisted_card13_lifecycle_delta(
                prior[4] if prior is not None else None,
                snapshot,
                transition=str(row["transition_kind"]),
                capability_digest=(
                    str(row["capability_digest"])
                    if row["capability_digest"] is not None
                    else None
                ),
                authorization_mapping=authorization_mapping,
                capability_mapping=capability,
                transition_at=str(row["transition_at"]),
            )
        except Card13LifecycleError as exc:
            raise WorkspaceIntegrityError(
                "persisted Card13 lifecycle legal transition is invalid"
            ) from exc
        command_id = (
            f"card13.lifecycle.{operation_id}.{state_sequence}.{record_sha256}"
        )
        expected_project_commit = int(row["expected_project_commit"])
        before_commit = connection.execute(
            "SELECT root_digest, canonical_authority_digest FROM project_commit "
            "WHERE commit_no = ?",
            (expected_project_commit,),
        ).fetchone()
        committed = connection.execute(
            "SELECT command_id, canonical_authority_digest FROM project_commit "
            "WHERE commit_no = ?",
            (project_commit_no,),
        ).fetchone()
        journal = connection.execute(
            "SELECT project_commit_no, writer_epoch FROM transition_journal "
            "WHERE command_id = ?",
            (command_id,),
        ).fetchone()
        result = connection.execute(
            "SELECT project_commit_no, writer_epoch FROM command_result "
            "WHERE command_id = ?",
            (command_id,),
        ).fetchone()
        if (
            project_commit_no != expected_project_commit + 1
            or before_commit is None
            or str(before_commit["root_digest"]) != str(row["expected_root_digest"])
            or str(before_commit["canonical_authority_digest"])
            != str(row["expected_canonical_authority_digest"])
            or committed is None
            or str(committed["command_id"]) != command_id
            or str(committed["canonical_authority_digest"])
            != str(row["expected_canonical_authority_digest"])
            or journal is None
            or int(journal["project_commit_no"]) != project_commit_no
            or int(journal["writer_epoch"]) != int(row["writer_epoch"])
            or result is None
            or int(result["project_commit_no"]) != project_commit_no
            or int(result["writer_epoch"]) != int(row["writer_epoch"])
        ):
            raise WorkspaceIntegrityError(
                "persisted Card13 transition is not bound to its historical command"
            )
        head = deep_freeze(
            {
                "operation_id": operation_id,
                "authorization_digest": authorization_digest,
                "state_sequence": state_sequence,
                "snapshot": snapshot,
                "snapshot_sha256": snapshot_sha256,
                "record_sha256": record_sha256,
            }
        )
        heads_by_operation[operation_id] = head
        prior_by_operation[operation_id] = (
            state_sequence,
            authorization_digest,
            record_sha256,
            snapshot_sha256,
            snapshot,
        )
    return tuple(heads_by_operation[key] for key in sorted(heads_by_operation))


def _card11_research_control_source_document(
    connection: sqlite3.Connection,
    *,
    metadata: sqlite3.Row,
) -> dict[str, Any]:
    """Derive the one Campaign-owned, zero-Mission control source."""

    bindings = tuple(
        connection.execute(
            "SELECT * FROM card11_activation_binding ORDER BY operation_id"
        )
    )
    observations = tuple(
        connection.execute(
            "SELECT * FROM card11_campaign_observation ORDER BY operation_id"
        )
    )
    if len(bindings) != 1 or len(observations) != 1:
        raise WorkspaceIntegrityError(
            "Card11 research control requires one exact activation observation"
        )
    binding, observation = bindings[0], observations[0]
    if (
        str(binding["operation_id"]) != str(observation["operation_id"])
        or str(binding["observation_digest"])
        != str(observation["observation_digest"])
        or str(binding["closure_id"]) != str(observation["closure_id"])
        or str(binding["source_blob_sha256"])
        != str(observation["source_blob_sha256"])
        or str(binding["canonical_effect"]) != "none"
        or str(binding["coordination_effect"]) != "none"
        or str(binding["mathematical_effect"]) != "none"
    ):
        raise WorkspaceIntegrityError(
            "Card11 activation binding and Campaign observation disagree"
        )
    observation_document = loads_strict_json_object(
        str(observation["observation_json"])
    )
    observation_payload = canonical_payload(observation_document)
    if (
        observation_payload.text != str(observation["observation_json"])
        or observation_payload.sha256 != str(observation["observation_digest"])
    ):
        raise WorkspaceIntegrityError(
            "Card11 Campaign observation payload digest mismatch"
        )
    authority = loads_strict_json_object(
        str(metadata["canonical_authority_json"])
    )
    canonical_state_sha256 = authority.get("canonical_state_sha256")
    if not isinstance(canonical_state_sha256, str) or not re.fullmatch(
        r"[0-9a-f]{64}", canonical_state_sha256
    ):
        raise WorkspaceIntegrityError(
            "Card11 canonical authority has no canonical-state SHA-256"
        )
    lifecycle = str(metadata["lifecycle"])
    if lifecycle not in {"active", "quiesced", "blocked_read_only"}:
        raise WorkspaceIntegrityError(
            "Card11 research control is unavailable in this lifecycle"
        )
    return {
        "schema_version": CARD11_RESEARCH_CONTROL_SOURCE_SCHEMA_VERSION,
        "kind": "research_control_source_snapshot",
        "authority_class": "non_authoritative",
        "mathematical_effect": "none",
        "coordination_owner": "campaign_v4",
        "operating_mode": "pre_cutover_observer",
        "workspace_lifecycle": lifecycle,
        "project_id": str(metadata["project_id"]),
        "project_commit": int(metadata["current_project_commit"]),
        "root_digest": str(metadata["current_root_digest"]),
        "canonical_authority_digest": str(
            metadata["canonical_authority_digest"]
        ),
        "campaign_observation_sha256": str(
            observation["observation_digest"]
        ),
        "administrative_closure_sha256": str(binding["closure_digest"]),
        "mission": None,
        "strategies": [],
        "contexts": [],
        "sessions": [],
        "settlements": [],
        "resolution_requirements": [],
        "satisfaction_uses": [],
        "holds": [],
        "reservations": [],
        "a1_intakes": [],
        "program_portfolio_source": {
            "program_id": "compatibility.theta_stieltjes",
            "program_kind": "incumbent_compatibility_projection",
            "first_dependency_gap_ref": "T-001",
            "active_target_ref": "T-001",
            "proof_status": "incomplete",
            "source_sha256": canonical_state_sha256,
        },
        "launch_control": {
            "adapter_state": "inactive",
            "recovery_mode": lifecycle == "blocked_read_only",
            "explicit_resume_authorized": False,
        },
    }


def _card13_nonsecret_research_control_source_document(
    connection: sqlite3.Connection,
    *,
    metadata: sqlite3.Row,
) -> dict[str, Any]:
    """Derive the one synthetic, disposable Card13 A-F control premise."""

    binding = _card13_nonsecret_qualification_binding(
        connection,
        metadata=metadata,
    )
    return {
        "schema_version": CARD13_NONSECRET_RESEARCH_CONTROL_SOURCE_SCHEMA_VERSION,
        "kind": "research_control_source_snapshot",
        "authority_class": "non_authoritative",
        "mathematical_effect": "none",
        "project_id": str(metadata["project_id"]),
        "project_commit": int(metadata["current_project_commit"]),
        "root_digest": str(metadata["current_root_digest"]),
        "canonical_authority_digest": str(
            metadata["canonical_authority_digest"]
        ),
        "operating_mode": "card13_nonsecret_qualification",
        "workspace_lifecycle": str(metadata["lifecycle"]),
        "coordination_basis": {
            "kind": "card13_nonsecret_synthetic_campaign_premise",
            "campaign_epoch": deep_thaw(binding["campaign_epoch"]),
            "campaign_observation_sha256": str(
                binding["campaign_observation_sha256"]
            ),
            "premise_scope": "disposable_software_only",
        },
        "qualification_binding": {
            "operation_id": str(binding["operation_id"]),
            "authorization_digest": str(binding["authorization_digest"]),
            "source_commit": str(binding["source_commit"]),
            "source_tree_sha256": str(binding["source_tree_sha256"]),
            "configuration_digest": str(binding["configuration_digest"]),
            "qualification_plan_digest": str(
                binding["qualification_plan_digest"]
            ),
            "provider_id": str(binding["provider_id"]),
            "provider_profile": str(binding["provider_profile"]),
            "budget_digest": str(binding["budget_digest"]),
            "arm_keys": list(binding["arm_keys"]),
            "binding_sha256": str(binding["row_digest"]),
            "qualification_scope": str(binding["qualification_scope"]),
            "provider_execution": str(binding["provider_execution"]),
            "stage_ceiling": str(binding["stage_ceiling"]),
            "mission_effect": str(binding["mission_effect"]),
            "strategy_effect": str(binding["strategy_effect"]),
            "canonical_effect": str(binding["canonical_effect"]),
            "mathematical_effect": str(binding["mathematical_effect"]),
            "live_effects_permitted": bool(binding["live_effects_permitted"]),
        },
        "mission": None,
        "strategies": [],
        "contexts": [],
        "sessions": [],
        "settlements": [],
        "resolution_requirements": [],
        "satisfaction_uses": [],
        "holds": [],
        "reservations": [],
        "a1_intakes": [],
        "launch_control": {
            "adapter_state": "inactive",
            "recovery_mode": False,
            "explicit_resume_authorized": False,
        },
    }


def _mission_reservation_projection(
    source: object,
    *,
    command_id: str,
) -> Mapping[str, Mapping[str, Any]]:
    """Project the exact durable Reservation rows from one MissionBundle."""

    sessions = {
        str(item["session_id"]): item for item in source.document.get("sessions", ())
    }
    projected: dict[str, Mapping[str, Any]] = {}
    for reservation in source.document.get("reservations", ()):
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
            "command_id": command_id,
        }
    return MappingProxyType(projected)


def _mission_reservation_state_projection(
    document: Mapping[str, Any],
) -> Mapping[str, Mapping[str, Any]]:
    """Project the durable semantic Reservation state, excluding write metadata."""

    sessions = {
        str(item["session_id"]): item for item in document.get("sessions", ())
    }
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


def _require_current_mission_bundle_snapshot(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    before_digest: str | None,
    before_json: str | None,
    after_digest: str | None,
) -> None:
    """CAS one transition against the store-owned complete Mission snapshot."""

    if after_digest is None:
        return
    current = connection.execute(
        "SELECT project_commit_no, project_id, bundle_digest, bundle_json, "
        "source_kind, created_at, row_digest FROM mission_bundle_snapshot "
        "ORDER BY project_commit_no DESC LIMIT 1"
    ).fetchone()
    if before_digest is None:
        if current is not None:
            raise StaleCommandError(
                "initial Mission topology cannot replace an existing Mission snapshot"
            )
        return
    if before_json is None or current is None:
        raise StaleCommandError("Mission transition has no current store snapshot")
    current_values = {
        column: current[column] for column in _MISSION_SNAPSHOT_DIGEST_COLUMNS
    }
    if _row_digest("mission_bundle_snapshot", current_values) != str(
        current["row_digest"]
    ):
        raise WorkspaceIntegrityError("Mission snapshot full-row digest mismatch")
    current_document = loads_strict_json_object(str(current["bundle_json"]))
    current_payload = canonical_payload(current_document)
    if (
        current_payload.text != str(current["bundle_json"])
        or current_payload.sha256 != str(current["bundle_digest"])
    ):
        raise WorkspaceIntegrityError("Mission snapshot payload digest mismatch")
    if (
        str(current["project_id"]) != project_id
        or str(current["bundle_digest"]) != before_digest
        or str(current["bundle_json"]) != before_json
    ):
        raise StaleCommandError(
            "Mission transition before-state is not the exact current store snapshot"
        )
    expected_reservations = _mission_reservation_state_projection(
        loads_strict_json_object(before_json)
    )
    stored_reservations = _stored_reservation_state_projection(connection)
    if canonical_payload(expected_reservations).sha256 != canonical_payload(
        stored_reservations
    ).sha256:
        raise StaleCommandError(
            "Mission transition before-state does not match durable Reservation state"
        )


def _insert_mission_bundle_snapshot(
    connection: sqlite3.Connection,
    *,
    project_commit_no: int,
    project_id: str,
    source_kind: str,
    bundle_digest: str | None,
    bundle_json: str | None,
    created_at: str,
) -> None:
    """Append the exact post-state snapshot within its owning store transaction."""

    if bundle_digest is None:
        return
    if bundle_json is None:
        raise WorkspaceIntegrityError("Mission snapshot JSON is missing")
    values = {
        "project_commit_no": project_commit_no,
        "project_id": project_id,
        "bundle_digest": bundle_digest,
        "bundle_json": bundle_json,
        "source_kind": source_kind,
        "created_at": created_at,
    }
    connection.execute(
        "INSERT INTO mission_bundle_snapshot("
        "project_commit_no, project_id, bundle_digest, bundle_json, source_kind, "
        "created_at, row_digest) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (*values.values(), _row_digest("mission_bundle_snapshot", values)),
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
        if canonical_payload(actual_by_key[key]).sha256 != canonical_payload(
            expected_values
        ).sha256:
            raise ValueError(
                f"{key[0].value} row is not the exact typed-source projection"
            )


def _attempt_auxiliary_projection(
    source: object,
    *,
    command_id: str,
) -> Mapping[tuple[AuxiliaryTable, str], Mapping[str, Any]]:
    """Project inactive transport and, when present, exact Mission settlement rows."""

    from .attempt_contract import AttemptSettlementTransition, inactive_inbox_record

    if type(source) is AttemptSettlementTransition:
        intent, result = source.intent, source.result
        settled_mission = source.after_mission
    else:
        intent, result = source
        settled_mission = None
    intent_document = intent.document
    result_document = result.document
    attempt_id = str(result_document["attempt_id"])
    semantic_settlement = inactive_inbox_record(result).semantic_settlement
    expected: dict[tuple[AuxiliaryTable, str], Mapping[str, Any]] = {
        (AuxiliaryTable.OUTBOX_INTENT, str(intent_document["intent_id"])): {
            "intent_id": intent_document["intent_id"],
            "session_id": intent_document["session_id"],
            "session_revision": intent_document["session_revision"],
            "envelope_digest": intent.digest_sha256,
            "envelope_json": deep_thaw(intent_document),
        },
        (AuxiliaryTable.ATTEMPT_REFERENCE, attempt_id): {
            "attempt_id": attempt_id,
            "session_id": result_document["session_id"],
            "session_revision": intent_document["session_revision"],
            "intent_digest": intent.digest_sha256,
            "result_digest": result.digest_sha256,
            "observed_lifecycle": result_document["lifecycle"],
            "settlement_state": semantic_settlement,
            "unknown_effect": bool(result_document["unknown_effect"]),
        },
        (AuxiliaryTable.INBOX_RECEIPT, f"inbox.{attempt_id}"): {
            "receipt_id": f"inbox.{attempt_id}",
            "attempt_id": attempt_id,
            "envelope_digest": result.digest_sha256,
            "envelope_json": deep_thaw(result_document),
        },
    }
    if settled_mission is None:
        return MappingProxyType(expected)
    attempt_references = [
        item
        for item in settled_mission.document["attempt_references"]
        if item["attempt_id"] == attempt_id
    ]
    settlements = [
        item
        for item in settled_mission.document["settlements"]
        if item["attempt_id"] == attempt_id
    ]
    if len(attempt_references) != 1 or len(settlements) != 1:
        raise ValueError("settled Mission must contain exactly one matching Attempt and settlement")
    reference = attempt_references[0]
    settlement = settlements[0]
    exact_reference = {
        "attempt_id": attempt_id,
        "session_id": intent_document["session_id"],
        "session_revision": intent_document["session_revision"],
        "execution_intent_id": intent_document["intent_id"],
        "intent_sha256": intent.digest_sha256,
        "result_envelope_sha256": result.digest_sha256,
        "semantic_intent_sha256": intent_document["semantic_intent_sha256"],
        "input_artifact_sha256": result_document["input_artifact_sha256"],
        "attempt_owner": result_document["attempt_owner"],
        "observed_lifecycle": result_document["lifecycle"],
    }
    if canonical_payload(reference).sha256 != canonical_payload(exact_reference).sha256:
        raise ValueError("settled Mission Attempt reference does not bind the envelopes")
    exact_settlement = {
        "settlement_id": settlement["settlement_id"],
        "session_id": intent_document["session_id"],
        "reservation_ids": list(settlement["reservation_ids"]),
        "attempt_id": attempt_id,
        "execution_intent_id": intent_document["intent_id"],
        "coordination_epoch": intent_document["coordination_epoch"],
        "authorization_revision": intent_document["authorization_revision"],
        "control_revision": intent_document["control_revision"],
        "mission_revision": intent_document["mission_revision"],
        "strategy_revision": intent_document["strategy_revision"],
        "branch_revision": intent_document["branch_revision"],
        "session_revision": intent_document["session_revision"],
        "result_envelope_sha256": result.digest_sha256,
        "outcome": result_document["lifecycle"],
        "semantic_intent_sha256": intent_document["semantic_intent_sha256"],
    }
    if canonical_payload(settlement).sha256 != canonical_payload(exact_settlement).sha256:
        raise ValueError("settled Mission record does not bind the exact envelopes")

    reservations = {
        reservation_id: values
        for reservation_id, values in _mission_reservation_projection(
            settled_mission, command_id=command_id
        ).items()
        if values["session_id"] == intent_document["session_id"]
    }
    settlement_ids = set(settlement["reservation_ids"])
    if settlement_ids != set(reservations):
        raise ValueError("settlement does not enumerate the complete Session reservation vector")
    for reservation_id, values in reservations.items():
        if values["lifecycle"] != "settled":
            raise ValueError("Attempt settlement source contains an open Reservation")
        expected[(AuxiliaryTable.RESERVATION, reservation_id)] = values

    settlement_id = str(settlement["settlement_id"])
    expected[(AuxiliaryTable.SESSION_SETTLEMENT, settlement_id)] = {
        "settlement_id": settlement_id,
        "session_id": settlement["session_id"],
        "session_revision": settlement["session_revision"],
        "attempt_references_json": [attempt_id],
        "charge_basis_json": {
            "reservation_ids": list(settlement["reservation_ids"]),
        },
        "release_conversion_json": {
            key: deep_thaw(value)
            for key, value in settlement.items()
            if key
            not in {
                "settlement_id",
                "session_id",
                "session_revision",
                "reservation_ids",
            }
        },
        "command_id": command_id,
    }
    return MappingProxyType(expected)


def _evidence_revision_payload_from_writes(
    evidence_write: AuxiliaryWrite,
    all_writes: Sequence[AuxiliaryWrite],
) -> Mapping[str, Any]:
    values = evidence_write.values
    evidence_id = str(values["evidence_id"])
    revision = int(values["revision"])
    roles = sorted(
        (
            int(item.values["ordinal"]),
            str(item.values["role"]),
            str(item.values["blob_sha256"]),
        )
        for item in all_writes
        if item.table is AuxiliaryTable.EVIDENCE_BLOB
        and str(item.values["evidence_id"]) == evidence_id
        and int(item.values["evidence_revision"]) == revision
    )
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
        raise ValueError("Evidence revision JSON fields do not match the typed contract")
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
        "blob_roles": [[role, digest] for _, role, digest in roles],
        "availability_state": values["availability_state"],
        "canonical_effect": "none",
    }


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
            raise ValueError("Evidence revision command requires exactly one Evidence row")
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
                raise ValueError("Evidence head does not bind the typed Evidence source")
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
                _evidence_revision_payload_from_writes(
                    evidence_row, auxiliary_writes
                )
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
        if canonical_payload(
            singleton_rows[AuxiliaryTable.DELETION_DIRECTIVE].values
        ).sha256 != canonical_payload(expected_directive).sha256 or canonical_payload(
            singleton_rows[AuxiliaryTable.EVIDENCE_TOMBSTONE].values
        ).sha256 != canonical_payload(expected_tombstone).sha256:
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
                raise ValueError("Evidence row content does not match its closure digest")
        elif item.table is AuxiliaryTable.EVIDENCE_BLOB:
            evidence_key = (
                str(values["evidence_id"]),
                int(values["evidence_revision"]),
            )
            if evidence_key not in evidence_members or (
                "blob",
                str(values["blob_sha256"]),
                None,
            ) not in members:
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
            if member is None or canonical_payload(contract).sha256 != member.payload_sha256:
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
            if member is None or canonical_payload(contract).sha256 != member.payload_sha256:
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


def _card13_qualification_object_from_mapping(
    value: Mapping[str, Any],
) -> object:
    """Reconstruct one exact proof-neutral Card13 qualification object."""

    from .qualification_controller import (
        QualificationArmSeal,
        QualificationArmStage,
        QualificationCaseBarrier,
        QualificationCustodyMode,
    )

    mapping = deep_thaw(value)
    kind = mapping.get("kind")
    try:
        if kind == "qualification_arm_seal":
            result: object = QualificationArmSeal(
                case_id=str(mapping["case_id"]),
                arm_id=str(mapping["arm_id"]),
                manifest_digest=str(mapping["manifest_digest"]),
                configuration_digest=str(mapping["configuration_digest"]),
                custody_digest=str(mapping["custody_digest"]),
                packet_digest=str(mapping["packet_digest"]),
                context_digest=str(mapping["context_digest"]),
                session_digest=str(mapping["session_digest"]),
                preselection_digest=str(mapping["preselection_digest"]),
                output_digest=(
                    str(mapping["output_digest"])
                    if mapping["output_digest"] is not None
                    else None
                ),
                post_disposition_digest=(
                    str(mapping["post_disposition_digest"])
                    if mapping["post_disposition_digest"] is not None
                    else None
                ),
                stage=QualificationArmStage(str(mapping["stage"])),
                seal_digest=str(mapping["seal_digest"]),
                canonical_effect=str(mapping["canonical_effect"]),
            )
        elif kind == "qualification_case_barrier":
            result = QualificationCaseBarrier(
                case_id=str(mapping["case_id"]),
                manifest_digest=str(mapping["manifest_digest"]),
                configuration_digest=str(mapping["configuration_digest"]),
                custody_digest=str(mapping["custody_digest"]),
                custody_mode=QualificationCustodyMode(str(mapping["custody_mode"])),
                arm_seal_digests=tuple(mapping["arm_seal_digests"]),
                master_digests=tuple(mapping["master_digests"]),
                barrier_digest=str(mapping["barrier_digest"]),
                protocol_valid=bool(mapping["protocol_valid"]),
                actual_reveal_performed=bool(mapping["actual_reveal_performed"]),
                canonical_effect=str(mapping["canonical_effect"]),
            )
        else:
            raise ValueError("unsupported Card13 qualification object kind")
    except (KeyError, TypeError, ValueError) as exc:
        raise WorkspaceIntegrityError(
            "Card13 qualification Evidence object is malformed"
        ) from exc
    if deep_thaw(result.to_mapping()) != mapping:
        raise WorkspaceIntegrityError(
            "Card13 qualification Evidence object is not its exact typed projection"
        )
    return result


def _card13_qualification_mapping_from_evidence_row(
    row: sqlite3.Row,
) -> Mapping[str, Any]:
    try:
        subject = loads_strict_json_object(str(row["subject_json"]))
    except ValueError as exc:
        raise WorkspaceIntegrityError(
            "Card13 qualification Evidence subject is not strict JSON"
        ) from exc
    mapping = subject.get("qualification_object")
    digest = subject.get("qualification_object_sha256")
    if not isinstance(mapping, Mapping) or not re.fullmatch(
        r"[0-9a-f]{64}", str(digest)
    ):
        raise WorkspaceIntegrityError(
            "Card13 qualification Evidence subject is incomplete"
        )
    if mapping.get("seal_digest", mapping.get("barrier_digest")) != digest:
        raise WorkspaceIntegrityError(
            "Card13 qualification Evidence subject digest is stale"
        )
    return MappingProxyType(dict(mapping))


def _validate_persisted_card13_qualification_evidence(
    connection: sqlite3.Connection,
    *,
    binding: Mapping[str, Any],
    command_authority: RevisionCommandAuthority,
    command_id: str,
    actor: str,
    command_kind: str,
    request: Mapping[str, Any],
    authorization: Mapping[str, Any],
    result: Mapping[str, Any],
    auxiliary_writes: Sequence[AuxiliaryWrite],
    evidence_head_advances: Sequence[EvidenceHeadAdvance],
) -> None:
    """Gate the only Evidence subtype admitted by the disposable Card13 root."""

    from .qualification_controller import (
        QualificationArmSeal,
        QualificationArmStage,
        QualificationCaseBarrier,
        QualificationCustodyMode,
    )

    expected_authorization = {
        "card13_authorization_digest": binding["authorization_digest"],
        "operation_id": binding["operation_id"],
        "qualification_scope": "nonsecret",
    }
    evidence_id = str(auxiliary_writes[0].values["evidence_id"]) if auxiliary_writes else ""
    revision = int(auxiliary_writes[0].values["revision"]) if auxiliary_writes else 0
    expected_command_id = (
        "command.card13.qualification-evidence."
        + _digest(
            canonical_json_bytes({"id": evidence_id, "revision": revision})
        )[:24]
    )
    if (
        command_kind != "evidence_revision"
        or command_id != expected_command_id
        or actor != binding["writer_owner"]
        or command_authority.source_kind != "card13_qualification_evidence"
        or command_authority.card13_authorization_digest
        != binding["authorization_digest"]
        or authorization != expected_authorization
        or len(auxiliary_writes) != 1
        or auxiliary_writes[0].table is not AuxiliaryTable.EVIDENCE_ITEM_REVISION
        or len(evidence_head_advances) != 1
    ):
        raise WorkspaceIntegrityError(
            "Card13 qualification Evidence command exceeds its closed owner boundary"
        )
    evidence_write = auxiliary_writes[0]
    evidence_payload = _evidence_revision_payload_from_writes(
        evidence_write, auxiliary_writes
    )
    subject = deep_thaw(evidence_write.values["subject_json"])
    object_mapping = subject.get("qualification_object")
    object_digest = subject.get("qualification_object_sha256")
    if not isinstance(object_mapping, Mapping):
        raise WorkspaceIntegrityError(
            "Card13 qualification Evidence lacks its exact object"
        )
    qualification_object = _card13_qualification_object_from_mapping(object_mapping)
    expected_result = {
        "accepted": True,
        "qualification_object_sha256": object_digest,
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }
    expected_request = {
        "evidence_id": evidence_payload["evidence_id"],
        "revision": evidence_payload["revision"],
        "operation_id": binding["operation_id"],
        "authorization_digest": binding["authorization_digest"],
        "writer_epoch": int(binding["writer_epoch"]),
        "qualification_object_sha256": object_digest,
    }
    source_material = {
        "kind": "card13_qualification_evidence_source",
        "operation_id": binding["operation_id"],
        "authorization_digest": binding["authorization_digest"],
        "writer_epoch": int(binding["writer_epoch"]),
        "evidence": evidence_payload,
        "qualification_object": deep_thaw(qualification_object.to_mapping()),
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }
    advance = evidence_head_advances[0]
    if (
        deep_thaw(request) != expected_request
        or deep_thaw(result) != expected_result
        or canonical_payload(source_material).sha256
        != command_authority.source_digest
        or advance.evidence_id != evidence_payload["evidence_id"]
        or advance.target_revision != evidence_payload["revision"]
        or advance.target_payload_digest
        != canonical_payload(evidence_payload).sha256
    ):
        raise WorkspaceIntegrityError(
            "Card13 qualification Evidence envelope is stale or cross-boundary"
        )

    heads = _card13_lifecycle_heads(connection)
    if len(heads) != 1:
        raise WorkspaceIntegrityError(
            "Card13 qualification Evidence requires one exact lifecycle head"
        )
    lifecycle = heads[0]["snapshot"]
    allowed_arms = tuple(lifecycle.get("allowed_arm_keys", ()))
    if (
        heads[0]["operation_id"] != binding["operation_id"]
        or heads[0]["authorization_digest"] != binding["authorization_digest"]
        or lifecycle.get("posture") != "shadow_active"
        or lifecycle.get("revoked") is not False
        or lifecycle.get("dispatch_authorization_capability_digest") is None
        or lifecycle.get("active_coordination_epoch", {}).get("owner")
        != "shadow_qualification"
    ):
        raise WorkspaceIntegrityError(
            "Card13 qualification Evidence requires active bound shadow dispatch"
        )

    if type(qualification_object) is QualificationArmSeal:
        arm_key = (
            f"{qualification_object.case_id}::{qualification_object.arm_id}"
        )
        revision = {
            QualificationArmStage.PRESELECTION_SEALED: 1,
            QualificationArmStage.OUTPUT_SEALED: 2,
            QualificationArmStage.POST_DISPOSITION_SEALED: 3,
        }[qualification_object.stage]
        expected_id = (
            "evidence.card13.qualification-seal."
            f"{qualification_object.case_id}.{qualification_object.arm_id}"
        )
        if (
            arm_key not in binding["arm_keys"]
            or arm_key not in allowed_arms
            or qualification_object.configuration_digest
            != binding["configuration_digest"]
            or evidence_payload["evidence_id"] != expected_id
            or evidence_payload["revision"] != revision
            or evidence_payload["subtype"] != "qualification_arm_seal"
        ):
            raise WorkspaceIntegrityError(
                "Card13 arm seal is outside its bound qualification arm"
            )
        if revision > 1:
            predecessor = connection.execute(
                "SELECT subject_json FROM evidence_item_revision "
                "WHERE evidence_id = ? AND revision = ?",
                (expected_id, revision - 1),
            ).fetchone()
            if predecessor is None:
                raise WorkspaceIntegrityError(
                    "Card13 arm seal predecessor is absent"
                )
            previous_object = _card13_qualification_object_from_mapping(
                _card13_qualification_mapping_from_evidence_row(predecessor)
            )
            if type(previous_object) is not QualificationArmSeal:
                raise WorkspaceIntegrityError(
                    "Card13 arm seal predecessor has another subtype"
                )
            invariant_fields = (
                "case_id",
                "arm_id",
                "manifest_digest",
                "configuration_digest",
                "custody_digest",
                "packet_digest",
                "context_digest",
                "session_digest",
                "preselection_digest",
            )
            if any(
                getattr(previous_object, field_name)
                != getattr(qualification_object, field_name)
                for field_name in invariant_fields
            ) or (
                revision == 3
                and previous_object.output_digest
                != qualification_object.output_digest
            ):
                raise WorkspaceIntegrityError(
                    "Card13 arm seal revision changes a frozen predecessor field"
                )
    elif type(qualification_object) is QualificationCaseBarrier:
        case_arm_keys = tuple(
            arm_key
            for arm_key in binding["arm_keys"]
            if arm_key.split("::", 1)[0] == qualification_object.case_id
        )
        expected_id = (
            "evidence.card13.qualification-barrier."
            f"{qualification_object.case_id}"
        )
        if (
            not case_arm_keys
            or not set(case_arm_keys).issubset(allowed_arms)
            or qualification_object.configuration_digest
            != binding["configuration_digest"]
            or qualification_object.custody_mode
            is not QualificationCustodyMode.PROMPT_WITHHELD
            or evidence_payload["evidence_id"] != expected_id
            or evidence_payload["revision"] != 1
            or evidence_payload["subtype"] != "qualification_case_barrier"
        ):
            raise WorkspaceIntegrityError(
                "Card13 case barrier is outside its bound nonsecret case"
            )
        current_seals: list[QualificationArmSeal] = []
        for arm_key in case_arm_keys:
            case_id, arm_id = arm_key.split("::", 1)
            seal_id = f"evidence.card13.qualification-seal.{case_id}.{arm_id}"
            row = connection.execute(
                "SELECT r.subject_json, h.revision FROM evidence_item_head h "
                "JOIN evidence_item_revision r ON r.evidence_id = h.evidence_id "
                "AND r.revision = h.revision WHERE h.evidence_id = ?",
                (seal_id,),
            ).fetchone()
            if row is None or int(row["revision"]) != 3:
                raise WorkspaceIntegrityError(
                    "Card13 case barrier requires every post-disposition seal"
                )
            seal = _card13_qualification_object_from_mapping(
                _card13_qualification_mapping_from_evidence_row(row)
            )
            if type(seal) is not QualificationArmSeal:
                raise WorkspaceIntegrityError(
                    "Card13 case barrier references a non-seal Evidence head"
                )
            current_seals.append(seal)
        if (
            qualification_object.arm_seal_digests
            != tuple(item.seal_digest for item in current_seals)
            or any(
                item.manifest_digest != qualification_object.manifest_digest
                or item.configuration_digest
                != qualification_object.configuration_digest
                or item.custody_digest != qualification_object.custody_digest
                or item.stage is not QualificationArmStage.POST_DISPOSITION_SEALED
                for item in current_seals
            )
        ):
            raise WorkspaceIntegrityError(
                "Card13 case barrier does not bind the exact current arm seals"
            )
    else:  # pragma: no cover - exact reconstruction is exhaustive above
        raise WorkspaceIntegrityError(
            "Card13 qualification Evidence object subtype is unsupported"
        )


def _validate_persisted_card13_operator_control(
    connection: sqlite3.Connection,
    *,
    binding: Mapping[str, Any],
    command_authority: RevisionCommandAuthority,
    command_id: str,
    actor: str,
    command_kind: str,
    request: Mapping[str, Any],
    authorization: Mapping[str, Any],
    result: Mapping[str, Any],
    auxiliary_writes: Sequence[AuxiliaryWrite],
) -> None:
    """Gate the two exact OPERATOR adapters admitted by Card13 A-F."""

    from .card13_lifecycle import (
        Card13LifecycleError,
        Card13Posture,
        _card13_alert_bundle_digest,
        _card13_alert_id,
        _provider_reconciliation_from_mapping,
        _reconciliation_alert_bundle,
        _restrictive_alert_bundle,
        _snapshot_from_mapping,
        _validate_reconciliation_bindings,
        _authorization_from_mapping,
    )

    if (
        actor != binding["writer_owner"]
        or command_authority.card13_authorization_digest
        != binding["authorization_digest"]
        or authorization
        != {"authorization_digest": binding["authorization_digest"]}
    ):
        raise WorkspaceIntegrityError(
            "Card13 operator control differs from its qualification genesis"
        )
    heads = _card13_lifecycle_heads(connection)
    if len(heads) != 1:
        raise WorkspaceIntegrityError(
            "Card13 operator control requires one exact lifecycle head"
        )
    head = heads[0]
    if (
        head["operation_id"] != binding["operation_id"]
        or head["authorization_digest"] != binding["authorization_digest"]
    ):
        raise WorkspaceIntegrityError(
            "Card13 operator control lifecycle head is cross-authorization"
        )
    snapshot = _snapshot_from_mapping(deep_thaw(head["snapshot"]))
    authorization_object = _authorization_from_mapping(binding["authorization"])
    source_mapping = request.get("source")
    if not isinstance(source_mapping, Mapping):
        raise WorkspaceIntegrityError("Card13 operator control lacks its typed source")
    source_mapping = deep_thaw(source_mapping)
    source_digest = source_mapping.get("digest_sha256")
    source_body = {
        key: value for key, value in source_mapping.items() if key != "digest_sha256"
    }
    if (
        not isinstance(source_digest, str)
        or source_digest != canonical_payload(source_body).sha256
        or source_digest != command_authority.source_digest
        or source_mapping.get("operation_id") != binding["operation_id"]
        or source_mapping.get("authorization_digest")
        != binding["authorization_digest"]
        or source_mapping.get("writer_epoch") != int(binding["writer_epoch"])
        or source_mapping.get("fence_generation")
        != snapshot.provider_fence_generation
        or source_mapping.get("lifecycle_record_sha256") != head["record_sha256"]
        or source_mapping.get("lifecycle_snapshot_sha256")
        != head["snapshot_sha256"]
        or request.get("canonical_effect") != "none"
        or request.get("mathematical_effect") != "none"
    ):
        raise WorkspaceIntegrityError(
            "Card13 operator source is stale, malformed, or cross-boundary"
        )

    if command_authority.source_kind == "card13_lifecycle_alert":
        if command_kind != "persist_alert_bundle":
            raise WorkspaceIntegrityError("Card13 alert source cannot perform another command")
        role = source_mapping.get("role")
        bundle_mapping = source_mapping.get("bundle")
        if not isinstance(bundle_mapping, Mapping):
            raise WorkspaceIntegrityError("Card13 alert source lacks its AlertBundle")
        try:
            if role == "restrictive_control":
                expected_bundle = _restrictive_alert_bundle(
                    snapshot,
                    project_id=str(binding["project_id"]),
                )
                if (
                    source_mapping.get("reconciliation") is not None
                    or snapshot.persisted_restrictive_alert_bundle_digest is not None
                    or snapshot.required_restrictive_alert_bundle_digest
                    != _card13_alert_bundle_digest(expected_bundle)
                ):
                    raise Card13LifecycleError(
                        "restrictive_alert_stale",
                        "restrictive alert is not the outstanding lifecycle requirement",
                    )
            elif role == "integrity_reconciliation":
                reconciliation = _provider_reconciliation_from_mapping(
                    source_mapping.get("reconciliation")
                )
                _validate_reconciliation_bindings(
                    snapshot,
                    reconciliation,
                    authorization=authorization_object,
                )
                if reconciliation.clear:
                    raise Card13LifecycleError(
                        "reconciliation_alert_not_required",
                        "clear reconciliation cannot originate an A2 hold",
                    )
                if (
                    snapshot.required_restrictive_alert_bundle_digest is not None
                    and snapshot.persisted_restrictive_alert_bundle_digest
                    != snapshot.required_restrictive_alert_bundle_digest
                ):
                    raise Card13LifecycleError(
                        "restrictive_alert_missing",
                        "A2 origination cannot precede the required class-D diagnostic",
                    )
                expected_bundle = _reconciliation_alert_bundle(
                    snapshot,
                    reconciliation,
                    project_id=str(binding["project_id"]),
                )
            else:
                raise Card13LifecycleError(
                    "alert_source_invalid", "Card13 alert role is unsupported"
                )
        except Card13LifecycleError as exc:
            raise WorkspaceIntegrityError(
                "Card13 alert source fails lifecycle authority validation"
            ) from exc
        bundle_digest = _card13_alert_bundle_digest(expected_bundle)
        expected_result = {
            "alert_id": expected_bundle.event.alert_id,
            "alert_class": expected_bundle.event.alert_class.value,
            "bundle_digest": bundle_digest,
            "hold_id": (
                expected_bundle.hold.hold_id
                if expected_bundle.hold is not None
                else None
            ),
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }
        if (
            deep_thaw(bundle_mapping) != deep_thaw(expected_bundle.to_mapping())
            or source_mapping.get("bundle_digest") != bundle_digest
            or command_id
            != f"command.card13.alert.{role}.{source_digest[:24]}"
            or deep_thaw(result) != expected_result
        ):
            raise WorkspaceIntegrityError(
                "Card13 alert envelope is not its exact deterministic projection"
            )
        return

    if command_authority.source_kind != "card13_lifecycle_hold_resolution":
        raise WorkspaceIntegrityError("Card13 operator source kind is not admitted")
    if command_kind != "resolve_a2_hold":
        raise WorkspaceIntegrityError("Card13 hold source cannot perform another command")
    try:
        reconciliation = _provider_reconciliation_from_mapping(
            source_mapping.get("integrity_reconciliation")
        )
        _validate_reconciliation_bindings(
            snapshot,
            reconciliation,
            authorization=authorization_object,
        )
    except Card13LifecycleError as exc:
        raise WorkspaceIntegrityError(
            "Card13 A2 resolution has invalid reconciliation authority"
        ) from exc
    alert_id = _card13_alert_id(
        operation_id=snapshot.operation_id,
        fence_generation=snapshot.provider_fence_generation,
        role="integrity_reconciliation",
    )
    hold_id = f"hold:{alert_id}"
    expected_result = {
        "hold_id": hold_id,
        "resolved": True,
        "integrity_reconciliation_digest": reconciliation.digest_sha256,
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }
    if (
        snapshot.posture is not Card13Posture.RECOVERY_BLOCKED
        or not reconciliation.clear
        or source_mapping.get("alert_id") != alert_id
        or source_mapping.get("hold_id") != hold_id
        or source_mapping.get("resolution_authorization_digest")
        != snapshot.reconciliation_authorization_capability_digest
        or request.get("payload", {}).get("resolution_authorization_digest")
        != snapshot.reconciliation_authorization_capability_digest
        or command_id
        != f"command.card13.a2-resolution.{source_digest[:24]}"
        or deep_thaw(result) != expected_result
        or len(auxiliary_writes) != 1
        or auxiliary_writes[0].table is not AuxiliaryTable.HOLD_RESOLUTION
    ):
        raise WorkspaceIntegrityError(
            "Card13 A2 resolution envelope is stale or lacks explicit reconcile authority"
        )


def _card13_operator_control_projection(
    source: object,
) -> tuple[
    str,
    str,
    Mapping[str, Any],
    Mapping[str, Any],
    tuple[AuxiliaryWrite, ...],
    Mapping[str, Any],
]:
    """Return the one deterministic OPERATOR envelope for a typed Card13 source."""

    from .card13_lifecycle import (
        Card13LifecycleAlertSource,
        Card13LifecycleHoldResolutionSource,
        _card13_alert_bundle_digest,
    )

    if type(source) is Card13LifecycleAlertSource:
        source.verify_issued()
        bundle = source.bundle
        command_kind = "persist_alert_bundle"
        command_id = f"command.card13.alert.{source.role}.{source.digest_sha256[:24]}"
        request: Mapping[str, Any] = {
            "kind": "card13_lifecycle_alert_persistence",
            "source": source.to_mapping(),
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }
        result: Mapping[str, Any] = {
            "alert_id": bundle.event.alert_id,
            "alert_class": bundle.event.alert_class.value,
            "bundle_digest": _card13_alert_bundle_digest(bundle),
            "hold_id": bundle.hold.hold_id if bundle.hold is not None else None,
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }
        rows: list[AuxiliaryWrite] = [
            AuxiliaryWrite(
                AuxiliaryTable.ALERT_EVENT,
                {
                    "alert_id": bundle.event.alert_id,
                    "severity": bundle.event.alert_class.value,
                    "summary_json": {
                        "summary_code": bundle.event.summary_code.value,
                        "trigger_digest": bundle.event.trigger_digest,
                        "closure_digest": bundle.event.closure_digest,
                    },
                },
            ),
            *(
                AuxiliaryWrite(
                    AuxiliaryTable.ALERT_SCOPE,
                    {
                        "alert_id": bundle.event.alert_id,
                        "ordinal": ordinal,
                        "scope_kind": "typed_reference",
                        "scope_id": scope_id,
                    },
                )
                for ordinal, scope_id in enumerate(bundle.event.scope)
            ),
            AuxiliaryWrite(
                AuxiliaryTable.ALERT_DELIVERY_INTENT,
                {
                    "delivery_intent_id": bundle.delivery_intent.delivery_intent_id,
                    "alert_id": bundle.event.alert_id,
                    "transport_kind": bundle.delivery_intent.channel,
                },
            ),
        ]
        if bundle.hold is not None:
            rows.append(
                AuxiliaryWrite(
                    AuxiliaryTable.HOLD,
                    {
                        "hold_id": bundle.hold.hold_id,
                        "alert_id": bundle.hold.alert_id,
                        "exact_scope_json": list(bundle.hold.scope),
                        "lifecycle": "open",
                    },
                )
            )
        target = {
            "table": "alert_event",
            "id": bundle.event.alert_id,
        }
    elif type(source) is Card13LifecycleHoldResolutionSource:
        source.verify_issued()
        command_kind = "resolve_a2_hold"
        command_id = f"command.card13.a2-resolution.{source.digest_sha256[:24]}"
        reconciliation_digest = source.body_mapping()[
            "integrity_reconciliation_digest"
        ]
        request = {
            "kind": "card13_lifecycle_a2_resolution",
            "operation_id": source.operation_id,
            "authorization_digest": source.authorization_digest,
            "fence_generation": source.fence_generation,
            "lifecycle_record_sha256": source.lifecycle_record_sha256,
            "lifecycle_snapshot_sha256": source.lifecycle_snapshot_sha256,
            "payload": {
                "hold_id": source.hold_id,
                "alert_id": source.alert_id,
                "target_scope": list(source.target_scope),
                "closure_digest": source.closure_digest,
                "integrity_reconciliation_digest": reconciliation_digest,
                "resolution_authorization_digest": (
                    source.resolution_authorization_digest
                ),
            },
            "target": {
                "target_kind": "hold",
                "target_id": source.hold_id,
                "target_revision": 1,
            },
            "source": source.to_mapping(),
            "source_digest": source.digest_sha256,
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }
        result = {
            "hold_id": source.hold_id,
            "resolved": True,
            "integrity_reconciliation_digest": reconciliation_digest,
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }
        resolution_id = f"resolution:card13:{source.digest_sha256[:32]}"
        rows = [
            AuxiliaryWrite(
                AuxiliaryTable.HOLD_RESOLUTION,
                {
                    "resolution_id": resolution_id,
                    "hold_id": source.hold_id,
                    "authorization_json": {
                        "authorization_digest": source.authorization_digest,
                        "resolution_authorization_digest": (
                            source.resolution_authorization_digest
                        ),
                        "source_digest": source.digest_sha256,
                    },
                    "resolution_json": {
                        "reason_code": "integrity_reconciled",
                        "remaining_hold_ids": [],
                        "integrity_reconciliation_digest": reconciliation_digest,
                    },
                },
            )
        ]
        target = {
            "table": "hold_resolution",
            "id": resolution_id,
        }
    else:
        raise TypeError("Card13 operator persistence requires an exact typed source")
    return (
        command_id,
        command_kind,
        request,
        result,
        tuple(rows),
        target,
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
) -> None:
    """Reject any semantic row not projected from the typed domain source."""

    if family is RevisionCommandFamily.MISSION:
        from .mission_model import MissionStateTransitionCertificate

        mission_source = (
            source.after_mission
            if type(source) is MissionStateTransitionCertificate
            else source
        )
        records = _mission_source_records(mission_source)
        for write in writes:
            expected = records.get(write.object_id.key)
            if expected is None or canonical_payload(expected).sha256 != canonical_payload(
                write.payload
            ).sha256:
                raise ValueError(
                    f"{write.object_id.key} is not the exact MissionBundle record"
                )
        if command_kind in {
            "persist_validated_inactive_topology",
            "mission_state_transition",
        } and {write.object_id.key for write in writes} != set(records):
            raise ValueError(
                "Mission persistence must write the complete post-state projection"
            )
        projected_reservations = _mission_reservation_projection(
            mission_source, command_id=command_id
        )
        expected_reservations = {
            (AuxiliaryTable.RESERVATION, reservation_id): values
            for reservation_id, values in projected_reservations.items()
        }
        if command_kind == "persist_validated_inactive_topology":
            _require_exact_auxiliary_rows(
                actual=auxiliary_writes,
                expected=expected_reservations,
            )
        else:
            before_reservations = _mission_reservation_state_projection(
                source.before_mission.document
            )
            after_reservations = _mission_reservation_state_projection(
                source.after_mission.document
            )
            changed_reservation_ids = {
                reservation_id
                for reservation_id in set(before_reservations) | set(after_reservations)
                if before_reservations.get(reservation_id)
                != after_reservations.get(reservation_id)
            }
            if source.transition_kind.value == "fence_mission":
                if any(
                    before_reservations.get(reservation_id, {}).get("lifecycle")
                    != "reserved"
                    or after_reservations.get(reservation_id, {}).get("lifecycle")
                    != "held"
                    for reservation_id in changed_reservation_ids
                ):
                    raise ValueError(
                        "Mission fence may only change Reservations from reserved to held"
                    )
                _require_exact_auxiliary_rows(
                    actual=auxiliary_writes,
                    expected={
                        (AuxiliaryTable.RESERVATION, reservation_id):
                        projected_reservations[reservation_id]
                        for reservation_id in changed_reservation_ids
                    },
                )
            elif source.transition_kind.value == "create_planned_session":
                if any(
                    reservation_id in before_reservations
                    or after_reservations.get(reservation_id, {}).get("lifecycle")
                    != "reserved"
                    for reservation_id in changed_reservation_ids
                ):
                    raise ValueError(
                        "planned Session creation may only append reserved allocations"
                    )
                _require_exact_auxiliary_rows(
                    actual=auxiliary_writes,
                    expected={
                        (AuxiliaryTable.RESERVATION, reservation_id):
                        projected_reservations[reservation_id]
                        for reservation_id in changed_reservation_ids
                    },
                )
            else:
                if changed_reservation_ids:
                    raise ValueError(
                        "current Mission state transition cannot mutate Reservations"
                    )
                if auxiliary_writes:
                    raise ValueError(
                        "current Mission state transition does not mutate auxiliary rows"
                    )
    elif family is RevisionCommandFamily.EVIDENCE:
        evidence_source = (
            source.evidence
            if type(source) is Card13QualificationEvidenceSource
            else source
        )
        _validate_evidence_source_writes(
            evidence_source, auxiliary_writes, evidence_head_advances
        )
    elif family is RevisionCommandFamily.ATTEMPT:
        from .attempt_contract import AttemptSettlementTransition

        if evidence_head_advances:
            raise ValueError("Attempt persistence has no Evidence-head projection")
        if type(source) is AttemptSettlementTransition:
            after_records = {
                key: payload
                for key, payload in _mission_source_records(
                    source.after_mission
                ).items()
                if TypedWorkspaceId.parse(key).kind
                in {IdentityKind.MISSION, IdentityKind.SESSION}
            }
            if {write.object_id.key for write in writes} != set(after_records):
                raise ValueError(
                    "Attempt settlement must write the complete Mission and Session projection"
                )
            for write in writes:
                if canonical_payload(write.payload).sha256 != canonical_payload(
                    after_records[write.object_id.key]
                ).sha256:
                    raise ValueError(
                        "Attempt settlement identity row is not the exact post-state projection"
                    )
        elif writes:
            raise ValueError(
                "non-settling Attempt persistence has no identity projection"
            )
        _require_exact_auxiliary_rows(
            actual=auxiliary_writes,
            expected=_attempt_auxiliary_projection(source, command_id=command_id),
        )
    elif family is RevisionCommandFamily.ADMISSION:
        preparation = source[0] if isinstance(source, tuple) else source
        case_id = preparation.document["case_id"]
        simulation = source[1] if isinstance(source, tuple) else None
        closure_bundle = (
            source[2] if isinstance(source, tuple) and len(source) == 3 else None
        )
        if simulation is None or closure_bundle is None:
            raise ValueError(
                "Admission persistence requires exact preparation, simulation, and Evidence closure"
            )
        proposed_delta_digest = _digest(
            canonical_json_bytes(preparation.document.get("proposed_delta", ()))
        )
        expected = {
            (
                AuxiliaryTable.ADMISSION_CASE_PREPARATION,
                case_id,
            ): {
                "case_id": case_id,
                "subject_json": preparation.document.get("candidate_ref", {}),
                "evidence_closure_digest": closure_bundle.manifest.manifest_sha256,
                "delta_preview_digest": proposed_delta_digest,
                "delta_preview_json": {
                    "changed_pointers": list(simulation.changed_pointers),
                    "simulation_only": True,
                },
                "lifecycle": "prepared",
            }
        }
        _require_exact_auxiliary_rows(actual=auxiliary_writes, expected=expected)
    elif family is RevisionCommandFamily.OPERATOR:
        from .card13_lifecycle import (
            Card13LifecycleAlertSource,
            Card13LifecycleHoldResolutionSource,
        )
        from .workspace_commands import AlertBundle, CommandKind

        expected_rows: dict[
            tuple[AuxiliaryTable, tuple[str, ...]], Mapping[str, Any]
        ] = {}
        command = None
        validation = None
        if type(source) in {AlertBundle, Card13LifecycleAlertSource}:
            bundle = source if type(source) is AlertBundle else source.bundle
            expected_rows[(AuxiliaryTable.ALERT_EVENT, (bundle.event.alert_id,))] = {
                "alert_id": bundle.event.alert_id,
                "severity": bundle.event.alert_class.value,
                "summary_json": {
                    "summary_code": bundle.event.summary_code.value,
                    "trigger_digest": bundle.event.trigger_digest,
                    "closure_digest": bundle.event.closure_digest,
                },
            }
            for ordinal, scope_id in enumerate(bundle.event.scope):
                expected_rows[
                    (AuxiliaryTable.ALERT_SCOPE, (bundle.event.alert_id, str(ordinal)))
                ] = {
                    "alert_id": bundle.event.alert_id,
                    "ordinal": ordinal,
                    "scope_kind": "typed_reference",
                    "scope_id": scope_id,
                }
            expected_rows[
                (
                    AuxiliaryTable.ALERT_DELIVERY_INTENT,
                    (bundle.delivery_intent.delivery_intent_id,),
                )
            ] = {
                "delivery_intent_id": bundle.delivery_intent.delivery_intent_id,
                "alert_id": bundle.event.alert_id,
                "transport_kind": bundle.delivery_intent.channel,
            }
            if bundle.hold is not None:
                expected_rows[(AuxiliaryTable.HOLD, (bundle.hold.hold_id,))] = {
                    "hold_id": bundle.hold.hold_id,
                    "alert_id": bundle.hold.alert_id,
                    "exact_scope_json": list(bundle.hold.scope),
                    "lifecycle": "open",
                }
        elif type(source) is Card13LifecycleHoldResolutionSource:
            resolution_id = f"resolution:card13:{source.digest_sha256[:32]}"
            expected_rows[
                (AuxiliaryTable.HOLD_RESOLUTION, (resolution_id,))
            ] = {
                "resolution_id": resolution_id,
                "hold_id": source.hold_id,
                "authorization_json": {
                    "authorization_digest": source.authorization_digest,
                    "resolution_authorization_digest": (
                        source.resolution_authorization_digest
                    ),
                    "source_digest": source.digest_sha256,
                },
                "resolution_json": {
                    "reason_code": "integrity_reconciled",
                    "remaining_hold_ids": [],
                    "integrity_reconciliation_digest": source.body_mapping()[
                        "integrity_reconciliation_digest"
                    ],
                },
            }
        else:
            command, validation, _capability = source
            if command.kind is CommandKind.ACKNOWLEDGE_ALERT:
                acknowledgement_id = f"ack:{command.command_id}"
                expected_rows[
                    (
                        AuxiliaryTable.ALERT_ACKNOWLEDGEMENT,
                        (acknowledgement_id,),
                    )
                ] = {
                    "acknowledgement_id": acknowledgement_id,
                    "alert_id": command.payload["alert_id"],
                    "principal_id": command.principal.principal_id,
                    "command_request_digest": command.request_digest,
                }
            if validation.resolved_hold_id is not None:
                resolution_id = f"resolution:{command.command_id}"
                expected_rows[(AuxiliaryTable.HOLD_RESOLUTION, (resolution_id,))] = {
                    "resolution_id": resolution_id,
                    "hold_id": validation.resolved_hold_id,
                    "authorization_json": {
                        "command_request_digest": command.request_digest,
                        "principal_id": command.principal.principal_id,
                    },
                    "resolution_json": {
                        "reason_code": validation.reason_code,
                        "remaining_hold_ids": list(validation.remaining_hold_ids),
                    },
                }
        actual_rows: dict[
            tuple[AuxiliaryTable, tuple[str, ...]], Mapping[str, Any]
        ] = {}
        for item in auxiliary_writes:
            spec = _AUXILIARY_SPECS[item.table]
            key = (
                item.table,
                tuple(str(item.values[column]) for column in spec.primary_key),
            )
            if key in actual_rows:
                raise ValueError("Operator projection contains a duplicate row")
            actual_rows[key] = item.values
        if set(actual_rows) != set(expected_rows):
            raise ValueError("Operator rows are not the complete typed-source projection")
        for key, expected in expected_rows.items():
            if canonical_payload(actual_rows[key]).sha256 != canonical_payload(
                expected
            ).sha256:
                raise ValueError("Operator row is not the exact typed-source projection")
        if command is not None and command.kind.value != command_kind:
            raise ValueError("Operator source command kind changed before persistence")
    elif family is RevisionCommandFamily.CARD11:
        source.capability.verify_issued()
        evidence_tables = frozenset(
            {
                AuxiliaryTable.BLOB,
                AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                AuxiliaryTable.EVIDENCE_BLOB,
                AuxiliaryTable.PROVENANCE_EVENT,
                AuxiliaryTable.INDEPENDENCE_DISCLOSURE,
                AuxiliaryTable.CLOSURE_MANIFEST,
            }
        )
        evidence_rows = tuple(
            item for item in auxiliary_writes if item.table in evidence_tables
        )
        _validate_evidence_source_writes(
            source.closure,
            evidence_rows,
            evidence_head_advances,
        )

        evidence_payload_digest = _digest(
            canonical_json_bytes(source.evidence.to_payload())
        )
        binding = source.observation.card11_binding
        expected_rows: dict[
            tuple[AuxiliaryTable, tuple[str, ...]], Mapping[str, Any]
        ] = {
            (AuxiliaryTable.BLOB, (source.blob.sha256,)): {
                "sha256": source.blob.sha256,
                "byte_length": source.blob.length,
                "media_type": source.blob.media_type,
                "encoding": source.blob.encoding,
                "integrity_state": "verified",
                "availability_state": "verified_available",
                "logical_cas_path": source.blob.logical_path,
                "first_verified_at": source.blob.first_verified_at,
                "last_verified_at": source.blob.last_verified_at,
                "quarantine_state": "clear",
            },
            (
                AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                (source.evidence.evidence_id, str(source.evidence.revision)),
            ): {
                "evidence_id": source.evidence.evidence_id,
                "revision": source.evidence.revision,
                "subtype": source.evidence.subtype,
                "subject_json": deep_thaw(source.evidence.subject),
                "exact_scope_json": {"scope": source.evidence.exact_scope},
                "rigor": source.evidence.rigor,
                "limitations_json": list(source.evidence.limitations),
                "non_inferences_json": list(source.evidence.non_inferences),
                "security_json": {
                    "classification": source.evidence.security_classification
                },
                "retention_json": {"policy": source.evidence.retention},
                "availability_state": "verified_available",
                "payload_digest": evidence_payload_digest,
            },
            (
                AuxiliaryTable.EVIDENCE_BLOB,
                (source.evidence.evidence_id, str(source.evidence.revision), "0"),
            ): {
                "evidence_id": source.evidence.evidence_id,
                "evidence_revision": source.evidence.revision,
                "ordinal": 0,
                "role": "primary",
                "blob_sha256": source.blob.sha256,
            },
            (
                AuxiliaryTable.PROVENANCE_EVENT,
                (str(source.provenance["provenance_id"]),),
            ): deep_thaw(source.provenance),
            (
                AuxiliaryTable.INDEPENDENCE_DISCLOSURE,
                (str(source.independence["disclosure_id"]),),
            ): deep_thaw(source.independence),
            (AuxiliaryTable.CLOSURE_MANIFEST, (source.closure.closure_id,)): {
                "closure_id": source.closure.closure_id,
                "root_kind": source.closure.root.target_kind,
                "root_digest": source.closure.manifest_sha256,
                "members_json": [
                    member.to_payload() for member in source.closure.members
                ],
                "contract_json": source.closure.to_payload(),
            },
            (AuxiliaryTable.CARD11_ACTIVATION_BINDING, (source.operation_id,)): {
                "operation_id": source.operation_id,
                "activation_plan_digest": source.activation_plan_digest,
                "observation_digest": source.observation.digest_sha256,
                "closure_id": source.closure.closure_id,
                "closure_digest": source.closure.manifest_sha256,
                "import_manifest_digest": source.import_manifest_digest,
                "source_blob_sha256": source.blob.sha256,
            },
            (AuxiliaryTable.CARD11_CAMPAIGN_OBSERVATION, (source.operation_id,)): {
                "operation_id": source.operation_id,
                "compatibility_version": source.observation.compatibility_version,
                "source_path": binding["campaign_source_path"],
                "source_commit": binding["pushed_commit"],
                "campaign_sha256": source.observation.campaign_sha256,
                "campaign_schema_version": binding["campaign_schema_version"],
                "campaign_status": binding["campaign_status"],
                "protocol_path": binding["protocol_source_path"],
                "protocol_sha256": source.observation.protocol_sha256,
                "canonical_authority_digest": binding[
                    "canonical_authority_digest"
                ],
                "project_ref": binding["canonical_project_ref"],
                "observation_json": source.observation.to_mapping(),
                "observation_digest": source.observation.digest_sha256,
                "closure_id": source.closure.closure_id,
                "source_blob_sha256": source.blob.sha256,
            },
        }
        actual_rows: dict[
            tuple[AuxiliaryTable, tuple[str, ...]], Mapping[str, Any]
        ] = {}
        for item in auxiliary_writes:
            spec = _AUXILIARY_SPECS[item.table]
            key = (
                item.table,
                tuple(str(item.values[column]) for column in spec.primary_key),
            )
            if key in actual_rows:
                raise ValueError("Card11 activation contains a duplicate row")
            actual_rows[key] = item.values
        if set(actual_rows) != set(expected_rows):
            raise ValueError(
                "Card11 activation rows are not the complete typed-source projection"
            )
        for key, expected in expected_rows.items():
            if canonical_payload(actual_rows[key]).sha256 != canonical_payload(
                expected
            ).sha256:
                raise ValueError(
                    f"{key[0].value} row is not the exact Card11 source projection"
                )
    elif family is RevisionCommandFamily.CARD13:
        if writes or evidence_head_advances:
            raise ValueError("Card13 lifecycle has no revision or Evidence projection")
        expected_row = {
            "operation_id": source.snapshot.operation_id,
            "authorization_digest": source.snapshot.authorization_digest,
            "state_sequence": source.snapshot.state_sequence,
            "transition_kind": source.transition,
            "transition_at": source.to_mapping()["transition_at"],
            "writer_epoch": source.writer_epoch,
            "control_snapshot_sha256": source.control_snapshot.digest_sha256,
            "expected_project_commit": source.control_snapshot.project_commit,
            "expected_root_digest": source.control_snapshot.root_digest,
            "expected_canonical_authority_digest": (
                source.control_snapshot.canonical_authority_digest
            ),
            "previous_record_sha256": source.previous_record_sha256,
            "previous_snapshot_sha256": source.to_mapping()[
                "previous_snapshot_sha256"
            ],
            "capability_digest": source.to_mapping()["capability_digest"],
            "capability_json": source.to_mapping()["capability"],
            "snapshot_json": source.snapshot.to_mapping(),
            "snapshot_sha256": source.snapshot.digest_sha256,
            "record_sha256": source.record_sha256,
        }
        if (
            len(auxiliary_writes) != 1
            or auxiliary_writes[0].table
            is not AuxiliaryTable.CARD13_LIFECYCLE_TRANSITION
            or canonical_payload(auxiliary_writes[0].values).sha256
            != canonical_payload(expected_row).sha256
        ):
            raise ValueError(
                "Card13 lifecycle row is not the exact transition projection"
            )
    elif family is RevisionCommandFamily.RECOVERY:
        if writes or auxiliary_writes or evidence_head_advances:
            raise ValueError(
                "Recovery reconciliation observes persisted rows; it cannot author them"
            )
    elif writes or auxiliary_writes or evidence_head_advances:
        raise ValueError("compatibility observation has no persistence projection")


def _validate_card13_alert_rows(
    connection: sqlite3.Connection,
    *,
    bundle: object,
) -> None:
    """Require the exact existing AlertBundle projection in canonical OPERATOR rows."""

    event = connection.execute(
        "SELECT severity, summary_json, proof_neutral FROM alert_event WHERE alert_id = ?",
        (bundle.event.alert_id,),
    ).fetchone()
    scopes = tuple(
        (
            int(row["ordinal"]),
            str(row["scope_kind"]),
            str(row["scope_id"]),
            row["scope_revision"],
        )
        for row in connection.execute(
            "SELECT ordinal, scope_kind, scope_id, scope_revision FROM alert_scope "
            "WHERE alert_id = ? ORDER BY ordinal",
            (bundle.event.alert_id,),
        )
    )
    delivery = connection.execute(
        "SELECT alert_id, transport_kind, lifecycle "
        "FROM alert_delivery_intent WHERE delivery_intent_id = ?",
        (bundle.delivery_intent.delivery_intent_id,),
    ).fetchone()
    hold_rows = tuple(
        connection.execute(
            "SELECT hold_id, alert_id, exact_scope_json, lifecycle FROM hold "
            "WHERE alert_id = ? ORDER BY hold_id",
            (bundle.event.alert_id,),
        )
    )
    expected_summary = {
        "summary_code": bundle.event.summary_code.value,
        "trigger_digest": bundle.event.trigger_digest,
        "closure_digest": bundle.event.closure_digest,
    }
    expected_scopes = tuple(
        (ordinal, "typed_reference", scope_id, None)
        for ordinal, scope_id in enumerate(bundle.event.scope)
    )
    if (
        event is None
        or str(event["severity"]) != bundle.event.alert_class.value
        or loads_strict_json_object(str(event["summary_json"])) != expected_summary
        or not bool(event["proof_neutral"])
        or scopes != expected_scopes
        or delivery is None
        or str(delivery["alert_id"]) != bundle.event.alert_id
        or str(delivery["transport_kind"]) != "task_only"
        or str(delivery["lifecycle"]) != "inactive"
    ):
        raise WorkspaceIntegrityError(
            "Card13 alert receipt lacks its exact canonical OPERATOR projection"
        )
    if bundle.hold is None:
        if hold_rows:
            raise WorkspaceIntegrityError("Card13 class-D diagnostic cannot own a hold")
    else:
        if len(hold_rows) != 1:
            raise WorkspaceIntegrityError("Card13 A2 alert requires its one exact hold")
        hold = hold_rows[0]
        if (
            str(hold["hold_id"]) != bundle.hold.hold_id
            or str(hold["alert_id"]) != bundle.event.alert_id
            or loads_strict_json(str(hold["exact_scope_json"]))
            != list(bundle.hold.scope)
            or str(hold["lifecycle"]) != "open"
        ):
            raise WorkspaceIntegrityError("Card13 A2 hold projection is not exact")


def _validate_card13_restrictive_alert_receipt(
    connection: sqlite3.Connection,
    *,
    binding: Mapping[str, Any],
    prior_snapshot: Mapping[str, Any],
    prior_record_sha256: str,
) -> None:
    from .card13_lifecycle import (
        _card13_alert_bundle_digest,
        _restrictive_alert_bundle,
        _snapshot_from_mapping,
    )

    snapshot = _snapshot_from_mapping(deep_thaw(prior_snapshot))
    bundle = _restrictive_alert_bundle(
        snapshot,
        project_id=str(binding["project_id"]),
    )
    bundle_digest = _card13_alert_bundle_digest(bundle)
    source_body = {
        "kind": "card13_lifecycle_alert_source",
        "role": "restrictive_control",
        "operation_id": snapshot.operation_id,
        "authorization_digest": snapshot.authorization_digest,
        "writer_epoch": int(binding["writer_epoch"]),
        "fence_generation": snapshot.provider_fence_generation,
        "lifecycle_record_sha256": prior_record_sha256,
        "lifecycle_snapshot_sha256": snapshot.digest_sha256,
        "bundle": bundle.to_mapping(),
        "bundle_digest": bundle_digest,
        "reconciliation": None,
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }
    source_digest = canonical_payload(source_body).sha256
    command_id = (
        f"command.card13.alert.restrictive_control.{source_digest[:24]}"
    )
    result_row = connection.execute(
        "SELECT actor, result_json FROM command_result WHERE command_id = ?",
        (command_id,),
    ).fetchone()
    expected_result = {
        "alert_id": bundle.event.alert_id,
        "alert_class": "D",
        "bundle_digest": bundle_digest,
        "hold_id": None,
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }
    if (
        snapshot.required_restrictive_alert_bundle_digest != bundle_digest
        or result_row is None
        or str(result_row["actor"]) != binding["writer_owner"]
        or loads_strict_json_object(str(result_row["result_json"])).get("result")
        != expected_result
    ):
        raise WorkspaceIntegrityError(
            "Card13 restrictive alert receipt is not backed by its exact OPERATOR command"
        )
    _validate_card13_alert_rows(connection, bundle=bundle)


def _validate_card13_current_fence_a2_resolved(
    connection: sqlite3.Connection,
    *,
    snapshot: Mapping[str, Any],
) -> None:
    from .card13_lifecycle import _card13_alert_id, _snapshot_from_mapping

    lifecycle = _snapshot_from_mapping(deep_thaw(snapshot))
    alert_id = _card13_alert_id(
        operation_id=lifecycle.operation_id,
        fence_generation=lifecycle.provider_fence_generation,
        role="integrity_reconciliation",
    )
    alert = connection.execute(
        "SELECT alert_id FROM alert_event WHERE alert_id = ?", (alert_id,)
    ).fetchone()
    if alert is None:
        return
    hold_id = f"hold:{alert_id}"
    hold = connection.execute(
        "SELECT hold_id FROM hold WHERE hold_id = ? AND alert_id = ?",
        (hold_id, alert_id),
    ).fetchone()
    resolution = connection.execute(
        "SELECT authorization_json FROM hold_resolution WHERE hold_id = ?",
        (hold_id,),
    ).fetchone()
    expected_capability = lifecycle.reconciliation_authorization_capability_digest
    if hold is None or resolution is None or expected_capability is None:
        raise StaleCommandError(
            "provider reconciliation cannot complete while current-fence A2 is unresolved"
        )
    resolution_authorization = loads_strict_json_object(
        str(resolution["authorization_json"])
    )
    if (
        resolution_authorization.get("authorization_digest")
        != lifecycle.authorization_digest
        or resolution_authorization.get("resolution_authorization_digest")
        != expected_capability
    ):
        raise WorkspaceIntegrityError(
            "current-fence A2 resolution lacks exact reconcile authority"
        )


def _validate_persisted_card13_lifecycle(
    connection: sqlite3.Connection,
    *,
    auxiliary_writes: Sequence[AuxiliaryWrite],
    store_now: str,
) -> None:
    """Enforce the operation-local monotone lifecycle head inside the write txn."""

    if (
        len(auxiliary_writes) != 1
        or auxiliary_writes[0].table
        is not AuxiliaryTable.CARD13_LIFECYCLE_TRANSITION
    ):
        raise WorkspaceIntegrityError("Card13 lifecycle transition row is incomplete")
    values = auxiliary_writes[0].values
    operation_id = str(values["operation_id"])
    authorization_digest = str(values["authorization_digest"])
    state_sequence = int(values["state_sequence"])
    previous_record_sha256 = values.get("previous_record_sha256")
    metadata = connection.execute(
        "SELECT * FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    if metadata is None or (
        int(metadata["current_project_commit"])
        != int(values["expected_project_commit"])
        or str(metadata["current_root_digest"]) != str(values["expected_root_digest"])
        or str(metadata["canonical_authority_digest"])
        != str(values["expected_canonical_authority_digest"])
        or int(metadata["current_writer_epoch"] or 0) != int(values["writer_epoch"])
    ):
        raise StaleCommandError(
            "Card13 lifecycle source is not bound to the current control state"
        )
    binding = _card13_nonsecret_qualification_binding(
        connection,
        metadata=metadata,
    )
    if (
        operation_id != binding["operation_id"]
        or authorization_digest != binding["authorization_digest"]
        or int(values["writer_epoch"]) != int(binding["writer_epoch"])
    ):
        raise StaleCommandError(
            "Card13 lifecycle transition differs from its qualification genesis"
        )
    try:
        transition_at = datetime.fromisoformat(
            str(values["transition_at"]).replace("Z", "+00:00")
        ).astimezone(timezone.utc)
        current_time = datetime.fromisoformat(
            str(store_now).replace("Z", "+00:00")
        ).astimezone(timezone.utc)
        genesis_time = datetime.fromisoformat(
            str(binding["created_at"]).replace("Z", "+00:00")
        ).astimezone(timezone.utc)
    except (TypeError, ValueError) as exc:
        raise WorkspaceIntegrityError(
            "Card13 lifecycle timestamps are not exact UTC values"
        ) from exc
    if (
        transition_at < genesis_time
        or transition_at > current_time
        or (current_time - transition_at).total_seconds() > 5
    ):
        raise StaleCommandError(
            "Card13 lifecycle transition time is backdated or ahead of the store clock"
        )
    head = connection.execute(
        "SELECT authorization_digest, state_sequence, record_sha256, "
        "snapshot_json, snapshot_sha256, transition_at "
        "FROM card13_lifecycle_transition WHERE operation_id = ? "
        "ORDER BY state_sequence DESC LIMIT 1",
        (operation_id,),
    ).fetchone()
    prior_snapshot: Mapping[str, Any] | None = None
    if head is None:
        if state_sequence != 1 or previous_record_sha256 is not None:
            raise StaleCommandError(
                "Card13 lifecycle initialization is absent or not sequence one"
            )
        if values.get("previous_snapshot_sha256") is not None:
            raise StaleCommandError("Card13 initialization has a predecessor snapshot")
    else:
        if (
            str(head["authorization_digest"]) != authorization_digest
            or state_sequence != int(head["state_sequence"]) + 1
            or previous_record_sha256 != str(head["record_sha256"])
            or values.get("previous_snapshot_sha256")
            != str(head["snapshot_sha256"])
        ):
            raise StaleCommandError(
                "Card13 lifecycle transition is stale, nonmonotone, or cross-authorization"
            )
        try:
            predecessor_time = datetime.fromisoformat(
                str(head["transition_at"]).replace("Z", "+00:00")
            ).astimezone(timezone.utc)
        except (TypeError, ValueError) as exc:
            raise WorkspaceIntegrityError(
                "persisted Card13 predecessor time is invalid"
            ) from exc
        if transition_at < predecessor_time:
            raise StaleCommandError(
                "Card13 lifecycle transition time is nonmonotone"
            )
        try:
            prior_snapshot = loads_strict_json_object(str(head["snapshot_json"]))
        except ValueError as exc:
            raise WorkspaceIntegrityError(
                "persisted Card13 predecessor snapshot is not strict JSON"
            ) from exc
        if canonical_payload(prior_snapshot).sha256 != str(head["snapshot_sha256"]):
            raise WorkspaceIntegrityError(
                "persisted Card13 predecessor snapshot digest mismatch"
            )
    snapshot = deep_thaw(values["snapshot_json"])
    capability_document = (
        deep_thaw(values["capability_json"])
        if values.get("capability_json") is not None
        else None
    )
    if (
        (capability_document is None) != (values.get("capability_digest") is None)
        or (
            capability_document is not None
            and canonical_payload(capability_document).sha256
            != values["capability_digest"]
        )
    ):
        raise WorkspaceIntegrityError(
            "Card13 lifecycle capability body and digest disagree"
        )
    if not set(snapshot.get("allowed_arm_keys", ())).issubset(binding["arm_keys"]):
        raise StaleCommandError(
            "Card13 lifecycle arm scope differs from its qualification genesis"
        )
    record_material = {
        "kind": "card13_lifecycle_transition",
        "operation_id": operation_id,
        "authorization_digest": authorization_digest,
        "state_sequence": state_sequence,
        "transition": values["transition_kind"],
        "transition_at": values["transition_at"],
        "writer_epoch": values["writer_epoch"],
        "control_snapshot_sha256": values["control_snapshot_sha256"],
        "expected_project_commit": values["expected_project_commit"],
        "expected_root_digest": values["expected_root_digest"],
        "expected_canonical_authority_digest": values[
            "expected_canonical_authority_digest"
        ],
        "previous_record_sha256": previous_record_sha256,
        "previous_snapshot_sha256": values.get("previous_snapshot_sha256"),
        "capability_digest": values.get("capability_digest"),
        "capability": capability_document,
        "snapshot": snapshot,
        "snapshot_sha256": values["snapshot_sha256"],
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }
    if (
        canonical_payload(snapshot).sha256 != values["snapshot_sha256"]
        or canonical_payload(record_material).sha256 != values["record_sha256"]
    ):
        raise WorkspaceIntegrityError("Card13 lifecycle transition record digest mismatch")
    from .card13_lifecycle import (
        Card13LifecycleError,
        _validate_persisted_card13_lifecycle_delta,
    )

    try:
        _validate_persisted_card13_lifecycle_delta(
            prior_snapshot,
            snapshot,
            transition=str(values["transition_kind"]),
            capability_digest=(
                str(values["capability_digest"])
                if values.get("capability_digest") is not None
                else None
            ),
            authorization_mapping=binding["authorization"],
            capability_mapping=capability_document,
            transition_at=str(values["transition_at"]),
        )
    except Card13LifecycleError as exc:
        raise WorkspaceIntegrityError(
            "Card13 lifecycle transition fails persisted authority validation"
        ) from exc
    transition_kind = str(values["transition_kind"])
    if transition_kind.startswith("restrictive_alert_persisted:"):
        if prior_snapshot is None or head is None:
            raise WorkspaceIntegrityError(
                "restrictive alert receipt requires its lifecycle predecessor"
            )
        _validate_card13_restrictive_alert_receipt(
            connection,
            binding=binding,
            prior_snapshot=prior_snapshot,
            prior_record_sha256=str(head["record_sha256"]),
        )
    if transition_kind.startswith("provider_reconciled:"):
        if prior_snapshot is None:
            raise WorkspaceIntegrityError(
                "provider reconciliation completion requires its lifecycle predecessor"
            )
        _validate_card13_current_fence_a2_resolved(
            connection,
            snapshot=prior_snapshot,
        )
    if values["transition_kind"] == "shadow_activated":
        for other in connection.execute(
            "SELECT t.operation_id, t.snapshot_json FROM card13_lifecycle_transition t "
            "WHERE t.operation_id <> ? AND NOT EXISTS ("
            "SELECT 1 FROM card13_lifecycle_transition newer "
            "WHERE newer.operation_id = t.operation_id "
            "AND newer.state_sequence > t.state_sequence)",
            (operation_id,),
        ):
            try:
                other_snapshot = loads_strict_json_object(str(other["snapshot_json"]))
            except ValueError as exc:
                raise WorkspaceIntegrityError(
                    "competing Card13 lifecycle snapshot is not strict JSON"
                ) from exc
            if (
                other_snapshot.get("active_coordination_epoch", {}).get("owner")
                == "shadow_qualification"
            ):
                raise StaleCommandError(
                    "another Card13 operation already owns shadow coordination"
                )


def _card13_nonsecret_qualification_binding(
    connection: sqlite3.Connection,
    *,
    metadata: sqlite3.Row | None = None,
) -> Mapping[str, Any]:
    """Verify and return the sole disposable Card13 A-F genesis binding."""

    metadata = metadata or connection.execute(
        "SELECT * FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    if metadata is None or (
        str(metadata["operating_mode"]) != "card13_nonsecret_qualification"
        or int(metadata["root_digest_version"]) != 3
    ):
        raise WorkspaceIntegrityError(
            "Card13 nonsecret qualification requires its dedicated operating mode"
        )
    rows = tuple(
        connection.execute(
            "SELECT * FROM card13_shadow_qualification_binding ORDER BY operation_id"
        )
    )
    if len(rows) != 1:
        raise WorkspaceIntegrityError(
            "Card13 nonsecret qualification requires one exact genesis binding"
        )
    row = rows[0]
    values = {
        column: row[column]
        for column in _AUXILIARY_SPECS[
            AuxiliaryTable.CARD13_SHADOW_QUALIFICATION_BINDING
        ].columns
        if column != "row_digest"
    }
    try:
        authorization_document = loads_strict_json_object(
            str(row["authorization_json"])
        )
        arm_keys = loads_strict_json(str(row["arm_keys_json"]))
        campaign_epoch = loads_strict_json_object(str(row["campaign_epoch_json"]))
    except (TypeError, ValueError) as exc:
        raise WorkspaceIntegrityError(
            "Card13 nonsecret qualification binding JSON is invalid"
        ) from exc
    if (
        _row_digest("card13_shadow_qualification_binding", values)
        != str(row["row_digest"])
        or canonical_payload(authorization_document).sha256
        != str(row["authorization_digest"])
        or authorization_document.get("scope", {}).get("operation_id")
        != row["operation_id"]
        or authorization_document.get("scope", {}).get("project_id")
        != row["project_id"]
        or authorization_document.get("scope", {}).get("source_commit")
        != row["source_commit"]
        or authorization_document.get("scope", {}).get("configuration_digest")
        != row["configuration_digest"]
        or authorization_document.get("scope", {}).get(
            "qualification_plan_digest"
        )
        != row["qualification_plan_digest"]
        or authorization_document.get("scope", {}).get("provider_id")
        != row["provider_id"]
        or authorization_document.get("scope", {}).get("provider_profile")
        != row["provider_profile"]
        or authorization_document.get("scope", {}).get("budget_digest")
        != row["budget_digest"]
        or tuple(authorization_document.get("scope", {}).get("arm_keys", ()))
        != tuple(arm_keys)
        or authorization_document.get("campaign_epoch") != campaign_epoch
        or str(row["project_id"]) != str(metadata["project_id"])
        or str(row["canonical_authority_digest"])
        != str(metadata["canonical_authority_digest"])
        or str(row["root_identity"]) != str(metadata["root_identity"])
        or int(row["writer_epoch"]) != 1
        or metadata["current_writer_epoch"] is None
        or int(metadata["current_writer_epoch"]) != int(row["writer_epoch"])
        or str(metadata["lifecycle"]) != "active"
        or not isinstance(arm_keys, list)
        or not arm_keys
        or any(not isinstance(item, str) or not item for item in arm_keys)
        or len(set(arm_keys)) != len(arm_keys)
        or not isinstance(campaign_epoch, Mapping)
        or campaign_epoch.get("owner") != "campaign"
        or row["qualification_scope"] != "nonsecret"
        or row["provider_execution"] != "fake_inert"
        or row["stage_ceiling"] != "C13-F"
        or row["mission_effect"] != "none"
        or row["strategy_effect"] != "none"
        or row["canonical_effect"] != "none"
        or row["mathematical_effect"] != "none"
        or int(row["live_effects_permitted"]) != 0
    ):
        raise WorkspaceIntegrityError(
            "Card13 nonsecret qualification genesis binding is invalid"
        )
    return deep_freeze(
        {
            **values,
            "row_digest": str(row["row_digest"]),
            "authorization": authorization_document,
            "arm_keys": arm_keys,
            "campaign_epoch": campaign_epoch,
        }
    )


def _validate_persisted_operator_control(
    connection: sqlite3.Connection,
    *,
    command_kind: str,
    request: Mapping[str, Any],
    auxiliary_writes: Sequence[AuxiliaryWrite],
) -> None:
    """Recheck operator actions against persisted state inside the writer transaction."""

    if command_kind == "persist_alert_bundle":
        return
    payload = request.get("payload")
    target = request.get("target")
    if not isinstance(payload, Mapping) or not isinstance(target, Mapping):
        raise StaleCommandError("operator command lacks its exact persisted target binding")

    if command_kind == "acknowledge_alert":
        alert_id = payload.get("alert_id")
        alert = connection.execute(
            "SELECT alert_id FROM alert_event WHERE alert_id = ?",
            (alert_id,),
        ).fetchone()
        if alert is None:
            raise StaleCommandError(
                "an alert must be durably originated before it can be acknowledged"
            )
        if target != {
            "target_kind": "alert",
            "target_id": alert_id,
            "target_revision": 1,
        }:
            raise StaleCommandError("alert acknowledgement target is not the stored event")
        if any(
            write.table is not AuxiliaryTable.ALERT_ACKNOWLEDGEMENT
            for write in auxiliary_writes
        ):
            raise WorkspaceIntegrityError(
                "alert acknowledgement attempted another operator lifecycle write"
            )
        return

    expected_class = {
        "resolve_a1_hold": "A1",
        "resolve_a2_hold": "A2",
        "resolve_b_hold": "B",
    }.get(command_kind)
    if expected_class is None:
        return
    hold_id = payload.get("hold_id")
    hold = connection.execute(
        "SELECT h.hold_id, h.alert_id, h.exact_scope_json, h.lifecycle, "
        "a.severity, a.summary_json FROM hold h "
        "JOIN alert_event a ON a.alert_id = h.alert_id "
        "WHERE h.hold_id = ? AND NOT EXISTS("
        "SELECT 1 FROM hold_resolution r WHERE r.hold_id = h.hold_id)",
        (hold_id,),
    ).fetchone()
    if hold is None or str(hold["lifecycle"]) != "open":
        raise StaleCommandError("operator hold is absent, closed, or already resolved")
    try:
        hold_scope_value = loads_strict_json(str(hold["exact_scope_json"]))
        alert_summary = loads_strict_json_object(str(hold["summary_json"]))
    except ValueError as exc:
        raise WorkspaceIntegrityError("persisted operator hold is not strict JSON") from exc
    if not isinstance(hold_scope_value, list) or any(
        not isinstance(item, str) for item in hold_scope_value
    ):
        raise WorkspaceIntegrityError("persisted operator hold scope is invalid")
    hold_scope = tuple(sorted(hold_scope_value))
    alert_scope = tuple(
        str(row["scope_id"])
        for row in connection.execute(
            "SELECT scope_id FROM alert_scope WHERE alert_id = ? ORDER BY ordinal",
            (hold["alert_id"],),
        )
    )
    requested_scope_value = payload.get("target_scope")
    requested_scope = (
        tuple(sorted(requested_scope_value))
        if isinstance(requested_scope_value, (list, tuple))
        and all(isinstance(item, str) for item in requested_scope_value)
        else ()
    )
    if (
        str(hold["severity"]) != expected_class
        or payload.get("alert_id") != str(hold["alert_id"])
        or requested_scope != hold_scope
        or alert_scope != hold_scope
        or payload.get("closure_digest") != alert_summary.get("closure_digest")
        or target
        != {
            "target_kind": "hold",
            "target_id": hold_id,
            "target_revision": 1,
        }
    ):
        raise StaleCommandError(
            "operator hold resolution does not match persisted class/event/scope/closure/target"
        )

    unresolved: list[tuple[str, str, frozenset[str]]] = []
    for row in connection.execute(
        "SELECT h.hold_id, a.severity, h.exact_scope_json FROM hold h "
        "JOIN alert_event a ON a.alert_id = h.alert_id "
        "WHERE h.lifecycle = 'open' AND NOT EXISTS("
        "SELECT 1 FROM hold_resolution r WHERE r.hold_id = h.hold_id) "
        "ORDER BY h.hold_id"
    ):
        scope_value = loads_strict_json(str(row["exact_scope_json"]))
        if not isinstance(scope_value, list) or any(
            not isinstance(item, str) for item in scope_value
        ):
            raise WorkspaceIntegrityError("persisted unresolved hold scope is invalid")
        unresolved.append(
            (
                str(row["hold_id"]),
                str(row["severity"]),
                frozenset(scope_value),
            )
        )
    if expected_class == "A1" and any(
        severity == "A2" and scope.intersection(hold_scope)
        for other_id, severity, scope in unresolved
        if other_id != hold_id
    ):
        raise StaleCommandError("A2 contamination has precedence over A1 resolution")
    remaining_ids = tuple(
        other_id for other_id, _severity, _scope in unresolved if other_id != hold_id
    )
    resolution_rows = tuple(
        write for write in auxiliary_writes if write.table is AuxiliaryTable.HOLD_RESOLUTION
    )
    if len(resolution_rows) != 1:
        raise WorkspaceIntegrityError("operator resolution requires one exact resolution row")
    resolution_json = resolution_rows[0].values.get("resolution_json")
    if (
        not isinstance(resolution_json, Mapping)
        or tuple(resolution_json.get("remaining_hold_ids", ())) != remaining_ids
    ):
        raise StaleCommandError(
            "operator resolution remaining-hold set is stale or caller-constructed"
        )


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
                "terminal_history_digest": canonical_payload(write.terminal_history).sha256,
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
        "canonical_effect": "none",
    }
    return _digest(canonical_json_bytes(material))


def _bound_revision_command_request(
    *,
    project_id: str,
    root_identity: str,
    command_id: str,
    command_kind: str,
    actor: str,
    request: Mapping[str, Any],
    prepared: Sequence[
        tuple[
            RevisionWrite,
            CanonicalPayload,
            CanonicalPayload,
            CanonicalPayload,
        ]
    ],
    frozen_auxiliary: Sequence[AuxiliaryWrite],
    evidence_head_advances: Sequence[EvidenceHeadAdvance],
    frozen_result: Mapping[str, Any],
    authorization: Mapping[str, Any] | None,
    command_authority: RevisionCommandAuthority,
    expected_project_commit: int,
    expected_root_digest: str,
    expected_canonical_authority_digest: str,
) -> CanonicalPayload:
    """Build the one canonical command envelope persisted as request_digest."""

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
                    "authorization_digest": write_authorization.sha256,
                    "terminal_history_digest": terminal_payload.sha256,
                    "created_session_id": write.created_session_id,
                    "created_evidence_id": write.created_evidence_id,
                }
                for (
                    write,
                    payload,
                    write_authorization,
                    terminal_payload,
                ) in prepared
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
            "authorization": authorization or {},
            "command_authority": {
                "family": command_authority.family.value,
                "source_kind": command_authority.source_kind,
                "source_digest": command_authority.source_digest,
                "envelope_digest": command_authority.envelope_digest,
                "bound_root_identity": command_authority.bound_root_identity,
                "card11_capability_digest": (
                    command_authority.card11_capability_digest
                ),
                "card11_capability_nonce": command_authority.card11_capability_nonce,
                "card13_authorization_digest": (
                    command_authority.card13_authorization_digest
                ),
            },
            "expected_project_commit": expected_project_commit,
            "expected_root_digest": expected_root_digest,
            "expected_canonical_authority_digest": (
                expected_canonical_authority_digest
            ),
            "canonical_effect": "none",
        }
    )


def _issue_revision_command_authority(
    *,
    family: RevisionCommandFamily,
    source: object,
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
    authorization: Mapping[str, Any] | None = None,
    expected_project_commit: int,
    expected_root_digest: str,
    expected_canonical_authority_digest: str,
) -> RevisionCommandAuthority:
    """Internal seam called only after the named domain validates ``source``."""

    family = RevisionCommandFamily(family)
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
        authorization=authorization,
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
    envelope_digest = _revision_command_envelope_digest(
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
        authorization=authorization,
        expected_project_commit=expected_project_commit,
        expected_root_digest=expected_root_digest,
        expected_canonical_authority_digest=expected_canonical_authority_digest,
    )
    required_head_digests: tuple[tuple[str, str], ...] = ()
    from .attempt_contract import AttemptSettlementTransition
    from .mission_model import MissionBundle, MissionStateTransitionCertificate

    mission_snapshot_before_digest: str | None = None
    mission_snapshot_before_json: str | None = None
    mission_snapshot_after_digest: str | None = None
    mission_snapshot_after_json: str | None = None
    bound_writer_epoch: int | None = None
    operator_capability_digest: str | None = None
    card11_capability_digest: str | None = None
    card11_capability_nonce: str | None = None
    card13_authorization_digest: str | None = None

    if type(source) is MissionStateTransitionCertificate:
        before_records = _mission_source_records(source.before_mission)
        required_head_digests = tuple(
            sorted(
                (object_key, canonical_payload(payload).sha256)
                for object_key, payload in before_records.items()
            )
        )
        (
            mission_snapshot_before_digest,
            mission_snapshot_before_json,
        ) = _mission_bundle_snapshot_material(source.before_mission)
        (
            mission_snapshot_after_digest,
            mission_snapshot_after_json,
        ) = _mission_bundle_snapshot_material(source.after_mission)
    elif type(source) is AttemptSettlementTransition:
        before_records = _mission_source_records(source.before_mission)
        required_head_digests = tuple(
            sorted(
                (object_key, canonical_payload(payload).sha256)
                for object_key, payload in before_records.items()
                if TypedWorkspaceId.parse(object_key).kind
                in {IdentityKind.MISSION, IdentityKind.SESSION}
            )
        )
        (
            mission_snapshot_before_digest,
            mission_snapshot_before_json,
        ) = _mission_bundle_snapshot_material(source.before_mission)
        (
            mission_snapshot_after_digest,
            mission_snapshot_after_json,
        ) = _mission_bundle_snapshot_material(source.after_mission)
    elif family is RevisionCommandFamily.MISSION and type(source) is MissionBundle:
        (
            mission_snapshot_after_digest,
            mission_snapshot_after_json,
        ) = _mission_bundle_snapshot_material(source)
    elif source_kind == "operator_command_capability":
        capability = source[2]
        capability.verify_issued()
        bound_writer_epoch = capability.state.writer_epoch
        operator_capability_digest = capability.digest_sha256
    elif family is RevisionCommandFamily.CARD11:
        capability = source.capability
        capability.verify_issued()
        bound_writer_epoch = capability.writer_epoch
        card11_capability_digest = capability.digest_sha256
        card11_capability_nonce = capability.nonce
    elif family is RevisionCommandFamily.CARD13:
        source.verify_issued()
        bound_writer_epoch = source.writer_epoch
        card13_authorization_digest = source.authorization.authorization_digest
    elif type(source) is Card13QualificationEvidenceSource:
        source.verify_issued()
        bound_writer_epoch = source.writer_epoch
        card13_authorization_digest = source.authorization_digest
    elif source_kind in {
        "card13_lifecycle_alert",
        "card13_lifecycle_hold_resolution",
    }:
        source.verify_issued()
        bound_writer_epoch = source.writer_epoch
        card13_authorization_digest = source.authorization_digest
    authority = RevisionCommandAuthority(
        family=family,
        source_kind=source_kind,
        source_digest=source_digest,
        envelope_digest=envelope_digest,
        required_head_digests=required_head_digests,
        mission_snapshot_before_digest=mission_snapshot_before_digest,
        mission_snapshot_before_json=mission_snapshot_before_json,
        mission_snapshot_after_digest=mission_snapshot_after_digest,
        mission_snapshot_after_json=mission_snapshot_after_json,
        bound_root_identity=root_identity,
        bound_writer_epoch=bound_writer_epoch,
        operator_capability_digest=operator_capability_digest,
        card11_capability_digest=card11_capability_digest,
        card11_capability_nonce=card11_capability_nonce,
        card13_authorization_digest=card13_authorization_digest,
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


def _expected_state(
    metadata: sqlite3.Row,
    *,
    expected_project_commit: int,
    expected_root_digest: str,
    expected_canonical_authority_digest: str,
) -> None:
    if not isinstance(expected_project_commit, int) or isinstance(expected_project_commit, bool):
        raise TypeError("expected_project_commit is required and must be an integer")
    if int(metadata["current_project_commit"]) != expected_project_commit:
        raise StaleCommandError("expected project commit is stale")
    if str(metadata["current_root_digest"]) != expected_root_digest:
        raise StaleCommandError("expected project root digest is stale")
    if str(metadata["canonical_authority_digest"]) != expected_canonical_authority_digest:
        raise StaleCommandError("expected canonical authority digest is stale")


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


def _writer_digest(values: Mapping[str, Any]) -> str:
    return _row_digest(
        "writer_epoch",
        {column: values[column] for column in _WRITER_DIGEST_COLUMNS},
    )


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
        """Explicitly initialize one offline workspace at a validated root."""

        actor = _require_text(actor, "actor")
        paths.revalidate_physical()
        if paths.database.exists():
            raise WorkspaceAlreadyInitializedError(
                f"workspace database already exists: {paths.database}"
            )
        paths.root.mkdir(parents=True, exist_ok=True)
        for directory in (paths.cas_sha256, paths.staging, paths.backups, paths.recovery):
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
        authority = canonical_payload(canonical_authority)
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
                root_digest = store._head_root_digest(
                    connection,
                    canonical_authority_digest=authority.sha256,
                )
                connection.execute(
                    "INSERT INTO workspace_metadata("
                    "singleton, project_id, application_version, schema_version, root_identity, "
                    "lifecycle, canonical_authority_json, canonical_authority_digest, "
                    "current_writer_epoch, current_project_commit, current_root_digest, "
                    "transition_head_digest, created_at, updated_at"
                    ") VALUES (1, ?, ?, ?, ?, 'offline', ?, ?, NULL, 0, ?, NULL, ?, ?)",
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
    def initialize_card13_nonsecret_qualification(
        cls,
        paths: WorkspacePaths,
        *,
        project_id: str,
        canonical_authority: Mapping[str, Any],
        actor: str,
        authorization: object,
        configuration: object,
        clock: Callable[[], str] = _utc_now,
        observer: WorkspaceObserver = NOOP_WORKSPACE_OBSERVER,
        observation_environment: ObservationEnvironment = ObservationEnvironment.LOCAL,
    ) -> tuple["WorkspaceStore", WriterLease]:
        """Atomically provision the disposable, software-only Card13 A-F root.

        This is not an in-place conversion and is not a live Card13-G or Mission
        activation path.  The exact writer epoch and operating mode are born in
        the same transaction as the immutable nonsecret qualification binding.
        """

        from .card13_contract import Card13ContractDocument
        from .card13_lifecycle import Card13Authorization

        if type(authorization) is not Card13Authorization:
            raise TypeError("Card13 initialization requires its exact authorization")
        if type(configuration) is not Card13ContractDocument:
            raise TypeError("Card13 initialization requires the frozen configuration")
        actor = _require_text(actor, "actor")
        project_id = _require_text(project_id, "project_id")
        document = deep_thaw(configuration.document)
        scope = authorization.scope
        now = clock()
        try:
            now_value = datetime.fromisoformat(now.replace("Z", "+00:00")).astimezone(
                timezone.utc
            )
        except (TypeError, ValueError) as exc:
            raise ValueError("Card13 initializer clock must return exact UTC") from exc
        if (
            scope.project_id != project_id
            or authorization.is_expired(now_value)
            or now_value < authorization.issued_at
            or configuration.digest_sha256
            != _digest(canonical_json_bytes(configuration.document))
            or document.get("configuration_sha256") != scope.configuration_digest
            or document.get("source_commit") != scope.source_commit
            or document.get("provider_id") != scope.provider_id
            or document.get("provider_profile") != scope.provider_profile
            or _digest(canonical_json_bytes(document.get("budget_profile")))
            != scope.budget_digest
            or document.get("provider_id") != "fake_provider"
            or document.get("provider_profile") != "fake-provider.v1"
            or document.get("network_policy") != "denied"
            or document.get("network_allowlist", ())
            or document.get("budget_profile", {}).get("max_cost_usd") != 0
            or document.get("no_effects")
            != {
                "canonical": "none",
                "mathematical": "none",
                "strategy": "none",
                "public": "none",
                "mission_coordination": "inactive",
            }
        ):
            raise WorkspaceIntegrityError(
                "Card13 nonsecret authorization/configuration binding is invalid"
            )
        source_tree_sha256 = document.get("source_tree_sha256")
        campaign_observation_sha256 = document.get("campaign_observation_sha256")
        if not isinstance(source_tree_sha256, str) or not re.fullmatch(
            r"[0-9a-f]{64}", source_tree_sha256
        ):
            raise WorkspaceIntegrityError("Card13 source-tree binding is invalid")
        if not isinstance(campaign_observation_sha256, str) or not re.fullmatch(
            r"[0-9a-f]{64}", campaign_observation_sha256
        ):
            raise WorkspaceIntegrityError("Card13 Campaign observation is invalid")
        authority = canonical_payload(canonical_authority)
        paths.revalidate_physical()
        if paths.root.exists() or paths.root.is_symlink() or paths.database.exists():
            raise WorkspaceAlreadyInitializedError(
                "Card13 nonsecret qualification requires an absent disposable root"
            )
        paths.root.mkdir(parents=True, exist_ok=False)
        for directory in (paths.cas_sha256, paths.staging, paths.backups, paths.recovery):
            directory.mkdir(parents=True, exist_ok=False)
        paths = WorkspacePaths.from_root(paths.root)
        paths.revalidate_physical(require_root=True)
        store = cls(
            paths,
            project_id,
            clock=clock,
            observer=observer,
            observation_environment=observation_environment,
        )
        capability_body = {
            "schema_version": "mathematical_research.card13_nonsecret_provisioning.v1",
            "project_id": project_id,
            "operation_id": scope.operation_id,
            "authorization_digest": authorization.authorization_digest,
            "configuration_digest": scope.configuration_digest,
            "qualification_plan_digest": scope.qualification_plan_digest,
            "source_commit": scope.source_commit,
            "source_tree_sha256": source_tree_sha256,
            "provider_id": scope.provider_id,
            "provider_profile": scope.provider_profile,
            "budget_digest": scope.budget_digest,
            "arm_keys": list(scope.arm_keys),
            "campaign_epoch": deep_thaw(authorization.campaign_epoch.to_mapping()),
            "campaign_observation_sha256": campaign_observation_sha256,
            "canonical_authority_digest": authority.sha256,
            "root_identity": paths.root_identity,
            "writer_epoch": 1,
            "writer_owner": actor,
            "qualification_scope": "nonsecret",
            "provider_execution": "fake_inert",
            "stage_ceiling": "C13-F",
            "mission_effect": "none",
            "strategy_effect": "none",
            "canonical_effect": "none",
            "mathematical_effect": "none",
            "live_effects_permitted": False,
            "created_at": now,
        }
        provisioning = _issue_card13_nonsecret_provisioning_capability(
            capability_body
        )
        migration_capability = _genesis_migration_capability(
            paths.database,
            root_identity=paths.root_identity,
        )
        connection = _connect_workspace(paths.database)
        try:
            _apply_migrations(
                connection,
                applied_at=now,
                capability=migration_capability,
            )
            connection.execute("BEGIN IMMEDIATE")
            try:
                provisioning.verify_issued()
                connection.execute(
                    "INSERT INTO workspace_metadata("
                    "singleton, project_id, application_version, schema_version, "
                    "root_identity, lifecycle, canonical_authority_json, "
                    "canonical_authority_digest, current_writer_epoch, "
                    "current_project_commit, current_root_digest, "
                    "transition_head_digest, created_at, updated_at, operating_mode, "
                    "root_digest_version) VALUES "
                    "(1, ?, ?, ?, ?, 'active', ?, ?, 1, 0, ?, NULL, ?, ?, "
                    "'card13_nonsecret_qualification', 3)",
                    (
                        project_id,
                        APPLICATION_VERSION,
                        SCHEMA_VERSION,
                        paths.root_identity,
                        authority.text,
                        authority.sha256,
                        "0" * 64,
                        now,
                        now,
                    ),
                )
                writer_values = {
                    "epoch": 1,
                    "project_id": project_id,
                    "owner": actor,
                    "lifecycle": "active",
                    "creation_basis": (
                        f"card13_nonsecret:{authorization.authorization_digest}"
                    ),
                    "predecessor_epoch": None,
                    "takeover_evidence_json": None,
                    "created_at": now,
                    "closed_at": None,
                }
                connection.execute(
                    "INSERT INTO writer_epoch("
                    "epoch, project_id, owner, lifecycle, creation_basis, "
                    "predecessor_epoch, takeover_evidence_json, created_at, "
                    "closed_at, row_digest) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        *(writer_values[column] for column in _WRITER_DIGEST_COLUMNS),
                        _writer_digest(writer_values),
                    ),
                )
                binding_values = {
                    "operation_id": scope.operation_id,
                    "authorization_digest": authorization.authorization_digest,
                    "authorization_json": canonical_payload(
                        authorization.body_mapping()
                    ).text,
                    "project_id": project_id,
                    "source_commit": scope.source_commit,
                    "source_tree_sha256": source_tree_sha256,
                    "configuration_digest": scope.configuration_digest,
                    "qualification_plan_digest": scope.qualification_plan_digest,
                    "provider_id": scope.provider_id,
                    "provider_profile": scope.provider_profile,
                    "budget_digest": scope.budget_digest,
                    "arm_keys_json": canonical_payload(list(scope.arm_keys)).text,
                    "campaign_epoch_json": canonical_payload(
                        authorization.campaign_epoch.to_mapping()
                    ).text,
                    "campaign_observation_sha256": campaign_observation_sha256,
                    "canonical_authority_digest": authority.sha256,
                    "root_identity": paths.root_identity,
                    "writer_epoch": 1,
                    "writer_owner": actor,
                    "provisioning_capability_digest": provisioning.digest_sha256,
                    "qualification_scope": "nonsecret",
                    "provider_execution": "fake_inert",
                    "stage_ceiling": "C13-F",
                    "mission_effect": "none",
                    "strategy_effect": "none",
                    "canonical_effect": "none",
                    "mathematical_effect": "none",
                    "live_effects_permitted": 0,
                    "created_at": now,
                }
                binding_row_digest = _row_digest(
                    "card13_shadow_qualification_binding", binding_values
                )
                connection.execute(
                    "INSERT INTO card13_shadow_qualification_binding("
                    + ", ".join((*binding_values.keys(), "row_digest"))
                    + ") VALUES ("
                    + ", ".join("?" for _ in range(len(binding_values) + 1))
                    + ")",
                    (*binding_values.values(), binding_row_digest),
                )
                root_digest = store._head_root_digest(
                    connection,
                    canonical_authority_digest=authority.sha256,
                    root_digest_version=3,
                    operating_mode="card13_nonsecret_qualification",
                )
                connection.execute(
                    "UPDATE workspace_metadata SET current_root_digest = ? "
                    "WHERE singleton = 1",
                    (root_digest,),
                )
                connection.execute(
                    "INSERT INTO project_commit("
                    "commit_no, project_id, root_digest, canonical_authority_digest, "
                    "transition_head_digest, command_id, created_by, created_at"
                    ") VALUES (0, ?, ?, ?, NULL, NULL, ?, ?)",
                    (project_id, root_digest, authority.sha256, actor, now),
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
        return store, WriterLease(project_id, 1, actor)

    @classmethod
    def initialize_card11(
        cls,
        paths: WorkspacePaths,
        *,
        project_id: str,
        canonical_authority: Mapping[str, Any],
        actor: str,
        activation_plan: object,
        provisioning_capability: object,
        held_lease: HeldKernelLease,
        clock: Callable[[], str] = _utc_now,
        observer: WorkspaceObserver = NOOP_WORKSPACE_OBSERVER,
        observation_environment: ObservationEnvironment = ObservationEnvironment.LOCAL,
    ) -> "WorkspaceStore":
        """Initialize one Card-11 observer root through its exact one-use grant."""

        from .card11_activation import (
            Card11ActivationPlan,
            ProvisioningCapability,
        )

        if type(activation_plan) is not Card11ActivationPlan:
            raise TypeError("Card11 initialization requires an exact activation plan")
        if type(provisioning_capability) is not ProvisioningCapability:
            raise TypeError("Card11 initialization requires its provisioning capability")
        provisioning_capability.verify_issued()
        if type(held_lease) is not HeldKernelLease:
            raise TypeError("Card11 initialization requires a held kernel lease")
        held_lease.assert_held()
        actor = _require_text(actor, "actor")
        authority = canonical_payload(canonical_authority)
        plan = activation_plan.document
        if (
            provisioning_capability.operation_id != plan["operation_id"]
            or provisioning_capability.project_id != project_id
            or provisioning_capability.plan_digest != activation_plan.digest_sha256
            or provisioning_capability.lease_digest != held_lease.scope_sha256
            or provisioning_capability.lease_id != held_lease.lease_id
            or provisioning_capability.trusted_base_identity
            != plan["trusted_base_identity"]
            or provisioning_capability.relative_root_suffix
            != plan["relative_root_suffix"]
            or authority.sha256 != plan["canonical_authority_digest"]
            or actor != plan["actor"]
            or plan["root_expected_absent"] is not True
        ):
            raise WorkspaceIntegrityError(
                "Card11 provisioning capability, plan, lease, actor, or authority is misbound"
            )
        paths.revalidate_physical()
        if paths.root.exists() or paths.root.is_symlink() or paths.database.exists():
            raise WorkspaceAlreadyInitializedError(
                "Card11 initialization requires its exact absent root"
            )
        if not paths.root.parent.is_dir():
            raise WorkspaceIntegrityError(
                "Card11 direct parent must exist before root provisioning"
            )
        parent_identity = WorkspacePaths.from_root(paths.root.parent).root_identity
        if (
            parent_identity != provisioning_capability.parent_identity
            or (
                plan["direct_parent_identity"] is not None
                and plan["direct_parent_identity"] != parent_identity
            )
            or paths.root.name
            != Path(str(plan["relative_root_suffix"])).name
        ):
            raise WorkspaceIntegrityError(
                "Card11 provisioning root or direct-parent physical identity changed"
            )

        paths.root.mkdir(parents=False, exist_ok=False)
        for directory in (paths.cas_sha256, paths.staging, paths.backups, paths.recovery):
            directory.mkdir(parents=True, exist_ok=False)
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
        connection = _connect_workspace(paths.database)
        try:
            _apply_migrations(connection, applied_at=now, capability=capability)
            connection.execute("BEGIN IMMEDIATE")
            try:
                genesis = {
                    "schema_version": "mathematical_research.card11_genesis.v1",
                    "operation_id": provisioning_capability.operation_id,
                    "project_id": project_id,
                    "activation_plan_digest": activation_plan.digest_sha256,
                    "permit_digest": provisioning_capability.permit_digest,
                    "grant_digest": provisioning_capability.grant_digest,
                    "provisioning_capability_digest": (
                        provisioning_capability.digest_sha256
                    ),
                    "lease_scope_digest": held_lease.scope_sha256,
                    "lease_id": held_lease.lease_id,
                    "trusted_base_identity": plan["trusted_base_identity"],
                    "direct_parent_identity": parent_identity,
                    "root_identity": paths.root_identity,
                    "source_commit": plan["source_commit"],
                    "campaign_sha256": plan["campaign_sha256"],
                    "protocol_sha256": plan["protocol_sha256"],
                    "canonical_authority_digest": authority.sha256,
                    "import_manifest_digest": plan["import_manifest_digest"],
                    "activation_expires_at": plan["expires_at"],
                    "operating_mode": "pre_cutover_observer",
                    "created_at": now,
                    "canonical_effect": "none",
                    "coordination_effect": "none",
                    "mathematical_effect": "none",
                }
                genesis_payload = canonical_payload(genesis)
                genesis_values = {
                    "operation_id": provisioning_capability.operation_id,
                    "record_kind": "genesis",
                    "payload_json": genesis_payload.text,
                    "payload_digest": genesis_payload.sha256,
                    "created_at": now,
                }
                connection.execute(
                    "INSERT INTO card11_activation_record("
                    "operation_id, record_kind, payload_json, payload_digest, "
                    "created_at, row_digest) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        *genesis_values.values(),
                        _row_digest("card11_activation_record", genesis_values),
                    ),
                )
                consumption_values = {
                    "nonce": provisioning_capability.nonce,
                    "operation_id": provisioning_capability.operation_id,
                    "capability_kind": "provisioning",
                    "capability_digest": provisioning_capability.digest_sha256,
                    "command_id": None,
                    "writer_epoch": None,
                    "consumed_at": now,
                }
                connection.execute(
                    "INSERT INTO card11_capability_consumption("
                    "nonce, operation_id, capability_kind, capability_digest, "
                    "command_id, writer_epoch, consumed_at, row_digest) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        *consumption_values.values(),
                        _row_digest("card11_capability_consumption", consumption_values),
                    ),
                )
                root_digest = store._head_root_digest(
                    connection,
                    canonical_authority_digest=authority.sha256,
                    root_digest_version=2,
                    operating_mode="pre_cutover_observer",
                )
                connection.execute(
                    "INSERT INTO workspace_metadata("
                    "singleton, project_id, application_version, schema_version, "
                    "root_identity, lifecycle, canonical_authority_json, "
                    "canonical_authority_digest, current_writer_epoch, "
                    "current_project_commit, current_root_digest, "
                    "transition_head_digest, created_at, updated_at, operating_mode, "
                    "root_digest_version) VALUES "
                    "(1, ?, ?, ?, ?, 'offline', ?, ?, NULL, 0, ?, NULL, ?, ?, "
                    "'pre_cutover_observer', 2)",
                    (
                        project_id,
                        APPLICATION_VERSION,
                        SCHEMA_VERSION,
                        paths.root_identity,
                        authority.text,
                        authority.sha256,
                        root_digest,
                        now,
                        now,
                    ),
                )
                connection.execute(
                    "INSERT INTO project_commit("
                    "commit_no, project_id, root_digest, canonical_authority_digest, "
                    "transition_head_digest, command_id, created_by, created_at"
                    ") VALUES (0, ?, ?, ?, NULL, NULL, ?, ?)",
                    (project_id, root_digest, authority.sha256, actor, now),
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
        return store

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
            try:
                verify_schema(connection)
            except WorkspaceSchemaError as exc:
                raise WorkspaceIntegrityError(str(exc)) from exc
            row = connection.execute(
                "SELECT project_id, root_identity, canonical_authority_digest "
                "FROM workspace_metadata WHERE singleton = 1"
            ).fetchone()
            if row is None:
                raise WorkspaceIntegrityError("workspace metadata is missing")
            project_id = str(row["project_id"])
            if str(row["root_identity"]) != paths.root_identity:
                raise WorkspaceIntegrityError("workspace root identity does not match its database")
            if expected_project_id is not None and project_id != expected_project_id:
                raise WorkspaceIntegrityError("workspace project identity mismatch")
            if expected_canonical_authority is not None:
                expected = canonical_payload(expected_canonical_authority).sha256
                if str(row["canonical_authority_digest"]) != expected:
                    raise WorkspaceIntegrityError("workspace canonical authority binding mismatch")
        finally:
            connection.close()
        store = cls(
            paths,
            project_id,
            clock=clock,
            observer=observer,
            observation_environment=observation_environment,
        )
        store.verify_integrity()
        return store

    @classmethod
    def open_card13_nonsecret_qualification(
        cls,
        paths: WorkspacePaths,
        *,
        project_id: str,
        canonical_authority: Mapping[str, Any],
        actor: str,
        authorization: object,
        configuration: object,
        clock: Callable[[], str] = _utc_now,
        observer: WorkspaceObserver = NOOP_WORKSPACE_OBSERVER,
        observation_environment: ObservationEnvironment = ObservationEnvironment.LOCAL,
    ) -> tuple["WorkspaceStore", WriterLease]:
        """Reopen the exact disposable Card13 root without claiming a writer.

        This is the restart half of the typed initializer/bootstrap seam.  It
        restores only the still-active genesis writer and rejects every foreign
        authorization, configuration, actor, root, or operating mode.
        """

        from .card13_contract import Card13ContractDocument
        from .card13_lifecycle import Card13Authorization

        if type(authorization) is not Card13Authorization:
            raise TypeError("Card13 reopen requires its exact authorization")
        if type(configuration) is not Card13ContractDocument:
            raise TypeError("Card13 reopen requires its frozen configuration")
        actor = _require_text(actor, "actor")
        store = cls.open(
            paths,
            expected_project_id=project_id,
            expected_canonical_authority=canonical_authority,
            clock=clock,
            observer=observer,
            observation_environment=observation_environment,
        )
        lease = store.restore_card13_nonsecret_writer_lease(
            authorization=authorization
        )
        document = deep_thaw(configuration.document)
        control = store.read_research_control_snapshot()
        binding = control.source_snapshot.document.get("qualification_binding")
        if not isinstance(binding, Mapping) or (
            actor != lease.owner
            or configuration.digest_sha256
            != _digest(canonical_json_bytes(configuration.document))
            or document.get("configuration_sha256")
            != binding.get("configuration_digest")
            or document.get("source_commit") != binding.get("source_commit")
            or document.get("source_tree_sha256")
            != binding.get("source_tree_sha256")
            or document.get("provider_id") != binding.get("provider_id")
            or document.get("provider_profile") != binding.get("provider_profile")
            or _digest(canonical_json_bytes(document.get("budget_profile")))
            != binding.get("budget_digest")
        ):
            raise WorkspaceIntegrityError(
                "Card13 reopen differs from its disposable qualification genesis"
            )
        return store, lease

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
            raise TypeError("open_takeover_target requires workspace_recovery.TakeoverPermit")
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
                raise WorkspaceIntegrityError("takeover target project identity mismatch")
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

    @staticmethod
    def _reject_card11_ordinary_access(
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
                f"pre_cutover_observer disables ordinary {operation}; use its "
                "store-issued Card11 snapshot or shared control projection"
            )

    @staticmethod
    def _card11_genesis(
        connection: sqlite3.Connection,
    ) -> tuple[sqlite3.Row, Mapping[str, Any]]:
        rows = tuple(
            connection.execute(
                "SELECT * FROM card11_activation_record "
                "WHERE record_kind = 'genesis' ORDER BY operation_id"
            )
        )
        if len(rows) != 1:
            raise WorkspaceIntegrityError(
                "pre_cutover_observer requires exactly one Card11 genesis record"
            )
        row = rows[0]
        payload = loads_strict_json_object(str(row["payload_json"]))
        if canonical_payload(payload).sha256 != str(row["payload_digest"]):
            raise WorkspaceIntegrityError("Card11 genesis payload digest mismatch")
        return row, payload

    @staticmethod
    def _consume_card11_capability(
        connection: sqlite3.Connection,
        *,
        capability: object,
        held_lease: HeldKernelLease,
        now: str,
    ) -> None:
        from .card11_activation import Card11StoreCapability

        if type(capability) is not Card11StoreCapability:
            raise TypeError("Card11 mutation requires its exact store capability")
        capability.verify_issued(
            allow_expired_failure=capability.capability_kind
            == "fail_card11_activation"
        )
        if type(held_lease) is not HeldKernelLease:
            raise TypeError("Card11 mutation requires its held kernel lease")
        held_lease.assert_held()
        if (
            capability.lease_digest != held_lease.scope_sha256
            or capability.lease_id != held_lease.lease_id
        ):
            raise WorkspaceIntegrityError("Card11 capability lease binding changed")
        existing = connection.execute(
            "SELECT capability_digest FROM card11_capability_consumption WHERE nonce = ?",
            (capability.nonce,),
        ).fetchone()
        if existing is not None:
            raise CommandConflictError("Card11 capability nonce was already consumed")
        values = {
            "nonce": capability.nonce,
            "operation_id": capability.operation_id,
            "capability_kind": capability.capability_kind,
            "capability_digest": capability.digest_sha256,
            "command_id": capability.command_id,
            "writer_epoch": capability.writer_epoch,
            "consumed_at": now,
        }
        connection.execute(
            "INSERT INTO card11_capability_consumption("
            "nonce, operation_id, capability_kind, capability_digest, command_id, "
            "writer_epoch, consumed_at, row_digest) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                *values.values(),
                _row_digest("card11_capability_consumption", values),
            ),
        )

    def issue_card11_store_capability(
        self,
        *,
        capability_kind: str,
        held_lease: HeldKernelLease,
        command_id: str | None = None,
    ) -> object:
        """Issue one deterministic, one-use capability from current store state."""

        from .card11_activation import _issue_card11_store_capability

        if type(held_lease) is not HeldKernelLease:
            raise TypeError("Card11 capability issuance requires a held kernel lease")
        held_lease.assert_held()
        with self._connection(read_only=True) as connection:
            metadata = self._metadata(connection)
            if str(metadata["operating_mode"]) != "pre_cutover_observer":
                raise WorkspaceIntegrityError("workspace is not a Card11 observer")
            genesis_row, genesis = self._card11_genesis(connection)
            if (
                genesis["project_id"] != self.project_id
                or genesis["root_identity"] != self.paths.root_identity
                or genesis["lease_scope_digest"] != held_lease.scope_sha256
                or genesis["lease_id"] != held_lease.lease_id
            ):
                raise WorkspaceIntegrityError("Card11 genesis is stale or cross-lease")
            current_epoch = (
                int(metadata["current_writer_epoch"])
                if metadata["current_writer_epoch"] is not None
                else None
            )
            lifecycle = str(metadata["lifecycle"])
            if capability_kind == "claim_writer":
                if current_epoch is not None or lifecycle != "offline":
                    raise StaleWriterError("Card11 writer can be claimed only once from offline")
                bound_epoch = None
                if command_id is not None:
                    raise ValueError("Card11 claim capability has no command ID")
            elif capability_kind in {
                "activate_campaign_observer",
                "release_writer",
                "fail_card11_activation",
            }:
                if current_epoch != 1 or lifecycle != "active":
                    raise StaleWriterError("Card11 post-claim capability requires active epoch 1")
                bound_epoch = current_epoch
                if capability_kind == "activate_campaign_observer":
                    command_id = _require_text(command_id, "Card11 command_id")
                elif command_id is not None:
                    raise ValueError("Card11 lifecycle capability has no command ID")
            else:
                raise ValueError("unsupported Card11 store capability kind")
            nonce = _digest(
                canonical_json_bytes(
                    {
                        "schema_version": "mathematical_research.card11_store_nonce.v1",
                        "operation_id": genesis["operation_id"],
                        "capability_kind": capability_kind,
                        "command_id": command_id,
                        "writer_epoch": bound_epoch,
                        "project_commit": int(metadata["current_project_commit"]),
                        "root_digest": str(metadata["current_root_digest"]),
                        "lease_scope_digest": held_lease.scope_sha256,
                        "lease_id": held_lease.lease_id,
                    }
                )
            )
            if connection.execute(
                "SELECT 1 FROM card11_capability_consumption WHERE nonce = ?",
                (nonce,),
            ).fetchone() is not None:
                raise CommandConflictError(
                    "the exact Card11 capability was already consumed"
                )
            capability = _issue_card11_store_capability(
                capability_kind=capability_kind,
                operation_id=str(genesis["operation_id"]),
                project_id=self.project_id,
                root_identity=self.paths.root_identity,
                operating_mode="pre_cutover_observer",
                writer_epoch=bound_epoch,
                command_id=command_id,
                expected_project_commit=int(metadata["current_project_commit"]),
                expected_root_digest=str(metadata["current_root_digest"]),
                canonical_authority_digest=str(
                    metadata["canonical_authority_digest"]
                ),
                genesis_digest=str(genesis_row["payload_digest"]),
                lease_digest=held_lease.scope_sha256,
                lease_id=held_lease.lease_id,
                nonce=nonce,
                expires_at=str(genesis["activation_expires_at"]),
            )
        return capability

    def claim_card11_writer(
        self,
        *,
        owner: str,
        capability: object,
        held_lease: HeldKernelLease,
    ) -> WriterLease:
        """Consume the one Card11 claim capability and create epoch one."""

        from .card11_activation import Card11StoreCapability

        if type(capability) is not Card11StoreCapability or (
            capability.capability_kind != "claim_writer"
        ):
            raise TypeError("claim_card11_writer requires a claim-writer capability")
        owner = _require_text(owner, "owner")
        now = self._clock()
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                metadata = self._metadata(connection)
                genesis_row, genesis = self._card11_genesis(connection)
                if (
                    str(metadata["operating_mode"]) != "pre_cutover_observer"
                    or str(metadata["lifecycle"]) != "offline"
                    or metadata["current_writer_epoch"] is not None
                    or capability.project_id != self.project_id
                    or capability.root_identity != self.paths.root_identity
                    or capability.operation_id != genesis["operation_id"]
                    or capability.genesis_digest != genesis_row["payload_digest"]
                ):
                    raise StaleWriterError("Card11 claim capability is stale or misbound")
                _expected_state(
                    metadata,
                    expected_project_commit=capability.expected_project_commit,
                    expected_root_digest=capability.expected_root_digest,
                    expected_canonical_authority_digest=(
                        capability.canonical_authority_digest
                    ),
                )
                if connection.execute(
                    "SELECT 1 FROM writer_epoch LIMIT 1"
                ).fetchone() is not None:
                    raise StaleWriterError("Card11 permits only writer epoch 1")
                self._consume_card11_capability(
                    connection,
                    capability=capability,
                    held_lease=held_lease,
                    now=now,
                )
                values = {
                    "epoch": 1,
                    "project_id": self.project_id,
                    "owner": owner,
                    "lifecycle": "active",
                    "creation_basis": "card11_activation_permit",
                    "predecessor_epoch": None,
                    "takeover_evidence_json": None,
                    "created_at": now,
                    "closed_at": None,
                }
                connection.execute(
                    "INSERT INTO writer_epoch("
                    "epoch, project_id, owner, lifecycle, creation_basis, "
                    "predecessor_epoch, takeover_evidence_json, created_at, "
                    "closed_at, row_digest) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        *(values[column] for column in _WRITER_DIGEST_COLUMNS),
                        _writer_digest(values),
                    ),
                )
                connection.execute(
                    "UPDATE workspace_metadata SET current_writer_epoch = 1, "
                    "lifecycle = 'active', updated_at = ? WHERE singleton = 1",
                    (now,),
                )
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        return WriterLease(self.project_id, 1, owner)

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
                if str(metadata["operating_mode"]) == "pre_cutover_observer":
                    raise WorkspaceIntegrityError(
                        "pre_cutover_observer writer claims require a Card11 store capability"
                    )
                if str(metadata["operating_mode"]) == (
                    "card13_nonsecret_qualification"
                ):
                    raise WorkspaceIntegrityError(
                        "Card13 nonsecret writer epochs are fixed by typed provisioning"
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
                last_epoch = int(
                    connection.execute(
                        "SELECT COALESCE(MAX(epoch), 0) FROM writer_epoch"
                    ).fetchone()[0]
                )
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
        return WriterLease(self.project_id, next_epoch, owner)

    def verify_writer_lease(self, lease: WriterLease) -> None:
        """Fail closed unless ``lease`` is the exact active canonical writer."""

        if type(lease) is not WriterLease:
            raise TypeError("writer lease must be exact")
        with self._connection() as connection:
            self.paths.revalidate_physical(require_root=True, require_database=True)
            connection.execute("BEGIN")
            try:
                self._assert_writer(connection, lease)
            finally:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")

    def restore_card13_nonsecret_writer_lease(
        self,
        *,
        authorization: object,
    ) -> WriterLease:
        """Restore only the exact still-active disposable Card13 writer.

        This read never claims, replaces, or advances a writer epoch.  A crash
        that left no exact active genesis-bound writer therefore fails closed.
        """

        from .card13_lifecycle import Card13Authorization

        if type(authorization) is not Card13Authorization:
            raise TypeError("Card13 writer restore requires its exact authorization")
        with self._connection(read_only=True) as connection:
            connection.execute("BEGIN")
            try:
                metadata = self._metadata(connection)
                binding = _card13_nonsecret_qualification_binding(
                    connection,
                    metadata=metadata,
                )
                scope = authorization.scope
                if (
                    authorization.authorization_digest
                    != binding["authorization_digest"]
                    or scope.operation_id != binding["operation_id"]
                    or scope.project_id != binding["project_id"]
                    or scope.source_commit != binding["source_commit"]
                    or scope.configuration_digest != binding["configuration_digest"]
                    or scope.qualification_plan_digest
                    != binding["qualification_plan_digest"]
                    or scope.provider_id != binding["provider_id"]
                    or scope.provider_profile != binding["provider_profile"]
                    or scope.budget_digest != binding["budget_digest"]
                    or tuple(scope.arm_keys) != tuple(binding["arm_keys"])
                    or deep_thaw(authorization.campaign_epoch.to_mapping())
                    != deep_thaw(binding["campaign_epoch"])
                ):
                    raise WorkspaceIntegrityError(
                        "Card13 authorization does not match the disposable writer binding"
                    )
                lease = WriterLease(
                    self.project_id,
                    int(binding["writer_epoch"]),
                    str(binding["writer_owner"]),
                )
                self._assert_writer(connection, lease)
                return lease
            finally:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")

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
            raise TypeError("activate_takeover requires workspace_recovery.TakeoverPermit")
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
            raise ValueError("writer release lifecycle must be draining, quiesced, or revoked")
        workspace_lifecycle = "blocked_read_only" if lifecycle == "revoked" else lifecycle
        now = self._clock()
        with self._connection() as connection:
            self.paths.revalidate_physical(require_root=True, require_database=True)
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._assert_writer(connection, lease)
                metadata = self._metadata(connection)
                if str(metadata["operating_mode"]) == "pre_cutover_observer":
                    raise WorkspaceIntegrityError(
                        "pre_cutover_observer writer release requires a Card11 store capability"
                    )
                if str(metadata["operating_mode"]) == (
                    "card13_nonsecret_qualification"
                ):
                    raise WorkspaceIntegrityError(
                        "Card13 nonsecret writer release requires its typed lifecycle closeout"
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

    @staticmethod
    def _card11_launch_capable_counts(
        connection: sqlite3.Connection,
    ) -> dict[str, int]:
        tables = (
            "mission_head",
            "branch_head",
            "strategy_head",
            "context_head",
            "session_head",
            "candidate_head",
            "reservation",
            "session_settlement",
            "attempt_reference",
            "outbox_intent",
            "inbox_receipt",
        )
        return {
            table: int(
                connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            )
            for table in tables
        }

    def release_card11_writer(
        self,
        lease: WriterLease,
        *,
        capability: object,
        held_lease: HeldKernelLease,
    ) -> None:
        """Atomically append source-quiesced and close the sole Card11 epoch."""

        from .card11_activation import Card11StoreCapability

        if type(capability) is not Card11StoreCapability or (
            capability.capability_kind != "release_writer"
        ):
            raise TypeError("Card11 release requires a release-writer capability")
        now = self._clock()
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._assert_writer(connection, lease)
                metadata = self._metadata(connection)
                genesis_row, genesis = self._card11_genesis(connection)
                _expected_state(
                    metadata,
                    expected_project_commit=capability.expected_project_commit,
                    expected_root_digest=capability.expected_root_digest,
                    expected_canonical_authority_digest=(
                        capability.canonical_authority_digest
                    ),
                )
                if (
                    str(metadata["operating_mode"]) != "pre_cutover_observer"
                    or lease.epoch != 1
                    or capability.writer_epoch != 1
                    or capability.operation_id != genesis["operation_id"]
                    or capability.genesis_digest != genesis_row["payload_digest"]
                ):
                    raise StaleWriterError("Card11 release is stale or cross-operation")
                binding = connection.execute(
                    "SELECT * FROM card11_activation_binding WHERE operation_id = ?",
                    (capability.operation_id,),
                ).fetchone()
                observation = connection.execute(
                    "SELECT observation_digest FROM card11_campaign_observation "
                    "WHERE operation_id = ?",
                    (capability.operation_id,),
                ).fetchone()
                if binding is None or observation is None:
                    raise WorkspaceIntegrityError(
                        "Card11 activation cannot quiesce before its exact observation"
                    )
                counts = self._card11_launch_capable_counts(connection)
                if any(counts.values()):
                    raise WorkspaceIntegrityError(
                        "Card11 activation cannot quiesce with launch-capable records"
                    )
                if connection.execute(
                    "SELECT 1 FROM card11_activation_record "
                    "WHERE operation_id = ? AND record_kind = 'source_quiesced'",
                    (capability.operation_id,),
                ).fetchone() is not None:
                    raise CommandConflictError("Card11 source is already quiesced")
                self._consume_card11_capability(
                    connection,
                    capability=capability,
                    held_lease=held_lease,
                    now=now,
                )
                payload = canonical_payload(
                    {
                        "schema_version": (
                            "mathematical_research.card11_source_quiesced.v1"
                        ),
                        "operation_id": capability.operation_id,
                        "project_id": self.project_id,
                        "root_identity": self.paths.root_identity,
                        "writer_epoch": 1,
                        "project_commit": int(metadata["current_project_commit"]),
                        "root_digest": str(metadata["current_root_digest"]),
                        "activation_plan_digest": str(
                            binding["activation_plan_digest"]
                        ),
                        "observation_digest": str(observation["observation_digest"]),
                        "closure_digest": str(binding["closure_digest"]),
                        "launch_capable_record_counts": counts,
                        "created_at": now,
                        "canonical_effect": "none",
                        "coordination_effect": "none",
                        "mathematical_effect": "none",
                    }
                )
                record_values = {
                    "operation_id": capability.operation_id,
                    "record_kind": "source_quiesced",
                    "payload_json": payload.text,
                    "payload_digest": payload.sha256,
                    "created_at": now,
                }
                connection.execute(
                    "INSERT INTO card11_activation_record("
                    "operation_id, record_kind, payload_json, payload_digest, "
                    "created_at, row_digest) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        *record_values.values(),
                        _row_digest("card11_activation_record", record_values),
                    ),
                )
                writer = connection.execute(
                    "SELECT * FROM writer_epoch WHERE epoch = 1"
                ).fetchone()
                writer_values = {
                    column: writer[column] for column in _WRITER_DIGEST_COLUMNS
                }
                writer_values.update({"lifecycle": "quiesced", "closed_at": now})
                connection.execute(
                    "UPDATE writer_epoch SET lifecycle = 'quiesced', closed_at = ?, "
                    "row_digest = ? WHERE epoch = 1",
                    (now, _writer_digest(writer_values)),
                )
                connection.execute(
                    "UPDATE workspace_metadata SET current_writer_epoch = NULL, "
                    "lifecycle = 'quiesced', updated_at = ? WHERE singleton = 1",
                    (now,),
                )
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

    def fail_card11_activation(
        self,
        lease: WriterLease,
        *,
        capability: object,
        held_lease: HeldKernelLease,
        reason_code: str,
    ) -> None:
        """Revoke the active epoch and record one immutable failed operation."""

        from .card11_activation import Card11StoreCapability

        if type(capability) is not Card11StoreCapability or (
            capability.capability_kind != "fail_card11_activation"
        ):
            raise TypeError("Card11 failure requires its failure capability")
        reason_code = _require_text(reason_code, "reason_code")
        now = self._clock()
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._assert_writer(connection, lease)
                metadata = self._metadata(connection)
                genesis_row, genesis = self._card11_genesis(connection)
                if (
                    str(metadata["operating_mode"]) != "pre_cutover_observer"
                    or capability.operation_id != genesis["operation_id"]
                    or capability.genesis_digest != genesis_row["payload_digest"]
                    or capability.writer_epoch != lease.epoch
                ):
                    raise StaleWriterError("Card11 failure capability is misbound")
                self._consume_card11_capability(
                    connection,
                    capability=capability,
                    held_lease=held_lease,
                    now=now,
                )
                payload = canonical_payload(
                    {
                        "schema_version": "mathematical_research.card11_failed.v1",
                        "operation_id": capability.operation_id,
                        "project_id": self.project_id,
                        "root_identity": self.paths.root_identity,
                        "writer_epoch": lease.epoch,
                        "project_commit": int(metadata["current_project_commit"]),
                        "root_digest": str(metadata["current_root_digest"]),
                        "reason_code": reason_code,
                        "created_at": now,
                        "canonical_effect": "none",
                        "coordination_effect": "none",
                        "mathematical_effect": "none",
                    }
                )
                record_values = {
                    "operation_id": capability.operation_id,
                    "record_kind": "failed",
                    "payload_json": payload.text,
                    "payload_digest": payload.sha256,
                    "created_at": now,
                }
                connection.execute(
                    "INSERT INTO card11_activation_record("
                    "operation_id, record_kind, payload_json, payload_digest, "
                    "created_at, row_digest) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        *record_values.values(),
                        _row_digest("card11_activation_record", record_values),
                    ),
                )
                writer = connection.execute(
                    "SELECT * FROM writer_epoch WHERE epoch = ?", (lease.epoch,)
                ).fetchone()
                writer_values = {
                    column: writer[column] for column in _WRITER_DIGEST_COLUMNS
                }
                writer_values.update({"lifecycle": "revoked", "closed_at": now})
                connection.execute(
                    "UPDATE writer_epoch SET lifecycle = 'revoked', closed_at = ?, "
                    "row_digest = ? WHERE epoch = ?",
                    (now, _writer_digest(writer_values), lease.epoch),
                )
                connection.execute(
                    "UPDATE workspace_metadata SET current_writer_epoch = NULL, "
                    "lifecycle = 'blocked_read_only', updated_at = ? WHERE singleton = 1",
                    (now,),
                )
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

    def apply_revision_command(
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
        authorization: Mapping[str, Any] | None = None,
        expected_project_commit: int,
        expected_root_digest: str,
        expected_canonical_authority_digest: str,
    ) -> CommandOutcome:
        """Apply one command while keeping observation downstream of authority."""

        try:
            if command_authority.family is RevisionCommandFamily.CARD11:
                raise WorkspaceIntegrityError(
                    "Card11 commands require apply_card11_activation_command"
                )
            return self._apply_revision_command_authoritative(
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
                authorization=authorization,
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

    def adopt_card13_qualification_evidence_replay(
        self,
        *,
        lease: WriterLease,
        source: Card13QualificationEvidenceSource,
        command_id: str,
        actor: str,
        command_kind: str,
        request: Mapping[str, Any],
        result: Mapping[str, Any],
        auxiliary_writes: Sequence[AuxiliaryWrite],
        evidence_head_advances: Sequence[EvidenceHeadAdvance],
        authorization: Mapping[str, Any],
    ) -> CommandOutcome | None:
        """Adopt one exact durable Card13 Evidence command after a lost reply.

        This is a read-only replay owner, not a relaxed command path.  It
        reconstructs the original authority from the commit immediately before
        the durable command and accepts only the identical complete envelope.
        ``None`` means both the command and its requested immutable revision are
        absent, so the caller may issue a new command against current state.
        """

        if type(source) is not Card13QualificationEvidenceSource:
            raise TypeError(
                "Card13 Evidence replay requires its exact qualification source"
            )
        source.verify_issued()
        command_id = _require_text(command_id, "command_id")
        actor = _require_text(actor, "actor")
        command_kind = _require_text(command_kind, "command_kind")
        if command_kind != "evidence_revision":
            raise WorkspaceIntegrityError(
                "Card13 Evidence replay accepts only its qualification revision"
            )
        frozen_auxiliary = tuple(
            AuxiliaryWrite(
                write.table,
                _object_from_json(canonical_payload(write.values).text),
            )
            for write in auxiliary_writes
        )
        frozen_result = _object_from_json(canonical_payload(result).text)

        replay: CommandOutcome | None
        with self._connection(read_only=True) as connection:
            self.paths.revalidate_physical(require_root=True, require_database=True)
            self._assert_writer(connection, lease)
            metadata = self._metadata(connection)
            if str(metadata["operating_mode"]) != "card13_nonsecret_qualification":
                raise WorkspaceIntegrityError(
                    "Card13 Evidence replay belongs only to its disposable qualification root"
                )
            binding = _card13_nonsecret_qualification_binding(
                connection,
                metadata=metadata,
            )
            if (
                source.operation_id != binding["operation_id"]
                or source.authorization_digest != binding["authorization_digest"]
                or source.writer_epoch != int(binding["writer_epoch"])
                or lease.epoch != int(binding["writer_epoch"])
                or actor != binding["writer_owner"]
            ):
                raise WorkspaceIntegrityError(
                    "Card13 Evidence replay differs from its qualification genesis binding"
                )

            result_row = connection.execute(
                "SELECT * FROM command_result WHERE command_id = ?",
                (command_id,),
            ).fetchone()
            evidence_row = connection.execute(
                "SELECT payload_digest FROM evidence_item_revision "
                "WHERE evidence_id = ? AND revision = ?",
                (source.evidence.evidence_id, source.evidence.revision),
            ).fetchone()
            if result_row is None:
                partial = connection.execute(
                    "SELECT 1 FROM transition_journal WHERE command_id = ? "
                    "UNION ALL SELECT 1 FROM project_commit WHERE command_id = ? LIMIT 1",
                    (command_id, command_id),
                ).fetchone()
                if evidence_row is not None or partial is not None:
                    raise WorkspaceIntegrityError(
                        "Card13 Evidence revision or journal exists without its replay result"
                    )
                return None

            commit_no = int(result_row["project_commit_no"])
            commit = connection.execute(
                "SELECT * FROM project_commit WHERE commit_no = ?",
                (commit_no,),
            ).fetchone()
            predecessor = connection.execute(
                "SELECT * FROM project_commit WHERE commit_no = ?",
                (commit_no - 1,),
            ).fetchone()
            if (
                commit_no < 1
                or commit is None
                or predecessor is None
                or commit["command_id"] != command_id
                or commit["created_by"] != actor
            ):
                raise WorkspaceIntegrityError(
                    "Card13 Evidence replay lacks its exact historical commit boundary"
                )

            historical_envelope = {
                "command_id": command_id,
                "actor": actor,
                "command_kind": command_kind,
                "request": request,
                "writes": (),
                "result": frozen_result,
                "auxiliary_writes": frozen_auxiliary,
                "evidence_head_advances": evidence_head_advances,
                "authorization": authorization,
                "expected_project_commit": commit_no - 1,
                "expected_root_digest": str(predecessor["root_digest"]),
                "expected_canonical_authority_digest": str(
                    predecessor["canonical_authority_digest"]
                ),
            }
            authority = _issue_revision_command_authority(
                family=RevisionCommandFamily.EVIDENCE,
                source=source,
                project_id=self.project_id,
                root_identity=self.paths.root_identity,
                **historical_envelope,
            )
            bound_request = _bound_revision_command_request(
                project_id=self.project_id,
                root_identity=self.paths.root_identity,
                command_id=command_id,
                command_kind=command_kind,
                actor=actor,
                request=request,
                prepared=(),
                frozen_auxiliary=frozen_auxiliary,
                evidence_head_advances=evidence_head_advances,
                frozen_result=frozen_result,
                authorization=authorization,
                command_authority=authority,
                expected_project_commit=commit_no - 1,
                expected_root_digest=str(predecessor["root_digest"]),
                expected_canonical_authority_digest=str(
                    predecessor["canonical_authority_digest"]
                ),
            )
            replay = self._replay_if_present(
                connection,
                command_id=command_id,
                actor=actor,
                request_digest=bound_request.sha256,
            )
            if replay is None or evidence_row is None:
                raise WorkspaceIntegrityError(
                    "Card13 Evidence replay is missing its immutable revision"
                )
            expected_evidence_digest = _digest(
                canonical_json_bytes(source.evidence.to_payload())
            )
            if str(evidence_row["payload_digest"]) != expected_evidence_digest:
                raise CommandConflictError(
                    "Card13 Evidence replay revision differs from its exact source"
                )

        # Full history, row digests, heads, journal, command result, and project
        # root are independently revalidated before the old result is exposed.
        self.verify_integrity()
        self._observe_event(
            EventKind.COMMAND_REPLAYED,
            {
                "project_id": self.project_id,
                "command_id": command_id,
                "writer_epoch": replay.writer_epoch,
                "project_commit": replay.project_commit,
                "status": "adopted_after_lost_reply",
            },
        )
        return replay

    def _adopt_card13_operator_control_replay(
        self,
        *,
        lease: WriterLease,
        source: object,
        actor: str,
    ) -> CommandOutcome | None:
        """Adopt one exact durable Card13 alert/hold command after a lost reply."""

        (
            command_id,
            command_kind,
            request,
            result,
            auxiliary_writes,
            target,
        ) = _card13_operator_control_projection(source)
        authorization = {"authorization_digest": source.authorization_digest}
        actor = _require_text(actor, "actor")
        frozen_result = _object_from_json(canonical_payload(result).text)
        frozen_auxiliary = tuple(
            AuxiliaryWrite(
                write.table,
                _object_from_json(canonical_payload(write.values).text),
            )
            for write in auxiliary_writes
        )
        replay: CommandOutcome | None
        with self._connection(read_only=True) as connection:
            self.paths.revalidate_physical(require_root=True, require_database=True)
            self._assert_writer(connection, lease)
            metadata = self._metadata(connection)
            if str(metadata["operating_mode"]) != "card13_nonsecret_qualification":
                raise WorkspaceIntegrityError(
                    "Card13 operator replay belongs only to its qualification root"
                )
            binding = _card13_nonsecret_qualification_binding(
                connection,
                metadata=metadata,
            )
            source.verify_issued()
            if (
                source.operation_id != binding["operation_id"]
                or source.authorization_digest != binding["authorization_digest"]
                or source.writer_epoch != int(binding["writer_epoch"])
                or lease.epoch != int(binding["writer_epoch"])
                or actor != binding["writer_owner"]
            ):
                raise WorkspaceIntegrityError(
                    "Card13 operator replay differs from its qualification binding"
                )
            result_row = connection.execute(
                "SELECT * FROM command_result WHERE command_id = ?",
                (command_id,),
            ).fetchone()
            if target["table"] == "alert_event":
                target_row = connection.execute(
                    "SELECT 1 FROM alert_event WHERE alert_id = ?",
                    (target["id"],),
                ).fetchone()
            else:
                target_row = connection.execute(
                    "SELECT 1 FROM hold_resolution WHERE resolution_id = ?",
                    (target["id"],),
                ).fetchone()
            if result_row is None:
                partial = connection.execute(
                    "SELECT 1 FROM transition_journal WHERE command_id = ? "
                    "UNION ALL SELECT 1 FROM project_commit WHERE command_id = ? LIMIT 1",
                    (command_id, command_id),
                ).fetchone()
                if target_row is not None or partial is not None:
                    raise WorkspaceIntegrityError(
                        "Card13 operator row or journal exists without its replay result"
                    )
                return None
            commit_no = int(result_row["project_commit_no"])
            commit = connection.execute(
                "SELECT * FROM project_commit WHERE commit_no = ?", (commit_no,)
            ).fetchone()
            predecessor = connection.execute(
                "SELECT * FROM project_commit WHERE commit_no = ?", (commit_no - 1,)
            ).fetchone()
            if (
                commit_no < 1
                or commit is None
                or predecessor is None
                or commit["command_id"] != command_id
                or commit["created_by"] != actor
                or target_row is None
            ):
                raise WorkspaceIntegrityError(
                    "Card13 operator replay lacks its exact historical boundary"
                )
            authority = _issue_revision_command_authority(
                family=RevisionCommandFamily.OPERATOR,
                source=source,
                project_id=self.project_id,
                root_identity=self.paths.root_identity,
                command_id=command_id,
                actor=actor,
                command_kind=command_kind,
                request=request,
                writes=(),
                result=frozen_result,
                auxiliary_writes=frozen_auxiliary,
                evidence_head_advances=(),
                authorization=authorization,
                expected_project_commit=commit_no - 1,
                expected_root_digest=str(predecessor["root_digest"]),
                expected_canonical_authority_digest=str(
                    predecessor["canonical_authority_digest"]
                ),
            )
            bound_request = _bound_revision_command_request(
                project_id=self.project_id,
                root_identity=self.paths.root_identity,
                command_id=command_id,
                command_kind=command_kind,
                actor=actor,
                request=request,
                prepared=(),
                frozen_auxiliary=frozen_auxiliary,
                evidence_head_advances=(),
                frozen_result=frozen_result,
                authorization=authorization,
                command_authority=authority,
                expected_project_commit=commit_no - 1,
                expected_root_digest=str(predecessor["root_digest"]),
                expected_canonical_authority_digest=str(
                    predecessor["canonical_authority_digest"]
                ),
            )
            replay = self._replay_if_present(
                connection,
                command_id=command_id,
                actor=actor,
                request_digest=bound_request.sha256,
            )
            if replay is None:
                raise WorkspaceIntegrityError(
                    "Card13 operator replay lacks its exact command result"
                )
        self.verify_integrity()
        self._observe_event(
            EventKind.COMMAND_REPLAYED,
            {
                "project_id": self.project_id,
                "command_id": command_id,
                "writer_epoch": replay.writer_epoch,
                "project_commit": replay.project_commit,
                "status": "adopted_after_lost_reply",
            },
        )
        return replay

    def _persist_card13_operator_control(
        self,
        *,
        lease: WriterLease,
        source: object,
        actor: str,
    ) -> CommandOutcome:
        adopted = self._adopt_card13_operator_control_replay(
            lease=lease,
            source=source,
            actor=actor,
        )
        if adopted is not None:
            return adopted
        (
            command_id,
            command_kind,
            request,
            result,
            auxiliary_writes,
            _target,
        ) = _card13_operator_control_projection(source)
        metadata = self.read_metadata()
        authorization = {"authorization_digest": source.authorization_digest}
        authority = _issue_revision_command_authority(
            family=RevisionCommandFamily.OPERATOR,
            source=source,
            project_id=self.project_id,
            root_identity=self.paths.root_identity,
            command_id=command_id,
            actor=actor,
            command_kind=command_kind,
            request=request,
            writes=(),
            result=result,
            auxiliary_writes=auxiliary_writes,
            evidence_head_advances=(),
            authorization=authorization,
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        return self.apply_revision_command(
            lease=lease,
            command_authority=authority,
            command_id=command_id,
            actor=actor,
            command_kind=command_kind,
            request=request,
            writes=(),
            result=result,
            auxiliary_writes=auxiliary_writes,
            evidence_head_advances=(),
            authorization=authorization,
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )

    def persist_card13_lifecycle_alert(
        self,
        *,
        lease: WriterLease,
        source: object,
        actor: str,
    ) -> CommandOutcome:
        """Persist/adopt one exact D or A2 lifecycle alert through OPERATOR."""

        from .card13_lifecycle import Card13LifecycleAlertSource

        if type(source) is not Card13LifecycleAlertSource:
            raise TypeError("source must be Card13LifecycleAlertSource")
        return self._persist_card13_operator_control(
            lease=lease,
            source=source,
            actor=actor,
        )

    def resolve_card13_lifecycle_a2_hold(
        self,
        *,
        lease: WriterLease,
        source: object,
        actor: str,
    ) -> CommandOutcome:
        """Persist/adopt the exact current-fence A2 resolution through OPERATOR."""

        from .card13_lifecycle import Card13LifecycleHoldResolutionSource

        if type(source) is not Card13LifecycleHoldResolutionSource:
            raise TypeError("source must be Card13LifecycleHoldResolutionSource")
        return self._persist_card13_operator_control(
            lease=lease,
            source=source,
            actor=actor,
        )

    def apply_card13_lifecycle_transition(
        self,
        *,
        source: object,
        lease: WriterLease,
        actor: str,
    ) -> CommandOutcome:
        """Persist one exact Card13 control transition through the sole writer."""

        from .card13_lifecycle import Card13LifecycleTransitionSource

        if type(source) is not Card13LifecycleTransitionSource:
            raise TypeError(
                "Card13 lifecycle persistence requires its exact transition source"
            )
        source.verify_issued()
        control = source.control_snapshot
        control.verify_issued()
        snapshot = source.snapshot
        source_mapping = source.to_mapping()
        request = {
            "operation_id": snapshot.operation_id,
            "authorization_digest": snapshot.authorization_digest,
            "state_sequence": snapshot.state_sequence,
            "transition": source.transition,
            "transition_at": source_mapping["transition_at"],
            "writer_epoch": source.writer_epoch,
            "control_snapshot_sha256": control.digest_sha256,
            "expected_project_commit": control.project_commit,
            "expected_root_digest": control.root_digest,
            "expected_canonical_authority_digest": (
                control.canonical_authority_digest
            ),
            "previous_record_sha256": source.previous_record_sha256,
            "previous_snapshot_sha256": source_mapping["previous_snapshot_sha256"],
            "capability_digest": source_mapping["capability_digest"],
            "capability": source_mapping["capability"],
            "snapshot_sha256": snapshot.digest_sha256,
            "record_sha256": source.record_sha256,
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }
        auxiliary = AuxiliaryWrite(
            AuxiliaryTable.CARD13_LIFECYCLE_TRANSITION,
            {
                "operation_id": snapshot.operation_id,
                "authorization_digest": snapshot.authorization_digest,
                "state_sequence": snapshot.state_sequence,
                "transition_kind": source.transition,
                "transition_at": source_mapping["transition_at"],
                "writer_epoch": source.writer_epoch,
                "control_snapshot_sha256": control.digest_sha256,
                "expected_project_commit": control.project_commit,
                "expected_root_digest": control.root_digest,
                "expected_canonical_authority_digest": (
                    control.canonical_authority_digest
                ),
                "previous_record_sha256": source.previous_record_sha256,
                "previous_snapshot_sha256": source_mapping[
                    "previous_snapshot_sha256"
                ],
                "capability_digest": source_mapping["capability_digest"],
                "capability_json": source_mapping["capability"],
                "snapshot_json": snapshot.to_mapping(),
                "snapshot_sha256": snapshot.digest_sha256,
                "record_sha256": source.record_sha256,
            },
        )
        command_id = (
            f"card13.lifecycle.{snapshot.operation_id}."
            f"{snapshot.state_sequence}.{source.record_sha256}"
        )
        result = {
            "operation_id": snapshot.operation_id,
            "state_sequence": snapshot.state_sequence,
            "record_sha256": source.record_sha256,
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }
        authorization = {"authorization_digest": snapshot.authorization_digest}
        authority = _issue_revision_command_authority(
            family=RevisionCommandFamily.CARD13,
            source=source,
            project_id=self.project_id,
            root_identity=self.paths.root_identity,
            command_id=command_id,
            actor=actor,
            command_kind="persist_card13_lifecycle_transition",
            request=request,
            writes=(),
            result=result,
            auxiliary_writes=(auxiliary,),
            evidence_head_advances=(),
            authorization=authorization,
            expected_project_commit=control.project_commit,
            expected_root_digest=control.root_digest,
            expected_canonical_authority_digest=(
                control.canonical_authority_digest
            ),
        )
        return self.apply_revision_command(
            lease=lease,
            command_authority=authority,
            command_id=command_id,
            actor=actor,
            command_kind="persist_card13_lifecycle_transition",
            request=request,
            writes=(),
            result=result,
            auxiliary_writes=(auxiliary,),
            evidence_head_advances=(),
            authorization=authorization,
            expected_project_commit=control.project_commit,
            expected_root_digest=control.root_digest,
            expected_canonical_authority_digest=(
                control.canonical_authority_digest
            ),
        )

    def apply_card11_activation_command(
        self,
        *,
        source: object,
        lease: WriterLease,
        held_lease: HeldKernelLease,
        command_id: str,
        actor: str,
        request: Mapping[str, Any],
        result: Mapping[str, Any],
        auxiliary_writes: Sequence[AuxiliaryWrite],
        evidence_head_advances: Sequence[EvidenceHeadAdvance],
    ) -> CommandOutcome:
        """Persist the sole Card11 research-data command through its exact source."""

        from .card11_activation import Card11ActivationCommandSource

        if type(source) is not Card11ActivationCommandSource:
            raise TypeError("Card11 activation requires its exact command source")
        capability = source.capability
        capability.verify_issued()
        if capability.capability_kind != "activate_campaign_observer":
            raise WorkspaceIntegrityError("Card11 source capability kind is invalid")
        authority = _issue_revision_command_authority(
            family=RevisionCommandFamily.CARD11,
            source=source,
            project_id=self.project_id,
            root_identity=self.paths.root_identity,
            command_id=command_id,
            actor=actor,
            command_kind="activate_campaign_observer",
            request=request,
            writes=(),
            result=result,
            auxiliary_writes=auxiliary_writes,
            evidence_head_advances=evidence_head_advances,
            authorization=None,
            expected_project_commit=capability.expected_project_commit,
            expected_root_digest=capability.expected_root_digest,
            expected_canonical_authority_digest=(
                capability.canonical_authority_digest
            ),
        )
        return self._apply_revision_command_authoritative(
            lease=lease,
            command_authority=authority,
            command_id=command_id,
            actor=actor,
            command_kind="activate_campaign_observer",
            request=request,
            writes=(),
            result=result,
            auxiliary_writes=auxiliary_writes,
            evidence_head_advances=evidence_head_advances,
            authorization=None,
            expected_project_commit=capability.expected_project_commit,
            expected_root_digest=capability.expected_root_digest,
            expected_canonical_authority_digest=(
                capability.canonical_authority_digest
            ),
            card11_capability=capability,
            held_lease=held_lease,
        )

    def _apply_revision_command_authoritative(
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
        authorization: Mapping[str, Any] | None = None,
        expected_project_commit: int,
        expected_root_digest: str,
        expected_canonical_authority_digest: str,
        card11_capability: object | None = None,
        held_lease: HeldKernelLease | None = None,
    ) -> CommandOutcome:
        """Atomically append immutable revisions, heads, journal, and replay result."""

        command_id = _require_text(command_id, "command_id")
        actor = _require_text(actor, "actor")
        command_kind = _require_text(command_kind, "command_kind")
        observation_started = perf_counter()
        if type(command_authority) is not RevisionCommandAuthority:
            raise WorkspaceIntegrityError(
                "revision command requires an exact module-issued authority"
            )
        command_authority.verify_issued()
        if command_authority.bound_root_identity != self.paths.root_identity:
            raise WorkspaceIntegrityError(
                "revision command authority belongs to another physical workspace root"
            )
        if not writes and not auxiliary_writes and not evidence_head_advances:
            raise ValueError("a workspace command must contain a revision or auxiliary write")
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
            authorization=authorization,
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
        authorization_payload = canonical_payload(authorization or {})
        bound_request = _bound_revision_command_request(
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
            authorization=authorization,
            command_authority=command_authority,
            expected_project_commit=expected_project_commit,
            expected_root_digest=expected_root_digest,
            expected_canonical_authority_digest=(
                expected_canonical_authority_digest
            ),
        )
        now = self._clock()

        with self._connection() as connection:
            self.paths.revalidate_physical(require_root=True, require_database=True)
            connection.execute("BEGIN IMMEDIATE")
            try:
                is_card11 = (
                    command_authority.family is RevisionCommandFamily.CARD11
                )
                replay = (
                    None
                    if is_card11
                    else self._replay_if_present(
                        connection,
                        command_id=command_id,
                        actor=actor,
                        request_digest=bound_request.sha256,
                    )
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
                if (
                    command_authority.bound_writer_epoch is not None
                    and command_authority.bound_writer_epoch != lease.epoch
                ):
                    raise StaleWriterError(
                        "command capability writer epoch does not match the active lease"
                    )
                metadata = self._metadata(connection)
                operating_mode = str(metadata["operating_mode"])
                if operating_mode == "pre_cutover_observer" and not is_card11:
                    raise WorkspaceIntegrityError(
                        "pre_cutover_observer rejects ordinary revision command authority"
                    )
                if operating_mode != "pre_cutover_observer" and is_card11:
                    raise WorkspaceIntegrityError(
                        "Card11 command authority cannot write another operating mode"
                    )
                if operating_mode == "card13_nonsecret_qualification":
                    binding = _card13_nonsecret_qualification_binding(
                        connection,
                        metadata=metadata,
                    )
                    is_bound_lifecycle = (
                        command_authority.family is RevisionCommandFamily.CARD13
                        and command_authority.source_kind
                        == "card13_lifecycle_transition"
                    )
                    is_bound_qualification_evidence = (
                        command_authority.family is RevisionCommandFamily.EVIDENCE
                        and command_authority.source_kind
                        == "card13_qualification_evidence"
                    )
                    is_bound_operator_control = (
                        command_authority.family is RevisionCommandFamily.OPERATOR
                        and command_authority.source_kind
                        in {
                            "card13_lifecycle_alert",
                            "card13_lifecycle_hold_resolution",
                        }
                    )
                    if not (
                        is_bound_lifecycle
                        or is_bound_qualification_evidence
                        or is_bound_operator_control
                    ):
                        raise WorkspaceIntegrityError(
                            "Card13 nonsecret mode rejects commands outside its closed A-F ceiling"
                        )
                    if (
                        command_authority.card13_authorization_digest
                        != binding["authorization_digest"]
                        or lease.epoch != int(binding["writer_epoch"])
                        or lease.owner != binding["writer_owner"]
                    ):
                        raise WorkspaceIntegrityError(
                            "Card13 command authority or writer differs from its genesis binding"
                        )
                    if is_bound_qualification_evidence:
                        _validate_persisted_card13_qualification_evidence(
                            connection,
                            binding=binding,
                            command_authority=command_authority,
                            command_id=command_id,
                            actor=actor,
                            command_kind=command_kind,
                            request=request,
                            authorization=deep_thaw(authorization or {}),
                            result=deep_thaw(frozen_result),
                            auxiliary_writes=frozen_auxiliary,
                            evidence_head_advances=evidence_head_advances,
                        )
                    if is_bound_operator_control:
                        _validate_persisted_card13_operator_control(
                            connection,
                            binding=binding,
                            command_authority=command_authority,
                            command_id=command_id,
                            actor=actor,
                            command_kind=command_kind,
                            request=request,
                            authorization=deep_thaw(authorization or {}),
                            result=deep_thaw(frozen_result),
                            auxiliary_writes=frozen_auxiliary,
                        )
                elif (
                    command_authority.family is RevisionCommandFamily.CARD13
                    or command_authority.source_kind
                    in {
                        "card13_qualification_evidence",
                        "card13_lifecycle_alert",
                        "card13_lifecycle_hold_resolution",
                    }
                ):
                    raise WorkspaceIntegrityError(
                        "Card13 authority belongs only to its disposable qualification mode"
                    )
                _expected_state(
                    metadata,
                    expected_project_commit=expected_project_commit,
                    expected_root_digest=expected_root_digest,
                    expected_canonical_authority_digest=expected_canonical_authority_digest,
                )
                if is_card11:
                    from .card11_activation import Card11StoreCapability

                    if (
                        type(card11_capability) is not Card11StoreCapability
                        or type(held_lease) is not HeldKernelLease
                        or card11_capability.capability_kind
                        != "activate_campaign_observer"
                        or card11_capability.digest_sha256
                        != command_authority.card11_capability_digest
                        or card11_capability.nonce
                        != command_authority.card11_capability_nonce
                        or card11_capability.writer_epoch != lease.epoch
                        or card11_capability.command_id != command_id
                    ):
                        raise WorkspaceIntegrityError(
                            "Card11 command lacks its exact store capability and held lease"
                        )
                    self._consume_card11_capability(
                        connection,
                        capability=card11_capability,
                        held_lease=held_lease,
                        now=now,
                    )
                if command_authority.family is RevisionCommandFamily.OPERATOR:
                    _validate_persisted_operator_control(
                        connection,
                        command_kind=command_kind,
                        request=request,
                        auxiliary_writes=frozen_auxiliary,
                    )
                    self._validate_purported_complete_a1_persistence(
                        connection,
                        command_kind=command_kind,
                        auxiliary_writes=frozen_auxiliary,
                    )
                if command_authority.family is RevisionCommandFamily.CARD13:
                    _validate_persisted_card13_lifecycle(
                        connection,
                        auxiliary_writes=frozen_auxiliary,
                        store_now=now,
                    )
                _require_current_mission_bundle_snapshot(
                    connection,
                    project_id=self.project_id,
                    before_digest=command_authority.mission_snapshot_before_digest,
                    before_json=command_authority.mission_snapshot_before_json,
                    after_digest=command_authority.mission_snapshot_after_digest,
                )
                if (
                    command_authority.source_kind
                    == "mission_state_transition_certificate"
                ):
                    current_head_keys: set[str] = set()
                    for kind, (_, head_table) in _REVISION_TABLES.items():
                        current_head_keys.update(
                            TypedWorkspaceId(kind, str(row["object_id"])).key
                            for row in connection.execute(
                                f"SELECT object_id FROM {head_table}"
                            )
                        )
                    required_head_keys = {
                        object_key
                        for object_key, _ in command_authority.required_head_digests
                    }
                    if current_head_keys != required_head_keys:
                        raise StaleCommandError(
                            "Mission transition before-state does not match the complete current head set"
                        )
                for object_key, required_digest in command_authority.required_head_digests:
                    object_id = TypedWorkspaceId.parse(object_key)
                    revision_table, head_table = _REVISION_TABLES[object_id.kind]
                    row = connection.execute(
                        f"SELECT r.payload_digest FROM {head_table} h "
                        f"JOIN {revision_table} r ON r.object_id = h.object_id "
                        "AND r.revision = h.revision WHERE h.object_id = ?",
                        (object_id.value,),
                    ).fetchone()
                    if row is None or str(row["payload_digest"]) != required_digest:
                        raise StaleCommandError(
                            f"required typed source head is stale: {object_key}"
                        )
                current_commit = int(metadata["current_project_commit"])
                planned: list[tuple[RevisionWrite, Any, Any, Any, int, int | None]] = []
                for write, payload, auth_payload, terminal_payload in prepared:
                    _, head_table = _REVISION_TABLES[write.object_id.kind]
                    head = connection.execute(
                        f"SELECT revision FROM {head_table} WHERE object_id = ?",
                        (write.object_id.value,),
                    ).fetchone()
                    actual_revision = int(head["revision"]) if head is not None else None
                    if actual_revision != write.expected_revision:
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
                prepared_auxiliary, reused_attempt_ingress = (
                    _resolve_attempt_ingress_replays(
                        connection,
                        prepared_auxiliary,
                        family=command_authority.family,
                        command_kind=command_kind,
                    )
                )
                _validate_resolution_relation_endpoints(
                    connection,
                    prepared_auxiliary,
                )
                new_evidence_revisions = {
                    (str(item.values["evidence_id"]), int(item.values["revision"])): str(
                        item.values["payload_digest"]
                    )
                    for item in prepared_auxiliary
                    if item.table is AuxiliaryTable.EVIDENCE_ITEM_REVISION
                }
                prepared_head_advances: list[dict[str, Any]] = []
                for advance in evidence_head_advances:
                    current_head = connection.execute(
                        "SELECT revision, payload_digest FROM evidence_item_head "
                        "WHERE evidence_id = ?",
                        (advance.evidence_id,),
                    ).fetchone()
                    actual_revision = int(current_head["revision"]) if current_head else None
                    actual_digest = str(current_head["payload_digest"]) if current_head else None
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
                            "SELECT payload_digest FROM evidence_item_revision "
                            "WHERE evidence_id = ? AND revision = ?",
                            (advance.evidence_id, advance.target_revision),
                        ).fetchone()
                        target_digest = (
                            str(target_row["payload_digest"]) if target_row is not None else None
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
                evidence_head_advances_payload = canonical_payload(prepared_head_advances)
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
                    "canonical_effect": "none",
                    "predecessor_digest": predecessor_digest,
                    "created_at": now,
                }
                transition_digest = _digest(canonical_json_bytes(transition_body))

                connection.execute(
                    "INSERT INTO project_commit("
                    "commit_no, project_id, root_digest, canonical_authority_digest, "
                    "transition_head_digest, command_id, created_by, created_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        commit_no,
                        self.project_id,
                        "0" * 64,
                        metadata["canonical_authority_digest"],
                        transition_digest,
                        command_id,
                        actor,
                        now,
                    ),
                )
                for write, payload, auth_payload, terminal_payload, revision, predecessor in planned:
                    revision_table, head_table = _REVISION_TABLES[write.object_id.kind]
                    revision_values = {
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
                    connection.execute(
                        f"INSERT INTO {revision_table}("
                        "object_id, revision, payload_json, payload_digest, predecessor_revision, "
                        "created_actor, created_session_id, created_evidence_id, authorization_json, "
                        "terminal_history_json, created_at, row_digest"
                        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            *revision_values.values(),
                            _row_digest(revision_table, revision_values),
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
                    columns_sql = ", ".join(spec.columns)
                    placeholders = ", ".join("?" for _ in spec.columns)
                    values_tuple = tuple(
                        auxiliary.values[column] for column in spec.columns
                    )
                    auxiliary_primary_key = tuple(
                        auxiliary.values[column] for column in spec.primary_key
                    )
                    if (
                        auxiliary.table,
                        auxiliary_primary_key,
                    ) in reused_attempt_ingress:
                        continue
                    if auxiliary.table is AuxiliaryTable.RESERVATION:
                        existing = connection.execute(
                            f"SELECT {columns_sql} FROM reservation "
                            "WHERE reservation_id = ?",
                            (auxiliary.values["reservation_id"],),
                        ).fetchone()
                        if existing is None:
                            if auxiliary.values["lifecycle"] not in {"reserved", "held"}:
                                raise StaleCommandError(
                                    "new Reservation must begin reserved or held"
                                )
                            connection.execute(
                                f"INSERT INTO reservation({columns_sql}) "
                                f"VALUES ({placeholders})",
                                values_tuple,
                            )
                        else:
                            attempt_settlement = (
                                command_authority.family
                                is RevisionCommandFamily.ATTEMPT
                                and str(existing["lifecycle"])
                                in {"reserved", "held"}
                                and auxiliary.values["lifecycle"] == "settled"
                            )
                            mission_fence = (
                                command_authority.family
                                is RevisionCommandFamily.MISSION
                                and command_authority.source_kind
                                == "mission_state_transition_certificate"
                                and str(existing["lifecycle"]) == "reserved"
                                and auxiliary.values["lifecycle"] == "held"
                            )
                            if not (attempt_settlement or mission_fence):
                                raise StaleCommandError(
                                    "Reservation transition is not an authorized settle or Mission fence"
                                )
                            for column in (
                                "reservation_id",
                                "mission_id",
                                "mission_revision",
                                "session_id",
                                "ceiling_json",
                            ):
                                if existing[column] != auxiliary.values[column]:
                                    raise StaleCommandError(
                                        "Reservation settlement changed immutable scope"
                                    )
                            connection.execute(
                                "UPDATE reservation SET lifecycle = ?, command_id = ?, "
                                "created_at = ? WHERE reservation_id = ?",
                                (
                                    auxiliary.values["lifecycle"],
                                    auxiliary.values["command_id"],
                                    auxiliary.values["created_at"],
                                    auxiliary.values["reservation_id"],
                                ),
                            )
                        connection.execute(
                            "INSERT INTO reservation_revision("
                            "reservation_id, project_commit_no, mission_id, "
                            "mission_revision, session_id, ceiling_json, lifecycle, "
                            "command_id, created_at, row_digest"
                            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (
                                auxiliary.values["reservation_id"],
                                commit_no,
                                auxiliary.values["mission_id"],
                                auxiliary.values["mission_revision"],
                                auxiliary.values["session_id"],
                                auxiliary.values["ceiling_json"],
                                auxiliary.values["lifecycle"],
                                auxiliary.values["command_id"],
                                auxiliary.values["created_at"],
                                auxiliary.row_digest,
                            ),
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
                )

                _insert_mission_bundle_snapshot(
                    connection,
                    project_commit_no=commit_no,
                    project_id=self.project_id,
                    source_kind=command_authority.source_kind,
                    bundle_digest=command_authority.mission_snapshot_after_digest,
                    bundle_json=command_authority.mission_snapshot_after_json,
                    created_at=now,
                )

                root_digest = self._head_root_digest(
                    connection,
                    canonical_authority_digest=str(metadata["canonical_authority_digest"]),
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
                        "canonical_effect": "none",
                    }
                )
                connection.execute(
                    "INSERT INTO transition_journal("
                    "sequence_no, project_id, project_commit_no, command_id, command_kind, "
                    "request_digest, actor, writer_epoch, changed_heads_json, auxiliary_writes_json, auxiliary_writes_digest, authorization_json, "
                    "evidence_head_advances_json, evidence_head_advances_digest, "
                    "canonical_effect, predecessor_digest, digest_sha256, created_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'none', ?, ?, ?)",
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
                connection.execute(
                    "UPDATE workspace_metadata SET current_project_commit = ?, "
                    "current_root_digest = ?, transition_head_digest = ?, updated_at = ? "
                    "WHERE singleton = 1",
                    (commit_no, root_digest, transition_digest, now),
                )
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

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

    def _validate_purported_complete_a1_persistence(
        self,
        connection: sqlite3.Connection,
        *,
        command_kind: str,
        auxiliary_writes: Sequence[AuxiliaryWrite],
    ) -> None:
        """Require verified Evidence/CAS before one canonical complete-route A1."""

        if command_kind != "persist_alert_bundle":
            return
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
        route_ids = purported_complete_route_ids(package_sha256)
        summary = event.values.get("summary_json")
        if (
            alert_id != route_ids.alert_id
            or event.values.get("severity") != "A1"
            or not isinstance(summary, Mapping)
            or set(summary)
            != {"summary_code", "trigger_digest", "closure_digest"}
            or summary.get("summary_code") != "candidate_review_required"
            or summary.get("trigger_digest") != package_sha256
            or not isinstance(summary.get("closure_digest"), str)
            or re.fullmatch(r"[0-9a-f]{64}", str(summary["closure_digest"]))
            is None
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
            if item.table is AuxiliaryTable.HOLD
            and item.values["alert_id"] == alert_id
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
    ) -> None:
        """Fail the writer transaction unless verified availability is real."""

        cas = EvidenceCAS(self.paths)
        verified_evidence: set[tuple[str, int]] = set()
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
                    if integrity != "verified" or quarantine != "clear":
                        raise WorkspaceIntegrityError(
                            "verified-available Blob metadata has incompatible state"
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
                    verified_evidence.add(
                        (str(item.values["evidence_id"]), int(item.values["revision"]))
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

        if not verified_evidence.issubset(closure_evidence):
            raise WorkspaceIntegrityError(
                "verified-available Evidence requires an exact closure in the same command"
            )
        if closure_ids:
            metadata = self._metadata(connection)
            for closure_id in closure_ids:
                self._load_verified_closure_bundle_from_connection(
                    connection,
                    cas=cas,
                    closure_id=closure_id,
                    metadata=metadata,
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
                event, attributes["status"] = EventKind.EVIDENCE_CLOSURE_CHECKED, "verified"
            elif item.table is AuxiliaryTable.RESERVATION:
                event, attributes["status"] = EventKind.RESERVATION_CHANGED, "committed"
                attributes["session_id"] = str(values["session_id"])
                identity = str(values["reservation_id"])
            elif item.table is AuxiliaryTable.SESSION_SETTLEMENT:
                event, attributes["status"] = EventKind.SETTLEMENT_CHANGED, "settled"
                attributes["session_id"] = str(values["session_id"])
                identity = str(values["settlement_id"])
            elif item.table is AuxiliaryTable.ATTEMPT_REFERENCE:
                event, attributes["status"] = EventKind.ATTEMPT_REFERENCE_CHANGED, "committed"
                attributes["attempt_id"] = str(values["attempt_id"])
                identity = str(values["attempt_id"])
            elif item.table is AuxiliaryTable.INBOX_RECEIPT:
                event, attributes["status"] = EventKind.ATTEMPT_RECONCILED, "receipt_persisted"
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
                event, attributes["status"] = EventKind.DELIVERY_INTENT_CHANGED, "inactive"
                attributes["alert_id"] = str(values["alert_id"])
                identity = str(values["delivery_intent_id"])
            if event is not None and (event, identity) not in emitted:
                emitted.add((event, identity))
                self._observe_event(event, attributes)

    @contextmanager
    def snapshot_connection(self) -> Iterator[sqlite3.Connection]:
        """Expose a read-only, profiled snapshot connection for bounded queries."""

        with self._connection(read_only=True) as connection:
            self._reject_card11_ordinary_access(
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
            raise WorkspaceStoreError("backup target parent must be an existing plain directory")
        created = False
        try:
            descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(descriptor)
            created = True
            with self._connection(read_only=True) as source:
                destination = sqlite3.connect(target, isolation_level=None)
                try:
                    source.backup(destination)
                finally:
                    destination.close()
            copied = _connect_workspace(target)
            try:
                copied_schema = verify_schema(copied)
                copied_report = self.verify_integrity(_connection_override=copied)
                copied_metadata = self._metadata(copied)
                high_watermark = int(
                    copied.execute(
                        "SELECT COALESCE(MAX(epoch), 0) FROM writer_epoch"
                    ).fetchone()[0]
                )
                copied.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                mode = str(copied.execute("PRAGMA journal_mode = DELETE").fetchone()[0]).casefold()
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
                canonical_authority_digest=str(copied_metadata["canonical_authority_digest"]),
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
        revision_table, head_table = _REVISION_TABLES[object_id.kind]
        with self._connection(read_only=True) as connection:
            self._reject_card11_ordinary_access(
                connection,
                operation="revision reads",
            )
            row = connection.execute(
                f"SELECT r.* FROM {head_table} h JOIN {revision_table} r "
                "ON r.object_id = h.object_id AND r.revision = h.revision "
                "WHERE h.object_id = ?",
                (object_id.value,),
            ).fetchone()
        return None if row is None else self._stored_revision(object_id, row)

    def get_revision(self, reference: RevisionRef) -> StoredRevision | None:
        revision_table, _ = _REVISION_TABLES[reference.object_id.kind]
        with self._connection(read_only=True) as connection:
            self._reject_card11_ordinary_access(
                connection,
                operation="revision reads",
            )
            row = connection.execute(
                f"SELECT * FROM {revision_table} WHERE object_id = ? AND revision = ?",
                (reference.object_id.value, reference.revision),
            ).fetchone()
        return None if row is None else self._stored_revision(reference.object_id, row)

    def read_metadata(self) -> Mapping[str, Any]:
        with self._connection(read_only=True) as connection:
            self._reject_card11_ordinary_access(
                connection,
                operation="metadata reads",
            )
            row = self._metadata(connection)
        return MappingProxyType(dict(row))

    def read_card11_workspace_snapshot(self) -> Card11WorkspaceSnapshot:
        """Issue the sole atomic Card11 store readback.

        Only safe metadata and counts leave the store.  Campaign bytes,
        administrative Evidence bytes, raw SQL, and ordinary entity reads are
        deliberately absent from this capability.
        """

        with self._connection(read_only=True) as connection:
            connection.execute("BEGIN")
            try:
                metadata = self._metadata(connection)
                if str(metadata["operating_mode"]) != "pre_cutover_observer":
                    raise WorkspaceIntegrityError(
                        "Card11 snapshot requires pre_cutover_observer mode"
                    )
                genesis_row, genesis = self._card11_genesis(connection)
                source_quiesced_rows = tuple(
                    connection.execute(
                        "SELECT * FROM card11_activation_record "
                        "WHERE operation_id = ? AND record_kind = "
                        "'source_quiesced'",
                        (genesis["operation_id"],),
                    )
                )
                if len(source_quiesced_rows) > 1:
                    raise WorkspaceIntegrityError(
                        "Card11 has multiple source-quiesced records"
                    )
                binding = connection.execute(
                    "SELECT * FROM card11_activation_binding "
                    "WHERE operation_id = ?",
                    (genesis["operation_id"],),
                ).fetchone()
                observation = connection.execute(
                    "SELECT * FROM card11_campaign_observation "
                    "WHERE operation_id = ?",
                    (genesis["operation_id"],),
                ).fetchone()
                if (binding is None) != (observation is None):
                    raise WorkspaceIntegrityError(
                        "Card11 binding and observation are incomplete"
                    )
                if binding is not None and (
                    str(binding["observation_digest"])
                    != str(observation["observation_digest"])
                    or str(binding["closure_id"])
                    != str(observation["closure_id"])
                ):
                    raise WorkspaceIntegrityError(
                        "Card11 binding and observation disagree"
                    )
                launch_counts = self._card11_launch_capable_counts(connection)
                alert_count = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM alert_event"
                    ).fetchone()[0]
                )
                open_hold_count = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM hold h WHERE h.lifecycle = 'open' "
                        "AND NOT EXISTS (SELECT 1 FROM hold_resolution r "
                        "WHERE r.hold_id = h.hold_id)"
                    ).fetchone()[0]
                )
                writer_high_watermark = int(
                    connection.execute(
                        "SELECT COALESCE(MAX(epoch), 0) FROM writer_epoch"
                    ).fetchone()[0]
                )
                lifecycle = str(metadata["lifecycle"])
                zero_launch_reasons = {
                    "adapter_not_active",
                    "campaign_v4_coordination_only",
                    "mission_absent_by_design",
                    "no_launch_eligible_session",
                    "pre_cutover_observer_mode",
                }
                if lifecycle == "offline":
                    zero_launch_reasons.add("writer_not_claimed")
                elif lifecycle == "quiesced":
                    zero_launch_reasons.add("writer_quiesced")
                elif lifecycle == "blocked_read_only":
                    zero_launch_reasons.update(
                        {
                            "workspace_blocked_read_only",
                            "recovery_resume_required",
                        }
                    )
                values: dict[str, Any] = {
                    "project_id": self.project_id,
                    "schema_version": int(metadata["schema_version"]),
                    "operating_mode": str(metadata["operating_mode"]),
                    "lifecycle": lifecycle,
                    "root_identity": str(metadata["root_identity"]),
                    "current_writer_epoch": (
                        int(metadata["current_writer_epoch"])
                        if metadata["current_writer_epoch"] is not None
                        else None
                    ),
                    "writer_epoch_high_watermark": writer_high_watermark,
                    "project_commit": int(metadata["current_project_commit"]),
                    "root_digest": str(metadata["current_root_digest"]),
                    "transition_head_digest": (
                        str(metadata["transition_head_digest"])
                        if metadata["transition_head_digest"] is not None
                        else None
                    ),
                    "canonical_authority_digest": str(
                        metadata["canonical_authority_digest"]
                    ),
                    "operation_id": str(genesis["operation_id"]),
                    "activation_plan_digest": str(
                        genesis["activation_plan_digest"]
                    ),
                    "genesis_digest": str(genesis_row["payload_digest"]),
                    "permit_digest": str(genesis["permit_digest"]),
                    "grant_digest": str(genesis["grant_digest"]),
                    "provisioning_capability_digest": str(
                        genesis["provisioning_capability_digest"]
                    ),
                    "lease_scope_digest": str(genesis["lease_scope_digest"]),
                    "lease_id": str(genesis["lease_id"]),
                    "trusted_base_identity": str(
                        genesis["trusted_base_identity"]
                    ),
                    "direct_parent_identity": str(
                        genesis["direct_parent_identity"]
                    ),
                    "source_commit": str(genesis["source_commit"]),
                    "campaign_sha256": str(genesis["campaign_sha256"]),
                    "protocol_sha256": str(genesis["protocol_sha256"]),
                    "import_manifest_digest": str(
                        genesis["import_manifest_digest"]
                    ),
                    "source_quiesced_digest": (
                        str(source_quiesced_rows[0]["payload_digest"])
                        if source_quiesced_rows
                        else None
                    ),
                    "campaign_observation_digest": (
                        str(observation["observation_digest"])
                        if observation is not None
                        else None
                    ),
                    "administrative_closure_digest": (
                        str(binding["closure_digest"])
                        if binding is not None
                        else None
                    ),
                    "strategy_record_count": int(
                        connection.execute(
                            "SELECT COUNT(*) FROM strategy_revision"
                        ).fetchone()[0]
                    ),
                    "launch_capable_record_counts": launch_counts,
                    "alert_count": alert_count,
                    "open_hold_count": open_hold_count,
                    "zero_launch_reasons": tuple(sorted(zero_launch_reasons)),
                }
            finally:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
        body_digest = _digest(canonical_json_bytes(values))
        snapshot = Card11WorkspaceSnapshot(
            **values,
            snapshot_sha256=body_digest,
        )
        object.__setattr__(
            snapshot,
            "_issuance_tag",
            hmac.new(
                _CARD11_SNAPSHOT_KEY,
                body_digest.encode("ascii"),
                hashlib.sha256,
            ).digest(),
        )
        snapshot.verify_issued()
        return snapshot

    def read_research_control_snapshot(self) -> ResearchControlStoreSnapshot:
        """Issue the sole pinned P11-D research-control readback.

        Mission, Evidence-relation, hold, reservation, A1-intake, recovery,
        commit/root, canonical, and writer facts are captured under one
        explicit SQLite read transaction.  The shared pure projection is then
        derived from those immutable captured bytes.  Nothing is launched or
        mutated.
        """

        with self._connection(read_only=True) as connection:
            connection.execute("BEGIN")
            try:
                metadata = self._metadata(connection)
                writer_epoch_high_watermark = int(
                    connection.execute(
                        "SELECT COALESCE(MAX(epoch), 0) FROM writer_epoch"
                    ).fetchone()[0]
                )
                operating_mode = str(metadata["operating_mode"])
                if operating_mode == "pre_cutover_observer":
                    mission_bundle_sha256 = None
                    source_document = _card11_research_control_source_document(
                        connection,
                        metadata=metadata,
                    )
                elif operating_mode == "card13_nonsecret_qualification":
                    mission_bundle_sha256 = None
                    source_document = (
                        _card13_nonsecret_research_control_source_document(
                            connection,
                            metadata=metadata,
                        )
                    )
                elif operating_mode == "inactive_foundation":
                    mission_bundle, mission_bundle_sha256 = (
                        _load_current_mission_bundle_snapshot(
                            connection,
                            project_id=self.project_id,
                        )
                    )
                    source_document = _research_control_source_document(
                        connection,
                        metadata=metadata,
                        mission_bundle=mission_bundle,
                    )
                else:
                    raise WorkspaceIntegrityError(
                        "research control does not support this operating mode"
                    )
                card13_lifecycle_heads = _card13_lifecycle_heads(connection)
            finally:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
        source_sha256 = _digest(canonical_json_bytes(source_document))
        bound = bind_research_control_source_snapshot(
            source_document,
            expected_digest_sha256=source_sha256,
        )
        if not bound.ok or bound.value is None:
            assert bound.failure is not None
            raise WorkspaceIntegrityError(
                "research-control source validation failed: "
                f"{bound.failure.location}: {bound.failure.message}"
            )
        derived = derive_research_control(bound.value)
        if not derived.ok or derived.value is None:
            assert derived.failure is not None
            raise WorkspaceIntegrityError(
                "research-control projection failed: "
                f"{derived.failure.location}: {derived.failure.message}"
            )
        shadow_owner_heads = tuple(
            item
            for item in card13_lifecycle_heads
            if item["snapshot"].get("active_coordination_epoch", {}).get("owner")
            == "shadow_qualification"
        )
        if len(shadow_owner_heads) > 1:
            raise WorkspaceIntegrityError(
                "multiple Card13 operations claim effective shadow coordination"
            )
        source_schema_version = bound.value.document["schema_version"]
        if source_schema_version == RESEARCH_CONTROL_SOURCE_SCHEMA_VERSION:
            effective_coordination_owner = "mission"
        elif source_schema_version == CARD11_RESEARCH_CONTROL_SOURCE_SCHEMA_VERSION:
            effective_coordination_owner = "campaign_v4"
        elif (
            source_schema_version
            == CARD13_NONSECRET_RESEARCH_CONTROL_SOURCE_SCHEMA_VERSION
        ):
            effective_coordination_owner = (
                "card13_shadow_qualification"
                if shadow_owner_heads
                else "card13_nonsecret_campaign_premise"
            )
        else:
            raise WorkspaceIntegrityError(
                "research-control source schema is unsupported"
            )
        card13_shadow_activation_quiescent = (
            source_schema_version
            == CARD13_NONSECRET_RESEARCH_CONTROL_SOURCE_SCHEMA_VERSION
            and effective_coordination_owner
            == "card13_nonsecret_campaign_premise"
            and bound.value.document.get("coordination_basis", {}).get("kind")
            == "card13_nonsecret_synthetic_campaign_premise"
            and bound.value.document.get("launch_control", {}).get("adapter_state")
            == "inactive"
            and not derived.value.payload.get("session_eligibility", ())
            and metadata["current_writer_epoch"] is not None
            and int(metadata["current_writer_epoch"]) == 1
            and writer_epoch_high_watermark == 1
            and str(metadata["lifecycle"]) == "active"
            and all(
                item["operation_id"]
                == bound.value.document.get("qualification_binding", {}).get(
                    "operation_id"
                )
                and item["authorization_digest"]
                == bound.value.document.get("qualification_binding", {}).get(
                    "authorization_digest"
                )
                for item in card13_lifecycle_heads
            )
        )
        return _issue_research_control_store_snapshot(
            project_id=str(metadata["project_id"]),
            project_commit=int(metadata["current_project_commit"]),
            root_digest=str(metadata["current_root_digest"]),
            canonical_authority_digest=str(metadata["canonical_authority_digest"]),
            current_writer_epoch=(
                int(metadata["current_writer_epoch"])
                if metadata["current_writer_epoch"] is not None
                else None
            ),
            writer_epoch_high_watermark=writer_epoch_high_watermark,
            mission_bundle_sha256=mission_bundle_sha256,
            card13_lifecycle_heads=card13_lifecycle_heads,
            card13_shadow_activation_quiescent=(
                card13_shadow_activation_quiescent
            ),
            effective_coordination_owner=effective_coordination_owner,
            source_snapshot=bound.value,
            projection=derived.value,
        )

    def read_card13_lifecycle_checkpoint(
        self,
        *,
        operation_id: str,
        authorization_digest: str,
    ) -> object:
        """Read one exact Card13 head from the canonical control snapshot."""

        from .card13_lifecycle import (
            Card13LifecycleCheckpoint,
            Card13LifecycleError,
            _snapshot_from_mapping,
        )

        operation_id = _require_text(operation_id, "Card13 operation_id")
        if not re.fullmatch(r"[0-9a-f]{64}", authorization_digest):
            raise ValueError("Card13 authorization_digest must be lowercase SHA-256")
        control = self.read_research_control_snapshot()
        control.verify_issued()
        head = next(
            (
                item
                for item in control.card13_lifecycle_heads
                if item["operation_id"] == operation_id
            ),
            None,
        )
        if head is None:
            raise Card13LifecycleError(
                "lifecycle_checkpoint_missing",
                "Card13 lifecycle checkpoint is unavailable",
            )
        if head["authorization_digest"] != authorization_digest:
            raise Card13LifecycleError(
                "lifecycle_authorization_mismatch",
                "Card13 lifecycle head belongs to another authorization",
            )
        snapshot = _snapshot_from_mapping(deep_thaw(head["snapshot"]))
        if (
            snapshot.operation_id != operation_id
            or snapshot.authorization_digest != authorization_digest
            or snapshot.state_sequence != head["state_sequence"]
            or snapshot.digest_sha256 != head["snapshot_sha256"]
        ):
            raise WorkspaceIntegrityError(
                "Card13 lifecycle checkpoint differs from its control head"
            )
        return Card13LifecycleCheckpoint(
            snapshot=snapshot,
            record_sha256=str(head["record_sha256"]),
            control_snapshot=control,
        )

    def read_operator_control_snapshot(self) -> OperatorControlSnapshot:
        """Read the persisted safe alert boundary without granting mutation."""

        with self._connection(read_only=True) as connection:
            self._reject_card11_ordinary_access(
                connection,
                operation="ordinary operator-control reads",
            )
            # Read-only connections use SQLite autocommit.  Pin an explicit
            # transaction before the first SELECT so the commit/root binding
            # and every alert/hold row come from one WAL snapshot.
            connection.execute("BEGIN")
            try:
                metadata = self._metadata(connection)
                writer_epoch_high_watermark = int(
                    connection.execute(
                        "SELECT COALESCE(MAX(epoch), 0) FROM writer_epoch"
                    ).fetchone()[0]
                )
                scopes_by_alert: dict[str, list[Mapping[str, Any]]] = {}
                for row in connection.execute(
                    "SELECT alert_id, ordinal, scope_kind, scope_id, scope_revision "
                    "FROM alert_scope ORDER BY alert_id, ordinal"
                ):
                    scopes_by_alert.setdefault(str(row["alert_id"]), []).append(
                        {
                            "ordinal": int(row["ordinal"]),
                            "scope_kind": str(row["scope_kind"]),
                            "scope_id": str(row["scope_id"]),
                            "scope_revision": (
                                int(row["scope_revision"])
                                if row["scope_revision"] is not None
                                else None
                            ),
                        }
                    )
                alerts = tuple(
                    {
                        "alert_id": str(row["alert_id"]),
                        "severity": str(row["severity"]),
                        "summary": loads_strict_json_object(str(row["summary_json"])),
                        "proof_neutral": bool(row["proof_neutral"]),
                        "scopes": scopes_by_alert.get(str(row["alert_id"]), []),
                    }
                    for row in connection.execute(
                        "SELECT alert_id, severity, summary_json, proof_neutral "
                        "FROM alert_event ORDER BY alert_id"
                    )
                )
                delivery_intents = tuple(
                    {
                        "delivery_intent_id": str(row["delivery_intent_id"]),
                        "alert_id": str(row["alert_id"]),
                        "transport_kind": str(row["transport_kind"]),
                        "lifecycle": str(row["lifecycle"]),
                    }
                    for row in connection.execute(
                        "SELECT delivery_intent_id, alert_id, transport_kind, lifecycle "
                        "FROM alert_delivery_intent ORDER BY delivery_intent_id"
                    )
                )
                acknowledgements = tuple(
                    {
                        "acknowledgement_id": str(row["acknowledgement_id"]),
                        "alert_id": str(row["alert_id"]),
                        "principal_id": str(row["principal_id"]),
                        "command_request_digest": str(
                            row["command_request_digest"]
                        ),
                    }
                    for row in connection.execute(
                        "SELECT acknowledgement_id, alert_id, principal_id, "
                        "command_request_digest FROM alert_acknowledgement "
                        "ORDER BY acknowledgement_id"
                    )
                )
                holds = tuple(
                    {
                        "hold_id": str(row["hold_id"]),
                        "alert_id": str(row["alert_id"]),
                        "exact_scope": loads_strict_json(str(row["exact_scope_json"])),
                        "lifecycle": str(row["lifecycle"]),
                        "resolved": bool(row["resolved"]),
                    }
                    for row in connection.execute(
                        "SELECT h.hold_id, h.alert_id, h.exact_scope_json, h.lifecycle, "
                        "EXISTS(SELECT 1 FROM hold_resolution r WHERE r.hold_id = h.hold_id) "
                        "AS resolved FROM hold h ORDER BY h.hold_id"
                    )
                )
                resolutions = tuple(
                    {
                        "resolution_id": str(row["resolution_id"]),
                        "hold_id": str(row["hold_id"]),
                        "authorization": loads_strict_json_object(
                            str(row["authorization_json"])
                        ),
                        "resolution": loads_strict_json_object(
                            str(row["resolution_json"])
                        ),
                    }
                    for row in connection.execute(
                        "SELECT resolution_id, hold_id, authorization_json, resolution_json "
                        "FROM hold_resolution ORDER BY resolution_id"
                    )
                )
            finally:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
        return _issue_operator_control_snapshot(
            project_id=str(metadata["project_id"]),
            project_commit=int(metadata["current_project_commit"]),
            root_digest=str(metadata["current_root_digest"]),
            canonical_authority_digest=str(metadata["canonical_authority_digest"]),
            current_writer_epoch=(
                int(metadata["current_writer_epoch"])
                if metadata["current_writer_epoch"] is not None
                else None
            ),
            writer_epoch_high_watermark=writer_epoch_high_watermark,
            alerts=alerts,
            delivery_intents=delivery_intents,
            acknowledgements=acknowledgements,
            holds=holds,
            resolutions=resolutions,
        )

    def issue_operator_command_capability(
        self,
        *,
        control_snapshot: OperatorControlSnapshot,
        presentation: object,
        mission_id: str,
        target: object,
    ) -> OperatorCommandCapability:
        """Bind one current task-only view to store-owned operator state.

        The capability is process-local and proof-neutral.  It does not
        authenticate an external principal or grant writer authority.
        """

        with self._connection(read_only=True) as connection:
            self._reject_card11_ordinary_access(
                connection,
                operation="operator command capabilities",
            )

        from .operator_views import (
            ProofStatusBinding,
            RHProofStatus,
            TaskPresentationPacket,
            ViewKind,
            build_task_presentation_from_control_snapshot,
        )
        from .workspace_commands import (
            AlertClass,
            CommandClass,
            CommandKind,
            CommandTarget,
            OpenHold,
            OperatorStateSnapshot,
        )

        if type(control_snapshot) is not OperatorControlSnapshot:
            raise TypeError(
                "operator capability requires an exact store-issued control snapshot"
            )
        control_snapshot.verify_issued()
        if type(presentation) is not TaskPresentationPacket:
            raise TypeError(
                "operator capability requires an exact task presentation packet"
            )
        if type(target) is not CommandTarget:
            raise TypeError("operator capability target must be a typed CommandTarget")
        _require_text(mission_id, "operator capability mission_id")
        if (
            len(presentation.views) != 2
            or presentation.views[0].kind is not ViewKind.NOW
            or presentation.views[1].kind is not ViewKind.ATTENTION
            or presentation.views[0].generated_at
            != presentation.views[1].generated_at
            or any(view.freshness != "current" for view in presentation.views)
            or any(
                view.source_revisions != presentation.views[0].source_revisions
                for view in presentation.views
            )
        ):
            raise ValueError(
                "operator capability requires the exact current first-screen packet"
            )
        proof_mapping = presentation.views[0].payload.get("proof_status")
        if not isinstance(proof_mapping, Mapping):
            raise ValueError("operator capability packet lacks proof status")
        rebuilt = build_task_presentation_from_control_snapshot(
            snapshot=control_snapshot,
            source_revisions=presentation.views[0].source_revisions,
            generated_at=presentation.views[0].generated_at,
            proof_status=ProofStatusBinding(
                RHProofStatus(str(proof_mapping.get("status_literal", ""))),
                str(proof_mapping.get("canonical_authority_digest", "")),
                str(proof_mapping.get("canonical_source_id", "")),
            ),
        )
        if rebuilt.digest_sha256 != presentation.digest_sha256:
            raise ValueError(
                "operator capability packet is not the exact persisted-state presentation"
            )

        with self._connection(read_only=True) as connection:
            connection.execute("BEGIN")
            try:
                metadata = self._metadata(connection)
                writer_high_water = int(
                    connection.execute(
                        "SELECT COALESCE(MAX(epoch), 0) FROM writer_epoch"
                    ).fetchone()[0]
                )
                if (
                    str(metadata["project_id"]) != control_snapshot.project_id
                    or str(metadata["root_identity"]) != self.paths.root_identity
                    or int(metadata["current_project_commit"])
                    != control_snapshot.project_commit
                    or str(metadata["current_root_digest"])
                    != control_snapshot.root_digest
                    or str(metadata["canonical_authority_digest"])
                    != control_snapshot.canonical_authority_digest
                    or (
                        int(metadata["current_writer_epoch"])
                        if metadata["current_writer_epoch"] is not None
                        else None
                    )
                    != control_snapshot.current_writer_epoch
                    or writer_high_water
                    != control_snapshot.writer_epoch_high_watermark
                ):
                    raise StaleCommandError(
                        "operator control snapshot is stale or belongs to another workspace"
                    )
                if control_snapshot.current_writer_epoch is None:
                    raise StaleWriterError(
                        "operator command capability requires an active writer epoch"
                    )

                mission_bundle, mission_snapshot_digest = (
                    _load_current_mission_bundle_snapshot(
                        connection,
                        project_id=self.project_id,
                    )
                )
                document = mission_bundle.document
                if document.get("project_id") != self.project_id:
                    raise WorkspaceIntegrityError(
                        "Mission snapshot project identity differs from the workspace"
                    )
                matching_missions = [
                    item
                    for item in document.get("missions", ())
                    if item.get("mission_id") == mission_id
                ]
                if len(matching_missions) != 1:
                    raise StaleCommandError(
                        "operator capability Mission is absent or ambiguous"
                    )
                mission = matching_missions[0]
                if mission.get("project_id") != self.project_id:
                    raise WorkspaceIntegrityError(
                        "operator capability Mission project binding is invalid"
                    )
                matching_authorizations = [
                    item
                    for item in document.get("authorizations", ())
                    if item.get("authorization_id")
                    == mission.get("authorization_id")
                ]
                if len(matching_authorizations) != 1:
                    raise WorkspaceIntegrityError(
                        "operator capability Mission authorization is absent or ambiguous"
                    )
                current_authorization = matching_authorizations[0]
                if current_authorization.get("project_id") != self.project_id:
                    raise WorkspaceIntegrityError(
                        "operator capability authorization project binding is invalid"
                    )
                authorization_floor = current_authorization.get("control_revision")
                mission_control = mission.get("control_revision")
                if (
                    isinstance(authorization_floor, bool)
                    or not isinstance(authorization_floor, int)
                    or isinstance(mission_control, bool)
                    or not isinstance(mission_control, int)
                    or authorization_floor > mission_control
                ):
                    raise WorkspaceIntegrityError(
                        "operator capability authorization floor exceeds the Mission head"
                    )

                targets: list[CommandTarget] = [
                    CommandTarget(
                        "project",
                        self.project_id,
                        max(1, int(metadata["current_project_commit"])),
                    )
                ]
                for collection, kind, identity_key in (
                    ("missions", "mission", "mission_id"),
                    ("branches", "branch", "branch_id"),
                    ("strategies", "strategy", "strategy_id"),
                    ("sessions", "session", "session_id"),
                ):
                    for record in document.get(collection, ()):
                        targets.append(
                            CommandTarget(
                                kind,
                                str(record[identity_key]),
                                int(record["revision"]),
                            )
                        )
                alerts_by_id = {
                    str(item["alert_id"]): item for item in control_snapshot.alerts
                }
                targets.extend(
                    CommandTarget("alert", alert_id, 1)
                    for alert_id in alerts_by_id
                )
                targets.extend(
                    CommandTarget("hold", str(item["hold_id"]), 1)
                    for item in control_snapshot.holds
                )
                if target not in targets:
                    raise StaleCommandError(
                        "operator capability target is not current persisted state"
                    )

                open_holds: list[OpenHold] = []
                for hold in control_snapshot.holds:
                    if hold["lifecycle"] != "open" or bool(hold["resolved"]):
                        continue
                    alert_id = str(hold["alert_id"])
                    alert = alerts_by_id.get(alert_id)
                    if alert is None:
                        raise WorkspaceIntegrityError(
                            "operator hold references an absent alert"
                        )
                    summary = alert["summary"]
                    closure_digest = summary.get("closure_digest")
                    if not isinstance(closure_digest, str):
                        raise WorkspaceIntegrityError(
                            "blocking operator hold lacks its closure digest"
                        )
                    open_holds.append(
                        OpenHold(
                            hold_id=str(hold["hold_id"]),
                            alert_id=alert_id,
                            alert_class=AlertClass(str(alert["severity"])),
                            target=CommandTarget(
                                "hold", str(hold["hold_id"]), 1
                            ),
                            scope=tuple(str(item) for item in hold["exact_scope"]),
                            closure_digest=closure_digest,
                        )
                    )

                sequence = int(
                    connection.execute(
                        "SELECT COALESCE(MAX(sequence_no), 0) FROM transition_journal"
                    ).fetchone()[0]
                )
                restrictive_kinds = {
                    kind.value
                    for kind in CommandKind
                    if kind.command_class is CommandClass.RESTRICTIVE
                }
                restrictive_sequence = max(
                    (
                        int(row["sequence_no"])
                        for row in connection.execute(
                            "SELECT sequence_no, command_kind FROM transition_journal"
                        )
                        if str(row["command_kind"]) in restrictive_kinds
                    ),
                    default=None,
                )
            finally:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")

        state = OperatorStateSnapshot(
            project_id=self.project_id,
            writer_epoch=control_snapshot.current_writer_epoch,
            project_commit=control_snapshot.project_commit,
            root_digest=control_snapshot.root_digest,
            canonical_authority_digest=control_snapshot.canonical_authority_digest,
            mission_id=str(mission["mission_id"]),
            mission_revision=int(mission["revision"]),
            authorization_revision=int(
                current_authorization["authorization_revision"]
            ),
            control_revision=int(mission["control_revision"]),
            current_views=(presentation.digest_sha256,),
            current_targets=tuple(targets),
            open_holds=tuple(open_holds),
            current_authorization=deep_thaw(current_authorization),
            restrictive_fence_sequence=restrictive_sequence,
            next_command_sequence=sequence + 1,
        )
        return _issue_operator_command_capability(
            root_identity=self.paths.root_identity,
            state=state,
            control_snapshot_digest=control_snapshot.digest_sha256,
            source_view_digest=presentation.digest_sha256,
            source_view_kind="task_presentation",
            mission_snapshot_digest=mission_snapshot_digest,
            requested_target=target,
        )

    def _load_verified_closure_bundle_from_connection(
        self,
        connection: sqlite3.Connection,
        *,
        cas: EvidenceCAS,
        closure_id: str,
        metadata: sqlite3.Row,
    ) -> VerifiedEvidenceClosureBundle:
        closure_row = connection.execute(
            "SELECT root_kind, root_digest, members_json, contract_json "
            "FROM closure_manifest WHERE closure_id = ?",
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
            raise WorkspaceIntegrityError("committed Evidence closure binding is inconsistent")
        persisted_members = loads_strict_json(str(closure_row["members_json"]))
        expected_members = [member.to_payload() for member in manifest.members]
        if canonical_json_bytes(persisted_members) != canonical_json_bytes(expected_members):
            raise WorkspaceIntegrityError("committed Evidence closure members diverge")
        if (
            canonical_payload(manifest.canonical_pre_state).sha256
            != str(metadata["canonical_authority_digest"])
        ):
            raise WorkspaceIntegrityError("Evidence closure canonical pre-state is stale")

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
                raise WorkspaceIntegrityError("committed visible Evidence revision is absent")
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
                raise WorkspaceIntegrityError("Evidence closure lacks required custody metadata")
            for provenance_id in provenance_ids:
                row = connection.execute(
                    "SELECT 1 FROM provenance_event WHERE provenance_id = ? "
                    "AND evidence_id = ? AND evidence_revision = ?",
                    (provenance_id, evidence_member.member_id, evidence_member.revision),
                ).fetchone()
                if row is None:
                    raise WorkspaceIntegrityError("committed provenance does not match closure")
            for disclosure_id in disclosure_ids:
                row = connection.execute(
                    "SELECT 1 FROM independence_disclosure WHERE disclosure_id = ? "
                    "AND evidence_id = ? AND evidence_revision = ?",
                    (disclosure_id, evidence_member.member_id, evidence_member.revision),
                ).fetchone()
                if row is None:
                    raise WorkspaceIntegrityError(
                        "committed independence disclosure does not match closure"
                    )

        deletion_directives: list[DeletionDirective] = []
        for row in connection.execute(
            "SELECT directive_id, authorization_json, exact_scope_json, lifecycle "
            "FROM deletion_directive ORDER BY directive_id"
        ):
            authorization = loads_strict_json_object(str(row["authorization_json"]))
            scope = loads_strict_json_object(str(row["exact_scope_json"]))
            try:
                deletion_directives.append(
                    DeletionDirective(
                        directive_id=str(row["directive_id"]),
                        authorization_sha256=str(
                            authorization["authorization_sha256"]
                        ),
                        reason=str(scope["reason"]),
                        blob_sha256s=tuple(str(item) for item in scope["blob_sha256s"]),
                        evidence_references=tuple(
                            (str(item[0]), int(item[1]))
                            for item in scope["evidence_references"]
                        ),
                        lifecycle=str(row["lifecycle"]),
                    )
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise WorkspaceIntegrityError(
                    "committed deletion directive is not an exact typed record"
                ) from exc
        tombstones: list[EvidenceTombstone] = []
        for row in connection.execute(
            "SELECT tombstone_id, evidence_id, evidence_revision, directive_id, "
            "reason_json FROM evidence_tombstone ORDER BY tombstone_id"
        ):
            reason = loads_strict_json_object(str(row["reason_json"]))
            try:
                tombstones.append(
                    EvidenceTombstone(
                        tombstone_id=str(row["tombstone_id"]),
                        evidence_id=str(row["evidence_id"]),
                        evidence_revision=int(row["evidence_revision"]),
                        directive_id=str(row["directive_id"]),
                        reason_sha256=str(reason["reason_sha256"]),
                    )
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise WorkspaceIntegrityError(
                    "committed Evidence tombstone is not an exact typed record"
                ) from exc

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
            raise WorkspaceIntegrityError("Evidence CAS is not bound to this workspace root")
        closure_id = _require_text(closure_id, "closure_id")
        with self._connection(read_only=True) as connection:
            self._reject_card11_ordinary_access(
                connection,
                operation="ordinary Evidence closure reads",
            )
            return self._load_verified_closure_bundle_from_connection(
                connection,
                cas=cas,
                closure_id=closure_id,
                metadata=self._metadata(connection),
            )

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
            raise WorkspaceIntegrityError("Evidence CAS is not bound to this workspace root")
        _require_text(closure_id, "closure_id")
        _require_text(evidence_id, "evidence_id")
        _require_text(role, "role")
        if evidence_revision < 1 or ordinal < 0:
            raise ValueError("Evidence revision must be positive and ordinal nonnegative")

        with self._connection(read_only=True) as connection:
            self._reject_card11_ordinary_access(
                connection,
                operation="ordinary Evidence reads",
            )
            metadata = self._metadata(connection)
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
                raise WorkspaceIntegrityError("closure does not bind the committed Evidence revision")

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
                raise WorkspaceIntegrityError("Evidence blob role is outside the frozen closure")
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
            raise WorkspaceIntegrityError("Evidence CAS is not bound to this workspace root")
        with self._connection(read_only=True) as connection:
            self._reject_card11_ordinary_access(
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
            raise StaleCommandError("Evidence orphan observation is stale or fabricated")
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
        _allow_sealed_delete: bool = False,
    ) -> WorkspaceIntegrityReport:
        """Verify the live store or one caller-owned immutable SQLite snapshot.

        The private override exists so online-backup reporting can be derived
        entirely from the copied image.  It never exposes a mutation route and
        does not relax the project, root, schema, or authority bindings.
        """

        try:
            connection_context = (
                self._connection(read_only=True)
                if _connection_override is None
                else nullcontext(_connection_override)
            )
            with connection_context as connection:
                schema = verify_schema(
                    connection,
                    allow_sealed_delete=_allow_sealed_delete,
                )
                metadata = self._metadata(connection)
                if str(metadata["project_id"]) != self.project_id:
                    raise WorkspaceIntegrityError("workspace project identity changed")
                if str(metadata["root_identity"]) != self.paths.root_identity:
                    raise WorkspaceIntegrityError("workspace root identity changed")
                authority_json = str(metadata["canonical_authority_json"])
                loads_strict_json_object(authority_json)
                if _digest(authority_json.encode("utf-8")) != metadata["canonical_authority_digest"]:
                    raise WorkspaceIntegrityError("canonical authority binding digest mismatch")
                if metadata["application_version"] != APPLICATION_VERSION:
                    raise WorkspaceIntegrityError("workspace application version mismatch")
                if int(metadata["schema_version"]) != SCHEMA_VERSION:
                    raise WorkspaceIntegrityError("workspace metadata schema version mismatch")

                operating_mode = str(metadata["operating_mode"])
                root_digest_version = int(metadata["root_digest_version"])
                if (
                    operating_mode == "inactive_foundation"
                    and root_digest_version != 1
                ) or (
                    operating_mode == "pre_cutover_observer"
                    and root_digest_version != 2
                ) or (
                    operating_mode == "card13_nonsecret_qualification"
                    and root_digest_version != 3
                ) or operating_mode not in {
                    "inactive_foundation",
                    "pre_cutover_observer",
                    "card13_nonsecret_qualification",
                }:
                    raise WorkspaceIntegrityError(
                        "workspace operating mode and root-digest version disagree"
                    )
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
                    if _row_digest(
                        "card11_capability_consumption", values
                    ) != str(row["row_digest"]):
                        raise WorkspaceIntegrityError(
                            "Card11 capability-consumption integrity mismatch"
                        )
                    activation_operations.add(str(row["operation_id"]))
                if operating_mode == "inactive_foundation":
                    if activation_records or capability_rows:
                        raise WorkspaceIntegrityError(
                            "inactive foundation contains Card11 lifecycle state"
                        )
                elif operating_mode == "pre_cutover_observer":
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
                else:
                    if activation_records or capability_rows:
                        raise WorkspaceIntegrityError(
                            "Card13 nonsecret workspace contains Card11 lifecycle state"
                        )
                    binding = _card13_nonsecret_qualification_binding(
                        connection,
                        metadata=metadata,
                    )
                    if (
                        int(metadata["current_writer_epoch"] or 0)
                        != int(binding["writer_epoch"])
                        or str(metadata["lifecycle"]) != "active"
                    ):
                        raise WorkspaceIntegrityError(
                            "Card13 nonsecret writer is not the exact active genesis writer"
                        )
                    forbidden_card11_rows = sum(
                        int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                        for table in (
                            "card11_activation_binding",
                            "card11_campaign_observation",
                        )
                    )
                    if forbidden_card11_rows:
                        raise WorkspaceIntegrityError(
                            "Card13 nonsecret workspace contains Card11 observation state"
                        )

                current_epoch = metadata["current_writer_epoch"]
                active_rows = tuple(
                    connection.execute(
                        "SELECT epoch, owner FROM writer_epoch WHERE lifecycle = 'active'"
                    )
                )
                if current_epoch is None and active_rows:
                    raise WorkspaceIntegrityError("active writer exists without metadata binding")
                if current_epoch is not None:
                    if len(active_rows) != 1 or int(active_rows[0]["epoch"]) != int(current_epoch):
                        raise WorkspaceIntegrityError("current writer epoch is not uniquely active")
                previous_epoch: int | None = None
                for expected_epoch, row in enumerate(
                    connection.execute(
                        "SELECT * FROM writer_epoch ORDER BY epoch"
                    ),
                    start=1,
                ):
                    epoch = int(row["epoch"])
                    predecessor_epoch = (
                        int(row["predecessor_epoch"])
                        if row["predecessor_epoch"] is not None
                        else None
                    )
                    if epoch != expected_epoch or predecessor_epoch != previous_epoch:
                        raise WorkspaceIntegrityError("writer epoch chain is not contiguous")
                    writer_values = {
                        column: row[column] for column in _WRITER_DIGEST_COLUMNS
                    }
                    if _writer_digest(writer_values) != row["row_digest"]:
                        raise WorkspaceIntegrityError("writer epoch row digest mismatch")
                    if row["takeover_evidence_json"] is not None:
                        loads_strict_json_object(str(row["takeover_evidence_json"]))
                    previous_epoch = epoch

                # Card13 control history is its own monotone domain chain and
                # must remain bound to the canonical command/project history.
                card13_heads = _card13_lifecycle_heads(connection)
                if operating_mode == "card13_nonsecret_qualification":
                    if len(card13_heads) > 1:
                        raise WorkspaceIntegrityError(
                            "Card13 nonsecret mode contains more than one lifecycle operation"
                        )
                    for head in card13_heads:
                        if (
                            head["operation_id"] != binding["operation_id"]
                            or head["authorization_digest"]
                            != binding["authorization_digest"]
                            or not set(
                                head["snapshot"].get("allowed_arm_keys", ())
                            ).issubset(binding["arm_keys"])
                        ):
                            raise WorkspaceIntegrityError(
                                "Card13 lifecycle head differs from its qualification genesis"
                            )
                elif card13_heads:
                    raise WorkspaceIntegrityError(
                        "Card13 lifecycle state exists outside its dedicated qualification mode"
                    )

                from .mission_model import validate_mission_bundle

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
                    validated_snapshot = validate_mission_bundle(bundle_document)
                    if (
                        not validated_snapshot.ok
                        or validated_snapshot.value is None
                        or validated_snapshot.value.digest_sha256
                        != str(row["bundle_digest"])
                    ):
                        raise WorkspaceIntegrityError(
                            "Mission snapshot is not a validated MissionBundle"
                        )
                    snapshot_values = {
                        column: row[column]
                        for column in _MISSION_SNAPSHOT_DIGEST_COLUMNS
                    }
                    if _row_digest(
                        "mission_bundle_snapshot", snapshot_values
                    ) != str(row["row_digest"]):
                        raise WorkspaceIntegrityError(
                            "Mission snapshot full-row digest mismatch"
                        )
                    if str(row["project_id"]) != self.project_id:
                        raise WorkspaceIntegrityError(
                            "Mission snapshot belongs to another project"
                        )
                current_reservations = _stored_reservation_state_projection(connection)
                if mission_snapshots:
                    current_document = loads_strict_json_object(
                        str(mission_snapshots[-1]["bundle_json"])
                    )
                    expected_reservations = _mission_reservation_state_projection(
                        current_document
                    )
                    if canonical_payload(
                        current_reservations
                    ).sha256 != canonical_payload(expected_reservations).sha256:
                        raise WorkspaceIntegrityError(
                            "durable Reservations do not match the current Mission snapshot"
                        )
                elif current_reservations:
                    raise WorkspaceIntegrityError(
                        "durable Reservations exist without a Mission snapshot"
                    )

                revision_count = 0
                for kind, (revision_table, head_table) in _REVISION_TABLES.items():
                    rows = tuple(
                        connection.execute(
                            f"SELECT * FROM {revision_table} ORDER BY object_id, revision"
                        )
                    )
                    revision_count += len(rows)
                    previous_by_object: dict[str, int | None] = {}
                    for row in rows:
                        if _digest(str(row["payload_json"]).encode("utf-8")) != row["payload_digest"]:
                            raise WorkspaceIntegrityError(
                                f"{kind.value} revision payload digest mismatch"
                            )
                        loads_strict_json_object(str(row["payload_json"]))
                        loads_strict_json_object(str(row["authorization_json"]))
                        loads_strict_json_object(str(row["terminal_history_json"]))
                        revision_values = {
                            column: row[column] for column in _REVISION_DIGEST_COLUMNS
                        }
                        if _row_digest(revision_table, revision_values) != row["row_digest"]:
                            raise WorkspaceIntegrityError(
                                f"{kind.value} revision full-row digest mismatch"
                            )
                        object_id = str(row["object_id"])
                        expected_predecessor = previous_by_object.get(object_id)
                        if row["predecessor_revision"] != expected_predecessor:
                            raise WorkspaceIntegrityError(
                                f"{kind.value} revision predecessor chain mismatch"
                            )
                        expected_revision = 1 if expected_predecessor is None else expected_predecessor + 1
                        if int(row["revision"]) != expected_revision:
                            raise WorkspaceIntegrityError(
                                f"{kind.value} revision sequence is not contiguous"
                            )
                        previous_by_object[object_id] = int(row["revision"])
                    for row in connection.execute(
                        f"SELECT h.object_id, h.revision, h.payload_digest, r.payload_digest AS actual "
                        f"FROM {head_table} h JOIN {revision_table} r "
                        "ON r.object_id = h.object_id AND r.revision = h.revision"
                    ):
                        if row["payload_digest"] != row["actual"]:
                            raise WorkspaceIntegrityError(f"{kind.value} head digest mismatch")

                expected_root = self._head_root_digest(
                    connection,
                    canonical_authority_digest=str(metadata["canonical_authority_digest"]),
                )
                if expected_root != metadata["current_root_digest"]:
                    raise WorkspaceIntegrityError("current head root digest mismatch")
                commit = connection.execute(
                    "SELECT * FROM project_commit WHERE commit_no = ?",
                    (metadata["current_project_commit"],),
                ).fetchone()
                if commit is None or commit["root_digest"] != expected_root:
                    raise WorkspaceIntegrityError("current project commit is missing or mismatched")

                predecessor: str | None = None
                journal_count = 0
                evidence_replayed: dict[str, tuple[int, str]] = {}
                for row in connection.execute(
                    "SELECT * FROM transition_journal ORDER BY sequence_no"
                ):
                    journal_count += 1
                    if int(row["sequence_no"]) != journal_count:
                        raise WorkspaceIntegrityError("transition journal sequence is not contiguous")
                    if row["predecessor_digest"] != predecessor:
                        raise WorkspaceIntegrityError("transition journal predecessor mismatch")
                    changed = list(loads_strict_json_object("{\"items\":" + row["changed_heads_json"] + "}")["items"])
                    auxiliary_json = str(row["auxiliary_writes_json"])
                    if _digest(auxiliary_json.encode("utf-8")) != row["auxiliary_writes_digest"]:
                        raise WorkspaceIntegrityError("transition auxiliary-write digest mismatch")
                    auxiliary_references = list(
                        loads_strict_json_object("{\"items\":" + auxiliary_json + "}")["items"]
                    )
                    for reference in auxiliary_references:
                        table = AuxiliaryTable(str(reference["table"]))
                        spec = _AUXILIARY_SPECS[table]
                        primary_key = reference["primary_key"]
                        columns_sql = ", ".join(spec.columns)
                        if table is AuxiliaryTable.RESERVATION:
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
                                    primary_key[column]
                                    for column in spec.primary_key
                                ),
                            ).fetchone()
                        if stored is None:
                            raise WorkspaceIntegrityError("journaled auxiliary row is missing")
                        actual_row_digest = _digest(
                            canonical_json_bytes(
                                {
                                    "table": table.value,
                                    "values": {
                                        column: stored[column] for column in spec.columns
                                    },
                                }
                            )
                        )
                        if actual_row_digest != reference["row_digest"]:
                            raise WorkspaceIntegrityError(
                                "journaled auxiliary row digest mismatch"
                            )
                    advances_json = str(row["evidence_head_advances_json"])
                    if _digest(advances_json.encode("utf-8")) != row[
                        "evidence_head_advances_digest"
                    ]:
                        raise WorkspaceIntegrityError("Evidence-head advancement digest mismatch")
                    advances = list(
                        loads_strict_json_object(
                            "{\"items\":" + advances_json + "}"
                        )["items"]
                    )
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
                        if target_row is None or str(target_row["payload_digest"]) != target[1]:
                            raise WorkspaceIntegrityError(
                                "Evidence-head target revision is missing or mismatched"
                            )
                        evidence_replayed[evidence_id] = target
                    authorization_digest = _digest(str(row["authorization_json"]).encode("utf-8"))
                    body = {
                        "sequence_no": int(row["sequence_no"]),
                        "project_id": str(row["project_id"]),
                        "project_commit_no": int(row["project_commit_no"]),
                        "command_id": str(row["command_id"]),
                        "command_kind": str(row["command_kind"]),
                        "request_digest": str(row["request_digest"]),
                        "actor": str(row["actor"]),
                        "writer_epoch": int(row["writer_epoch"]),
                        "changed_heads": changed,
                        "auxiliary_writes_digest": str(row["auxiliary_writes_digest"]),
                        "evidence_head_advances_digest": str(
                            row["evidence_head_advances_digest"]
                        ),
                        "authorization_digest": authorization_digest,
                        "canonical_effect": str(row["canonical_effect"]),
                        "predecessor_digest": predecessor,
                        "created_at": str(row["created_at"]),
                    }
                    actual = _digest(canonical_json_bytes(body))
                    if actual != row["digest_sha256"]:
                        raise WorkspaceIntegrityError("transition journal digest mismatch")
                    predecessor = actual
                if predecessor != metadata["transition_head_digest"]:
                    raise WorkspaceIntegrityError("transition head does not match the journal")
                if commit["transition_head_digest"] != predecessor:
                    raise WorkspaceIntegrityError("current commit transition binding mismatch")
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
                for row in connection.execute("SELECT * FROM command_result"):
                    command_count += 1
                    if _digest(str(row["result_json"]).encode("utf-8")) != row["result_digest"]:
                        raise WorkspaceIntegrityError("command replay result digest mismatch")
                    journal = connection.execute(
                        "SELECT request_digest, writer_epoch, project_commit_no FROM transition_journal "
                        "WHERE command_id = ?",
                        (row["command_id"],),
                    ).fetchone()
                    if journal is None or (
                        journal["request_digest"] != row["request_digest"]
                        or int(journal["writer_epoch"]) != int(row["writer_epoch"])
                        or int(journal["project_commit_no"]) != int(row["project_commit_no"])
                    ):
                        raise WorkspaceIntegrityError("command result is not bound to its transition")
                    result_object = loads_strict_json_object(str(row["result_json"]))
                    bound_commit = connection.execute(
                        "SELECT root_digest, transition_head_digest, command_id "
                        "FROM project_commit WHERE commit_no = ?",
                        (row["project_commit_no"],),
                    ).fetchone()
                    if bound_commit is None or (
                        result_object.get("project_commit") != int(row["project_commit_no"])
                        or result_object.get("root_digest") != bound_commit["root_digest"]
                        or result_object.get("transition_digest")
                        != bound_commit["transition_head_digest"]
                        or bound_commit["command_id"] != row["command_id"]
                    ):
                        raise WorkspaceIntegrityError(
                            "command result does not match its historical project commit"
                        )

                commits = tuple(
                    connection.execute("SELECT * FROM project_commit ORDER BY commit_no")
                )
                current_commit_no = int(metadata["current_project_commit"])
                if len(commits) != current_commit_no + 1:
                    raise WorkspaceIntegrityError("project commit history is not contiguous")
                for expected_no, historical_commit in enumerate(commits):
                    if int(historical_commit["commit_no"]) != expected_no:
                        raise WorkspaceIntegrityError("project commit numbering has a gap")
                    if (
                        historical_commit["project_id"] != self.project_id
                        or historical_commit["canonical_authority_digest"]
                        != metadata["canonical_authority_digest"]
                    ):
                        raise WorkspaceIntegrityError("project commit authority binding mismatch")
                    if expected_no == 0:
                        if (
                            historical_commit["command_id"] is not None
                            or historical_commit["transition_head_digest"] is not None
                        ):
                            raise WorkspaceIntegrityError("genesis commit is not command-free")
                        continue
                    historical_journal = tuple(
                        connection.execute(
                            "SELECT * FROM transition_journal WHERE project_commit_no = ?",
                            (expected_no,),
                        )
                    )
                    historical_result = tuple(
                        connection.execute(
                            "SELECT * FROM command_result WHERE project_commit_no = ?",
                            (expected_no,),
                        )
                    )
                    if len(historical_journal) != 1 or len(historical_result) != 1:
                        raise WorkspaceIntegrityError(
                            "each historical commit must have exactly one journal and result"
                        )
                    journal_row = historical_journal[0]
                    result_row = historical_result[0]
                    if not (
                        historical_commit["command_id"] == journal_row["command_id"]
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
                if journal_count != current_commit_no or command_count != current_commit_no:
                    raise WorkspaceIntegrityError(
                        "journal/result cardinality does not equal non-genesis commits"
                    )
        except WorkspaceSchemaError as exc:
            raise WorkspaceIntegrityError(str(exc)) from exc

        report = WorkspaceIntegrityReport(
            project_id=self.project_id,
            schema_version=schema.schema_version,
            current_writer_epoch=int(current_epoch) if current_epoch is not None else None,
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

    def _assert_writer(self, connection: sqlite3.Connection, lease: WriterLease) -> None:
        if lease.project_id != self.project_id:
            raise StaleWriterError("writer lease belongs to another project")
        metadata = self._metadata(connection)
        if metadata["current_writer_epoch"] is None or int(metadata["current_writer_epoch"]) != lease.epoch:
            raise StaleWriterError("writer lease has been fenced")
        row = connection.execute(
            "SELECT owner, lifecycle FROM writer_epoch WHERE epoch = ?",
            (lease.epoch,),
        ).fetchone()
        if row is None or row["owner"] != lease.owner or row["lifecycle"] != "active":
            raise StaleWriterError("writer lease is not the active owner")

    def _head_root_digest(
        self,
        connection: sqlite3.Connection,
        *,
        canonical_authority_digest: str,
        overrides: Mapping[tuple[IdentityKind, str], tuple[int, str]] | None = None,
        root_digest_version: int | None = None,
        operating_mode: str | None = None,
    ) -> str:
        heads: dict[tuple[IdentityKind, str], tuple[int, str]] = {}
        for kind, (_, head_table) in _REVISION_TABLES.items():
            for row in connection.execute(
                f"SELECT object_id, revision, payload_digest FROM {head_table}"
            ):
                heads[(kind, str(row["object_id"]))] = (
                    int(row["revision"]),
                    str(row["payload_digest"]),
                )
        heads.update(overrides or {})
        current_mission_snapshot = connection.execute(
            "SELECT project_commit_no, bundle_digest, row_digest "
            "FROM mission_bundle_snapshot ORDER BY project_commit_no DESC LIMIT 1"
        ).fetchone()
        auxiliary_rows: list[dict[str, Any]] = []
        for table, spec in _AUXILIARY_SPECS.items():
            columns_sql = ", ".join(spec.columns)
            order_sql = ", ".join(spec.primary_key)
            for row in connection.execute(
                f"SELECT {columns_sql} FROM {table.value} ORDER BY {order_sql}"
            ):
                auxiliary_rows.append(
                    {
                        "table": table.value,
                        "values": {column: row[column] for column in spec.columns},
                    }
                )
        payload: dict[str, Any] = {
            "project_id": self.project_id,
            "canonical_authority_digest": canonical_authority_digest,
            "mission_bundle_snapshot": (
                {
                    "project_commit_no": int(
                        current_mission_snapshot["project_commit_no"]
                    ),
                    "bundle_digest": str(current_mission_snapshot["bundle_digest"]),
                    "row_digest": str(current_mission_snapshot["row_digest"]),
                }
                if current_mission_snapshot is not None
                else None
            ),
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
        operating_mode = (
            "inactive_foundation" if operating_mode is None else operating_mode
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
        elif root_digest_version == 3:
            if operating_mode != "card13_nonsecret_qualification":
                raise WorkspaceIntegrityError(
                    "Card13 root-digest version belongs only to its nonsecret mode"
                )
            payload.update(
                {
                    "root_digest_version": 3,
                    "operating_mode": operating_mode,
                }
            )
        elif root_digest_version != 1:
            raise WorkspaceIntegrityError("unsupported workspace root digest version")
        return _digest(canonical_json_bytes(payload))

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
        if (
            row["actor"] != actor
            or row["request_digest"] != request_digest
        ):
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
            raise WorkspaceIntegrityError("stored command replay has no journal or commit")
        changed_raw = loads_strict_json_object(
            "{\"items\":" + str(journal["changed_heads_json"]) + "}"
        )["items"]
        changed = tuple(
            RevisionRef(TypedWorkspaceId.parse(str(item).rsplit("@", 1)[0]), int(str(item).rsplit("@", 1)[1]))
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
    def _stored_revision(object_id: TypedWorkspaceId, row: sqlite3.Row) -> StoredRevision:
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
