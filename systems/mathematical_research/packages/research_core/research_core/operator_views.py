"""Typed, deterministic, read-only views for the inactive research workspace."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable, Mapping, Sequence

from .json_support import canonical_json_bytes
from .research_model import deep_freeze, deep_thaw
from .workspace_commands import AlertBundle, AlertClass, safe_alert_presentation


_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._:-]{2,159}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _id(value: str, label: str) -> None:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ValueError(f"{label} must be a stable typed identifier")


def _digest(value: str, label: str) -> None:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise ValueError(f"{label} must be a lowercase SHA-256 digest")


class ViewKind(str, Enum):
    NOW = "now"
    ATTENTION = "attention"
    DIGEST = "digest"
    CLOSEOUT = "closeout"
    DRILLDOWN = "drilldown"


@dataclass(frozen=True, slots=True)
class SourceRevisionBinding:
    project_id: str
    project_commit: int
    writer_epoch: int
    root_digest: str
    canonical_authority_digest: str

    def __post_init__(self) -> None:
        _id(self.project_id, "project_id")
        if self.project_commit < 0 or self.writer_epoch < 1:
            raise ValueError("source project commit/writer epoch is invalid")
        _digest(self.root_digest, "root_digest")
        _digest(self.canonical_authority_digest, "canonical_authority_digest")

    def to_mapping(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "project_commit": self.project_commit,
            "writer_epoch": self.writer_epoch,
            "root_digest": self.root_digest,
            "canonical_authority_digest": self.canonical_authority_digest,
        }


class RHProofStatus(str, Enum):
    """Literal status surface supported by this inactive build."""

    INCOMPLETE = "rh_proof_incomplete"


@dataclass(frozen=True, slots=True)
class ProofStatusBinding:
    status_literal: RHProofStatus
    canonical_authority_digest: str
    canonical_source_id: str = "canonical:research_state"

    def __post_init__(self) -> None:
        if not isinstance(self.status_literal, RHProofStatus):
            raise TypeError("proof status must be the closed literal enum")
        _digest(self.canonical_authority_digest, "proof status canonical digest")
        if self.canonical_source_id != "canonical:research_state":
            raise ValueError("proof status must bind the canonical research-state source")


class SafeRecordKind(str, Enum):
    MISSION = "mission"
    QUESTION = "question"
    CHANGE = "change"
    CHECKPOINT = "checkpoint"
    CANDIDATE = "candidate"
    ATTEMPT = "attempt"
    SESSION = "session"
    SESSION_SETTLEMENT = "session_settlement"
    BRANCH = "branch"
    STRATEGY = "strategy"
    EVIDENCE = "evidence"
    RECOVERY = "recovery"


class SafeRecordStatus(str, Enum):
    ACTIVE = "active"
    OPEN = "open"
    CURRENT = "current"
    CHANGED = "changed"
    SETTLED = "settled"
    SURVIVED = "survived"
    FALSIFIED = "falsified"
    DORMANT = "dormant"
    NO_INFERENCE = "no_inference"
    RETAINED = "retained"
    HELD = "held"
    CLOSED = "closed"
    PENDING = "pending"


@dataclass(frozen=True, slots=True)
class SafeViewRecord:
    """Allowlisted metadata only: identity, class, state, and source digest."""

    record_id: str
    record_kind: SafeRecordKind
    status: SafeRecordStatus
    source_digest: str

    def __post_init__(self) -> None:
        _id(self.record_id, "record_id")
        if not isinstance(self.record_kind, SafeRecordKind):
            raise TypeError("record_kind must be SafeRecordKind")
        if not isinstance(self.status, SafeRecordStatus):
            raise TypeError("status must be SafeRecordStatus")
        _digest(self.source_digest, "source_digest")

    def to_mapping(self) -> dict[str, str]:
        return {
            "record_id": self.record_id,
            "record_kind": self.record_kind.value,
            "status": self.status.value,
            "source_digest": self.source_digest,
        }


class SessionFunction(str, Enum):
    GENERATE = "generate"
    DERIVE = "derive"
    ATTACK = "attack"
    AUDIT = "audit"
    SYNTHESIZE = "synthesize"


class ResourceKind(str, Enum):
    TOKENS = "tokens"
    WALL_SECONDS = "wall_seconds"
    ATTEMPTS = "attempts"
    SESSIONS = "sessions"
    BYTES = "bytes"


@dataclass(frozen=True, slots=True)
class ResourceSummary:
    values: tuple[tuple[ResourceKind, float], ...]

    def __post_init__(self) -> None:
        seen: set[ResourceKind] = set()
        for kind, amount in self.values:
            if not isinstance(kind, ResourceKind):
                raise TypeError("resource key must be ResourceKind")
            if kind in seen:
                raise ValueError("resource values cannot contain duplicates")
            if isinstance(amount, bool) or not isinstance(amount, (int, float)) or amount < 0:
                raise ValueError("resource values must be non-negative numbers")
            seen.add(kind)
        object.__setattr__(self, "values", tuple(sorted(self.values, key=lambda item: item[0].value)))

    def to_mapping(self) -> dict[str, float]:
        return {kind.value: amount for kind, amount in self.values}


class RecommendedAction(str, Enum):
    INDEPENDENT_REDERIVATION = "independent_rederivation"
    ATTACK_SMALLEST_FALSIFIER = "attack_smallest_falsifier"
    CONTINUE_BOUNDED_BRANCH = "continue_bounded_branch"
    PAUSE_SUBTREE = "pause_subtree"
    PREPARE_ADMISSION_CASE = "prepare_admission_case"
    DISCUSS_WITH_HUMAN = "discuss_with_human"


class MissionDisposition(str, Enum):
    CLOSED_NO_RESULT = "closed_no_result"
    CLOSED_COMPLETED = "closed_completed"
    CLOSED_SUPERSEDED = "closed_superseded"


_FORBIDDEN_VIEW_KEYS = frozenset(
    {
        "admissiondecision",
        "candidateproofbytes",
        "claimstatus",
        "completionpercentage",
        "estimatedprobabilityofsuccess",
        "percentcomplete",
        "proofbytes",
        "proofprobability",
        "rawbytes",
        "rhprobability",
        "safesummary",
        "secret",
        "tokenvalue",
        "password",
        "publicationstatus",
    }
)


def _normalized_key(value: Any) -> str:
    separated = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(value))
    return "".join(part.casefold() for part in re.findall(r"[A-Za-z0-9]+", separated))


def _reject_unsafe_payload(value: Any, *, path: str = "payload") -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            normalized = _normalized_key(key)
            if any(term in normalized for term in _FORBIDDEN_VIEW_KEYS):
                raise ValueError(f"{path}.{key} is not a permitted research view field")
            if normalized in {"mathematicaleffect", "canonicaleffect", "providereffect"} and item != "none":
                raise ValueError(f"{path}.{key} contradicts proof-neutral view authority")
            _reject_unsafe_payload(item, path=f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _reject_unsafe_payload(item, path=f"{path}[{index}]")


_VIEW_CONSTRUCTION_TOKEN = object()


@dataclass(frozen=True, slots=True)
class OperatorView:
    kind: ViewKind
    source_revisions: SourceRevisionBinding
    generated_at: str
    redaction_class: str
    freshness: str
    payload: Mapping[str, Any]
    authority_class: str = "derived_read_only"
    mathematical_effect: str = "none"
    _construction_token: object | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._construction_token is not _VIEW_CONSTRUCTION_TOKEN:
            raise ValueError("operator views must be constructed by a typed view builder")
        if not isinstance(self.kind, ViewKind):
            raise TypeError("kind must be ViewKind")
        if not isinstance(self.source_revisions, SourceRevisionBinding):
            raise TypeError("source_revisions must be a typed exact binding")
        if self.authority_class != "derived_read_only":
            raise ValueError("operator views are derived read-only values")
        if self.mathematical_effect != "none":
            raise ValueError("operator views cannot have mathematical effect")
        if self.freshness not in {"current", "stale"}:
            raise ValueError("freshness must be current or stale")
        if self.redaction_class not in {"safe", "sensitive_reference_only"}:
            raise ValueError("unsupported redaction class")
        if not self.generated_at.strip():
            raise ValueError("generated_at must be caller supplied")
        _reject_unsafe_payload(self.payload)
        proof_status = self.payload.get("proof_status")
        if self.kind is ViewKind.NOW:
            if not isinstance(proof_status, Mapping) or set(proof_status) != {
                "status_literal",
                "canonical_source_id",
                "canonical_authority_digest",
            }:
                raise ValueError("Now view requires the exact source-bound proof-status record")
            if (
                proof_status["status_literal"] != RHProofStatus.INCOMPLETE.value
                or proof_status["canonical_source_id"] != "canonical:research_state"
                or proof_status["canonical_authority_digest"]
                != self.source_revisions.canonical_authority_digest
            ):
                raise ValueError("Now view proof status is not the supported canonical literal")
        elif proof_status is not None:
            raise ValueError("proof status is confined to the source-bound Now view")
        object.__setattr__(self, "payload", deep_freeze(dict(self.payload)))

    @property
    def digest_sha256(self) -> str:
        return hashlib.sha256(canonical_json_bytes(self.to_mapping(include_digest=False))).hexdigest()

    def to_mapping(self, *, include_digest: bool = True) -> dict[str, Any]:
        value = {
            "kind": self.kind.value,
            "authority_class": self.authority_class,
            "source_revisions": self.source_revisions.to_mapping(),
            "generated_at": self.generated_at,
            "redaction_class": self.redaction_class,
            "freshness": self.freshness,
            "payload": deep_thaw(self.payload),
            "mathematical_effect": self.mathematical_effect,
        }
        if include_digest:
            value["digest_sha256"] = self.digest_sha256
        return value


def _view(kind: ViewKind, payload: Mapping[str, Any], *, source_revisions: SourceRevisionBinding, generated_at: str, redaction_class: str = "safe") -> OperatorView:
    return OperatorView(
        kind=kind,
        source_revisions=source_revisions,
        generated_at=generated_at,
        redaction_class=redaction_class,
        freshness="current",
        payload=payload,
        _construction_token=_VIEW_CONSTRUCTION_TOKEN,
    )


def _record(value: SafeViewRecord | None) -> Mapping[str, str] | None:
    return value.to_mapping() if value is not None else None


def build_now_view(
    *,
    source_revisions: SourceRevisionBinding,
    generated_at: str,
    mission: SafeViewRecord | None,
    current_question: SafeViewRecord | None,
    active_session_functions: Sequence[SessionFunction],
    meaningful_change: SafeViewRecord | None,
    alert_state: AlertClass | None,
    consumption: ResourceSummary,
    ceiling: ResourceSummary,
    checkpoint: SafeViewRecord,
    proof_status: ProofStatusBinding,
) -> OperatorView:
    """Render only typed safe metadata and a canonical-source-bound status literal."""

    if not isinstance(proof_status, ProofStatusBinding):
        raise TypeError("proof status must be a typed source binding")
    if proof_status.canonical_authority_digest != source_revisions.canonical_authority_digest:
        raise ValueError("proof status is not bound to this view's canonical source")
    if any(not isinstance(item, SessionFunction) for item in active_session_functions):
        raise TypeError("session functions must use the closed enum")
    return _view(
        ViewKind.NOW,
        {
            "mission": _record(mission),
            "current_question": _record(current_question),
            "active_session_functions": [item.value for item in active_session_functions],
            "meaningful_change": _record(meaningful_change),
            "alert_state": alert_state.value if alert_state is not None else None,
            "consumption": consumption.to_mapping(),
            "ceiling": ceiling.to_mapping(),
            "checkpoint": checkpoint.to_mapping(),
            "proof_status": {
                "status_literal": proof_status.status_literal.value,
                "canonical_source_id": proof_status.canonical_source_id,
                "canonical_authority_digest": proof_status.canonical_authority_digest,
            },
        },
        source_revisions=source_revisions,
        generated_at=generated_at,
    )


_ATTENTION_ORDER = {AlertClass.A2.value: 0, AlertClass.A1.value: 1, AlertClass.B.value: 2, AlertClass.C.value: 3}


def build_attention_view(*, source_revisions: SourceRevisionBinding, generated_at: str, open_alerts: Iterable[AlertBundle]) -> OperatorView:
    """A2 contamination has precedence, then A1, B, and unbatched C; D is excluded."""

    visible = [item for item in open_alerts if item.event.alert_class is not AlertClass.D]
    packets = [deep_thaw(safe_alert_presentation(item)) for item in visible]
    a2 = [item for item in packets if item["alert_class"] == AlertClass.A2.value]
    for item in packets:
        if item["alert_class"] == AlertClass.A1.value:
            contaminated_by = [
                other["alert_id"]
                for other in a2
                if set(item["scope"]).intersection(other["scope"])
            ]
            if contaminated_by:
                item["blocked_by_a2_alert_ids"] = sorted(contaminated_by)
    ordered = sorted(
        packets,
        key=lambda item: (_ATTENTION_ORDER.get(str(item["alert_class"]), 99), str(item["alert_id"])),
    )
    urgent = [item for item in ordered if item["alert_class"] in {"A2", "A1", "B"}]
    unbatched = [item for item in ordered if item["alert_class"] == "C"]
    return _view(
        ViewKind.ATTENTION,
        {"urgent": urgent, "unbatched": unbatched, "acknowledgement_is_resolution": False},
        source_revisions=source_revisions,
        generated_at=generated_at,
        redaction_class="sensitive_reference_only",
    )


def _typed_records(records: Sequence[SafeViewRecord], *, status: SafeRecordStatus) -> list[Mapping[str, str]]:
    if any(not isinstance(item, SafeViewRecord) or item.status is not status for item in records):
        raise ValueError(f"records must be typed with status {status.value}")
    return [item.to_mapping() for item in records]


def build_digest_view(
    *,
    source_revisions: SourceRevisionBinding,
    generated_at: str,
    survivors: Sequence[SafeViewRecord],
    falsifiers: Sequence[SafeViewRecord],
    dormant: Sequence[SafeViewRecord],
    no_inference: Sequence[SafeViewRecord],
    resources: ResourceSummary,
    recommended_next_action: RecommendedAction,
) -> OperatorView:
    if not isinstance(recommended_next_action, RecommendedAction):
        raise TypeError("digest requires exactly one closed recommended action")
    return _view(
        ViewKind.DIGEST,
        {
            "survivors": _typed_records(survivors, status=SafeRecordStatus.SURVIVED),
            "falsifiers": _typed_records(falsifiers, status=SafeRecordStatus.FALSIFIED),
            "dormant": _typed_records(dormant, status=SafeRecordStatus.DORMANT),
            "no_inference": _typed_records(no_inference, status=SafeRecordStatus.NO_INFERENCE),
            "resources": resources.to_mapping(),
            "recommended_next_actions": [recommended_next_action.value],
        },
        source_revisions=source_revisions,
        generated_at=generated_at,
    )


def build_closeout_view(
    *,
    source_revisions: SourceRevisionBinding,
    generated_at: str,
    mission_disposition: MissionDisposition,
    session_settlements: Sequence[SafeViewRecord],
    retained_candidates: Sequence[SafeViewRecord],
    retained_branches: Sequence[SafeViewRecord],
    unresolved_holds: Sequence[str],
) -> OperatorView:
    if not isinstance(mission_disposition, MissionDisposition):
        raise TypeError("mission disposition must use the closed enum")
    if any(item.record_kind is not SafeRecordKind.SESSION_SETTLEMENT for item in session_settlements):
        raise ValueError("closeout settlements must be typed Session-settlement records")
    if any(item.record_kind is not SafeRecordKind.CANDIDATE for item in retained_candidates):
        raise ValueError("closeout candidates must be typed Candidate records")
    if any(item.record_kind is not SafeRecordKind.BRANCH for item in retained_branches):
        raise ValueError("closeout branches must be typed Branch records")
    for hold_id in unresolved_holds:
        _id(hold_id, "unresolved hold")
    return _view(
        ViewKind.CLOSEOUT,
        {
            "mission_disposition": mission_disposition.value,
            "session_settlements": _typed_records(session_settlements, status=SafeRecordStatus.SETTLED),
            "retained_candidates": _typed_records(retained_candidates, status=SafeRecordStatus.RETAINED),
            "retained_branches": _typed_records(retained_branches, status=SafeRecordStatus.RETAINED),
            "unresolved_holds": list(unresolved_holds),
            "canonical_effect": "none",
            "provider_effect": "none",
            "mathematical_effect": "none",
        },
        source_revisions=source_revisions,
        generated_at=generated_at,
    )


_DRILLDOWN_KINDS = frozenset({"branch_strategy", "candidate_genealogy", "session_attempt", "evidence_independence", "budget_provider", "recovery", "mathematical_audit"})


def build_drilldown_view(
    *,
    source_revisions: SourceRevisionBinding,
    generated_at: str,
    drilldown_kind: str,
    records: Sequence[SafeViewRecord],
) -> OperatorView:
    if drilldown_kind not in _DRILLDOWN_KINDS:
        raise ValueError("unsupported drill-down kind")
    if any(not isinstance(item, SafeViewRecord) for item in records):
        raise TypeError("drill-down records must be typed safe metadata")
    return _view(
        ViewKind.DRILLDOWN,
        {"drilldown_kind": drilldown_kind, "records": [item.to_mapping() for item in records]},
        source_revisions=source_revisions,
        generated_at=generated_at,
    )


def refresh_view_freshness(view: OperatorView, current_source_revisions: SourceRevisionBinding) -> OperatorView:
    fresh = view.source_revisions == current_source_revisions
    return OperatorView(
        kind=view.kind,
        source_revisions=view.source_revisions,
        generated_at=view.generated_at,
        redaction_class=view.redaction_class,
        freshness="current" if fresh else "stale",
        payload=view.payload,
        _construction_token=_VIEW_CONSTRUCTION_TOKEN,
    )


@dataclass(frozen=True, slots=True)
class TaskPresentationPacket:
    views: tuple[OperatorView, ...]
    channel: str = "task_only"
    external_delivery_authorized: bool = False

    def __post_init__(self) -> None:
        if self.channel != "task_only" or self.external_delivery_authorized:
            raise ValueError("external presentation transport is not authorized")
        if any(not isinstance(view, OperatorView) for view in self.views):
            raise TypeError("presentation packet accepts only typed operator views")
        object.__setattr__(self, "views", tuple(self.views))

    @property
    def digest_sha256(self) -> str:
        return hashlib.sha256(canonical_json_bytes([view.to_mapping() for view in self.views])).hexdigest()
