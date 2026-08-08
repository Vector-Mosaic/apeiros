"""Typed, deterministic, read-only views for the inactive research workspace."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable, Mapping, Protocol, Sequence

from .json_support import canonical_json_bytes
from .research_model import deep_freeze, deep_thaw
from .workspace_commands import (
    AlertBundle,
    AlertClass,
    AlertSummaryCode,
    safe_alert_presentation,
)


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
    """Historical Cards-1-to-10 operator vocabulary; preserved unchanged."""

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


class OperatorControlSnapshotSource(Protocol):
    """Narrow read-only boundary implemented by WorkspaceStore's snapshot.

    Keeping this structural avoids importing ``workspace_store`` back into the
    presentation layer.  The adapter below still validates every persisted
    field it consumes before producing a typed view.
    """

    project_id: str
    project_commit: int
    root_digest: str
    canonical_authority_digest: str
    current_writer_epoch: int | None
    writer_epoch_high_watermark: int
    alerts: Sequence[Mapping[str, Any]]
    delivery_intents: Sequence[Mapping[str, Any]]
    acknowledgements: Sequence[Mapping[str, Any]]
    holds: Sequence[Mapping[str, Any]]
    resolutions: Sequence[Mapping[str, Any]]

    def verify_issued(self) -> None: ...


def _attention_from_packets(
    *,
    source_revisions: SourceRevisionBinding,
    generated_at: str,
    packets: Sequence[Mapping[str, Any]],
) -> OperatorView:
    a2 = [item for item in packets if item["alert_class"] == AlertClass.A2.value]
    prepared: list[dict[str, Any]] = []
    for packet in packets:
        item = deep_thaw(packet)
        if item["alert_class"] == AlertClass.A1.value:
            contaminated_by = [
                other["alert_id"]
                for other in a2
                if set(item["scope"]).intersection(other["scope"])
            ]
            if contaminated_by:
                item["blocked_by_a2_alert_ids"] = sorted(contaminated_by)
        prepared.append(item)
    ordered = sorted(
        prepared,
        key=lambda item: (
            _ATTENTION_ORDER.get(str(item["alert_class"]), 99),
            str(item["alert_id"]),
        ),
    )
    urgent = [item for item in ordered if item["alert_class"] in {"A2", "A1", "B"}]
    unbatched = [item for item in ordered if item["alert_class"] == "C"]
    return _view(
        ViewKind.ATTENTION,
        {
            "urgent": urgent,
            "unbatched": unbatched,
            "acknowledgement_is_resolution": False,
        },
        source_revisions=source_revisions,
        generated_at=generated_at,
        redaction_class="sensitive_reference_only",
    )


def build_attention_view(*, source_revisions: SourceRevisionBinding, generated_at: str, open_alerts: Iterable[AlertBundle]) -> OperatorView:
    """A2 contamination has precedence, then A1, B, and unbatched C; D is excluded."""

    visible = [item for item in open_alerts if item.event.alert_class is not AlertClass.D]
    packets = [deep_thaw(safe_alert_presentation(item)) for item in visible]
    return _attention_from_packets(
        source_revisions=source_revisions,
        generated_at=generated_at,
        packets=packets,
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


def _persisted_alert_packets(
    snapshot: OperatorControlSnapshotSource,
) -> tuple[Mapping[str, Any], ...]:
    """Validate and project the persisted alert boundary into safe packets."""

    acknowledgement_counts: dict[str, int] = {}
    acknowledgement_ids: set[str] = set()
    for acknowledgement in snapshot.acknowledgements:
        if not isinstance(acknowledgement, Mapping):
            raise TypeError("persisted alert acknowledgements must be mappings")
        acknowledgement_id = str(acknowledgement.get("acknowledgement_id", ""))
        alert_id = str(acknowledgement.get("alert_id", ""))
        principal_id = str(acknowledgement.get("principal_id", ""))
        request_digest = str(acknowledgement.get("command_request_digest", ""))
        _id(acknowledgement_id, "persisted acknowledgement_id")
        _id(alert_id, "persisted acknowledgement alert_id")
        _id(principal_id, "persisted acknowledgement principal_id")
        _digest(request_digest, "persisted acknowledgement request digest")
        if acknowledgement_id in acknowledgement_ids:
            raise ValueError("persisted acknowledgement identities are duplicated")
        acknowledgement_ids.add(acknowledgement_id)
        acknowledgement_counts[alert_id] = acknowledgement_counts.get(alert_id, 0) + 1

    holds_by_alert: dict[str, Mapping[str, Any]] = {}
    for hold in snapshot.holds:
        if not isinstance(hold, Mapping):
            raise TypeError("persisted holds must be mappings")
        hold_id = str(hold.get("hold_id", ""))
        alert_id = str(hold.get("alert_id", ""))
        _id(hold_id, "persisted hold_id")
        _id(alert_id, "persisted hold alert_id")
        if alert_id in holds_by_alert:
            raise ValueError("persisted snapshot has duplicate holds for one alert")
        lifecycle = hold.get("lifecycle")
        resolved = hold.get("resolved")
        if lifecycle not in {"open", "closed"} or type(resolved) is not bool:
            raise ValueError("persisted hold lifecycle/resolution is not closed and typed")
        exact_scope = hold.get("exact_scope")
        if not isinstance(exact_scope, (list, tuple)) or not exact_scope:
            raise ValueError("persisted hold exact scope must be a nonempty array")
        for value in exact_scope:
            _id(str(value), "persisted hold scope")
        holds_by_alert[alert_id] = hold

    delivery_by_alert: dict[str, Mapping[str, Any]] = {}
    for delivery in snapshot.delivery_intents:
        if not isinstance(delivery, Mapping):
            raise TypeError("persisted delivery intents must be mappings")
        delivery_id = str(delivery.get("delivery_intent_id", ""))
        alert_id = str(delivery.get("alert_id", ""))
        _id(delivery_id, "persisted delivery_intent_id")
        _id(alert_id, "persisted delivery alert_id")
        if alert_id in delivery_by_alert:
            raise ValueError("persisted snapshot has duplicate delivery intents for one alert")
        if delivery.get("transport_kind") != "task_only" or delivery.get("lifecycle") != "inactive":
            raise ValueError("persisted alert delivery is not the inactive task-only route")
        delivery_by_alert[alert_id] = delivery

    resolved_hold_ids: set[str] = set()
    for resolution in snapshot.resolutions:
        if not isinstance(resolution, Mapping):
            raise TypeError("persisted hold resolutions must be mappings")
        resolution_id = str(resolution.get("resolution_id", ""))
        hold_id = str(resolution.get("hold_id", ""))
        _id(resolution_id, "persisted resolution_id")
        _id(hold_id, "persisted resolution hold_id")
        resolved_hold_ids.add(hold_id)
    packets: list[Mapping[str, Any]] = []
    for alert in snapshot.alerts:
        if not isinstance(alert, Mapping):
            raise TypeError("persisted alerts must be mappings")
        alert_id = str(alert.get("alert_id", ""))
        _id(alert_id, "persisted alert_id")
        try:
            alert_class = AlertClass(str(alert.get("severity", "")))
        except ValueError as exc:
            raise ValueError("persisted alert severity is not closed") from exc
        if alert_class is AlertClass.D:
            continue
        if alert.get("proof_neutral") is not True:
            raise ValueError("persisted operator alert is not proof-neutral")
        summary = alert.get("summary")
        if not isinstance(summary, Mapping):
            raise ValueError("persisted alert summary must be an object")
        try:
            summary_code = AlertSummaryCode(str(summary.get("summary_code", "")))
        except ValueError as exc:
            raise ValueError("persisted alert summary code is not closed") from exc
        trigger_digest = str(summary.get("trigger_digest", ""))
        _digest(trigger_digest, "persisted alert trigger_digest")
        closure_value = summary.get("closure_digest")
        closure_digest = None if closure_value is None else str(closure_value)
        if closure_digest is not None:
            _digest(closure_digest, "persisted alert closure_digest")
        scopes = alert.get("scopes")
        if not isinstance(scopes, (list, tuple)) or not scopes:
            raise ValueError("persisted alert scopes must be a nonempty array")
        ordered_scopes: list[tuple[int, str]] = []
        for scope in scopes:
            if not isinstance(scope, Mapping):
                raise TypeError("persisted alert scopes must be mappings")
            ordinal = scope.get("ordinal")
            if isinstance(ordinal, bool) or not isinstance(ordinal, int) or ordinal < 0:
                raise ValueError("persisted alert scope ordinal is invalid")
            scope_id = str(scope.get("scope_id", ""))
            _id(scope_id, "persisted alert scope_id")
            ordered_scopes.append((ordinal, scope_id))
        if len({ordinal for ordinal, _ in ordered_scopes}) != len(ordered_scopes):
            raise ValueError("persisted alert scope ordinals are duplicated")
        scope_values = tuple(value for _, value in sorted(ordered_scopes))

        delivery = delivery_by_alert.get(alert_id)
        if delivery is None:
            raise ValueError("persisted alert is missing its task-only delivery intent")
        hold = holds_by_alert.get(alert_id)
        urgent = alert_class in {AlertClass.A1, AlertClass.A2, AlertClass.B}
        if urgent and hold is None:
            raise ValueError("persisted urgent alert is missing its blocking hold")
        if not urgent and hold is not None:
            raise ValueError("persisted nonblocking alert cannot own a hold")
        if hold is not None:
            hold_scope = tuple(str(value) for value in hold["exact_scope"])
            if tuple(sorted(hold_scope)) != tuple(sorted(scope_values)):
                raise ValueError("persisted alert and hold scopes disagree")
            hold_id = str(hold["hold_id"])
            is_resolved = bool(hold["resolved"]) or hold_id in resolved_hold_ids
            if urgent and is_resolved:
                continue
            if urgent and hold["lifecycle"] != "open":
                raise ValueError("persisted unresolved urgent hold is not open")
        else:
            hold_id = None

        packets.append(
            {
                "alert_id": alert_id,
                "alert_class": alert_class.value,
                "scope": scope_values,
                "summary_code": summary_code.value,
                "trigger_digest": trigger_digest,
                "closure_digest": closure_digest,
                "hold_id": hold_id,
                "hold_status": "held" if hold_id is not None else None,
                "acknowledged": acknowledgement_counts.get(alert_id, 0) > 0,
                "acknowledgement_count": acknowledgement_counts.get(alert_id, 0),
                "acknowledgement_is_resolution": False,
                "delivery_channel": "task_only",
                "mathematical_effect": "none",
            }
        )
    return tuple(packets)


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

    def to_mapping(self) -> dict[str, Any]:
        """Return the exact task-only first-screen payload in display order."""

        return {
            "channel": self.channel,
            "external_delivery_authorized": self.external_delivery_authorized,
            "views": [view.to_mapping() for view in self.views],
            "digest_sha256": self.digest_sha256,
        }


def build_task_presentation_from_control_snapshot(
    *,
    snapshot: OperatorControlSnapshotSource,
    source_revisions: SourceRevisionBinding,
    generated_at: str,
    proof_status: ProofStatusBinding,
) -> TaskPresentationPacket:
    """Build the deterministic first screen from one persisted store snapshot.

    The store snapshot supplies all event, hold, and exact-evidence answers.
    ``source_revisions`` supplies metadata that the intentionally narrow alert
    snapshot does not duplicate, and is rejected unless its commit/root match.
    This adapter reads values only; it cannot mutate workspace or proof state.
    """

    from .workspace_store import OperatorControlSnapshot

    if type(snapshot) is not OperatorControlSnapshot:
        raise TypeError("operator control snapshot must be an exact store-issued snapshot")
    snapshot.verify_issued()
    if isinstance(snapshot.project_commit, bool) or not isinstance(snapshot.project_commit, int):
        raise TypeError("operator control snapshot project_commit must be an integer")
    if snapshot.project_commit < 0:
        raise ValueError("operator control snapshot project_commit must be nonnegative")
    _digest(snapshot.root_digest, "operator control snapshot root_digest")
    if (
        source_revisions.project_id != snapshot.project_id
        or source_revisions.canonical_authority_digest
        != snapshot.canonical_authority_digest
        or
        source_revisions.project_commit != snapshot.project_commit
        or source_revisions.root_digest != snapshot.root_digest
    ):
        raise ValueError("operator control snapshot is not bound to the supplied source revision")
    expected_writer_epoch = (
        snapshot.current_writer_epoch
        if snapshot.current_writer_epoch is not None
        else snapshot.writer_epoch_high_watermark
    )
    if expected_writer_epoch < 1 or source_revisions.writer_epoch != expected_writer_epoch:
        raise ValueError("operator control snapshot writer epoch is not exact")
    if not isinstance(proof_status, ProofStatusBinding):
        raise TypeError("proof status must be a typed source binding")
    if proof_status.canonical_authority_digest != snapshot.canonical_authority_digest:
        raise ValueError("proof status and operator snapshot authority differ")

    packets = _persisted_alert_packets(snapshot)
    ordered_packets = tuple(
        sorted(
            packets,
            key=lambda item: (
                _ATTENTION_ORDER.get(str(item["alert_class"]), 99),
                str(item["alert_id"]),
            ),
        )
    )
    primary = ordered_packets[0] if ordered_packets else None
    mission: SafeViewRecord | None = None
    meaningful_change: SafeViewRecord | None = None
    alert_state: AlertClass | None = None
    if primary is not None:
        alert_state = AlertClass(str(primary["alert_class"]))
        meaningful_change = SafeViewRecord(
            record_id=f"change:{primary['alert_id']}",
            record_kind=SafeRecordKind.CHANGE,
            status=SafeRecordStatus.CHANGED,
            source_digest=str(primary["trigger_digest"]),
        )
        mission_scope = sorted(
            value for value in primary["scope"] if str(value).startswith("mission:")
        )
        if mission_scope and primary["hold_status"] == "held":
            mission = SafeViewRecord(
                record_id=str(mission_scope[0]),
                record_kind=SafeRecordKind.MISSION,
                status=SafeRecordStatus.HELD,
                source_digest=str(primary["trigger_digest"]),
            )

    now = build_now_view(
        source_revisions=source_revisions,
        generated_at=generated_at,
        mission=mission,
        current_question=None,
        active_session_functions=(),
        meaningful_change=meaningful_change,
        alert_state=alert_state,
        consumption=ResourceSummary(()),
        ceiling=ResourceSummary(()),
        checkpoint=SafeViewRecord(
            record_id=f"checkpoint:commit:{snapshot.project_commit}",
            record_kind=SafeRecordKind.CHECKPOINT,
            status=SafeRecordStatus.CURRENT,
            source_digest=snapshot.root_digest,
        ),
        proof_status=proof_status,
    )
    attention = _attention_from_packets(
        source_revisions=source_revisions,
        generated_at=generated_at,
        packets=ordered_packets,
    )
    return TaskPresentationPacket((now, attention))


def build_task_presentation_from_research_control_snapshot(
    *,
    snapshot: object,
    source_revisions: SourceRevisionBinding,
    generated_at: str,
    proof_status: ProofStatusBinding,
) -> TaskPresentationPacket:
    """Render Strategy/debt/zero-launch state from the one shared projection."""

    from .workspace_store import ResearchControlStoreSnapshot

    if type(snapshot) is not ResearchControlStoreSnapshot:
        raise TypeError(
            "research-control presentation requires an exact store-issued snapshot"
        )
    snapshot.verify_issued()
    expected_writer_epoch = (
        snapshot.current_writer_epoch
        if snapshot.current_writer_epoch is not None
        else snapshot.writer_epoch_high_watermark
    )
    if (
        source_revisions.project_id != snapshot.project_id
        or source_revisions.project_commit != snapshot.project_commit
        or source_revisions.root_digest != snapshot.root_digest
        or source_revisions.canonical_authority_digest
        != snapshot.canonical_authority_digest
        or expected_writer_epoch < 1
        or source_revisions.writer_epoch != expected_writer_epoch
    ):
        raise ValueError(
            "research-control snapshot is not bound to the supplied source revision"
        )
    if not isinstance(proof_status, ProofStatusBinding):
        raise TypeError("proof status must be a typed source binding")
    if proof_status.canonical_authority_digest != snapshot.canonical_authority_digest:
        raise ValueError("proof status and research-control authority differ")
    control = snapshot.projection.payload
    view = _view(
        ViewKind.NOW,
        {
            "research_control_projection_sha256": snapshot.projection.digest_sha256,
            "mission": deep_thaw(control["mission"]),
            "selected_ready_units": deep_thaw(control["selected_ready_units"]),
            "strategy_rationales": [
                {
                    "strategy_id": item["strategy_id"],
                    "attention_state": item["attention_state"],
                    "selected_action": item["selected_action"],
                    "rationale": item["rationale"],
                    "no_unit_reason": item["no_unit_reason"],
                }
                for item in control["strategies"]
                if item["is_current"]
            ],
            "unresolved_decision_bundles": deep_thaw(
                control["unresolved_decision_bundles"]
            ),
            "context_freshness": deep_thaw(control["context_freshness"]),
            "session_eligibility": deep_thaw(control["session_eligibility"]),
            "a1_intake_incomplete": deep_thaw(control["a1_intake_incomplete"]),
            "ambiguity": deep_thaw(control["ambiguity"]),
            "zero_launch_reasons": deep_thaw(control["zero_launch_reasons"]),
            "proof_status": {
                "status_literal": proof_status.status_literal.value,
                "canonical_source_id": proof_status.canonical_source_id,
                "canonical_authority_digest": proof_status.canonical_authority_digest,
            },
            "adapter_state": snapshot.adapter_state,
            "mathematical_effect": "none",
        },
        source_revisions=source_revisions,
        generated_at=generated_at,
    )
    return TaskPresentationPacket((view,))


def build_card13_task_presentation_from_store_snapshots(
    *,
    research_control_snapshot: object,
    operator_control_snapshot: object,
    generated_at: str,
    proof_status: ProofStatusBinding,
) -> TaskPresentationPacket:
    """Compose Card 13 Now and Attention from one exact store revision.

    Research control remains the sole lifecycle/coordination projection and
    operator control remains the sole persisted alert/hold projection.  This
    adapter grants neither snapshot additional authority; it only refuses to
    present them together unless their complete store revision vectors agree.
    """

    from .workspace_store import OperatorControlSnapshot, ResearchControlStoreSnapshot

    if type(research_control_snapshot) is not ResearchControlStoreSnapshot:
        raise TypeError(
            "Card13 presentation requires an exact store-issued research-control snapshot"
        )
    if type(operator_control_snapshot) is not OperatorControlSnapshot:
        raise TypeError(
            "Card13 presentation requires an exact store-issued operator-control snapshot"
        )
    research_control_snapshot.verify_issued()
    operator_control_snapshot.verify_issued()

    for field_name in (
        "project_id",
        "project_commit",
        "root_digest",
        "canonical_authority_digest",
        "current_writer_epoch",
        "writer_epoch_high_watermark",
    ):
        if getattr(research_control_snapshot, field_name) != getattr(
            operator_control_snapshot, field_name
        ):
            raise ValueError(
                "Card13 store snapshots are not the same revision: " + field_name
            )

    writer_epoch = research_control_snapshot.current_writer_epoch
    if writer_epoch is None:
        writer_epoch = research_control_snapshot.writer_epoch_high_watermark
    if writer_epoch < 1:
        raise ValueError("Card13 store snapshots have no valid writer revision")
    source_revisions = SourceRevisionBinding(
        project_id=research_control_snapshot.project_id,
        project_commit=research_control_snapshot.project_commit,
        writer_epoch=writer_epoch,
        root_digest=research_control_snapshot.root_digest,
        canonical_authority_digest=(
            research_control_snapshot.canonical_authority_digest
        ),
    )
    if not isinstance(proof_status, ProofStatusBinding):
        raise TypeError("proof status must be a typed source binding")
    if (
        proof_status.canonical_authority_digest
        != research_control_snapshot.canonical_authority_digest
    ):
        raise ValueError("proof status and Card13 store snapshots differ")

    control = research_control_snapshot.projection.payload
    source = research_control_snapshot.source_snapshot.document
    if (
        source.get("operating_mode") != "card13_nonsecret_qualification"
        or control.get("coordination_owner")
        != "card13_nonsecret_campaign_premise"
    ):
        raise ValueError("Card13 presentation requires its disposable control source")
    qualification = control.get("qualification_binding")
    if not isinstance(qualification, Mapping):
        raise ValueError("Card13 research control lacks its qualification binding")
    operation_id = qualification.get("operation_id")
    authorization_digest = qualification.get("authorization_digest")
    if not isinstance(operation_id, str) or not operation_id:
        raise ValueError("Card13 qualification operation identity is invalid")
    _digest(str(authorization_digest), "Card13 qualification authorization digest")
    matching_heads = tuple(
        item
        for item in research_control_snapshot.card13_lifecycle_heads
        if item["operation_id"] == operation_id
    )
    if (
        len(research_control_snapshot.card13_lifecycle_heads) != 1
        or len(matching_heads) != 1
    ):
        raise ValueError("Card13 presentation requires one exact lifecycle head")
    head = matching_heads[0]
    lifecycle = head["snapshot"]
    if (
        head["authorization_digest"] != authorization_digest
        or lifecycle.get("operation_id") != operation_id
        or lifecycle.get("authorization_digest") != authorization_digest
        or lifecycle.get("state_sequence") != head["state_sequence"]
    ):
        raise ValueError("Card13 lifecycle head is not bound to the qualification")

    posture = lifecycle.get("posture")
    state_sequence = lifecycle.get("state_sequence")
    launch_allowed = lifecycle.get("launch_allowed")
    pending_reason = lifecycle.get("pending_fence_reason")
    fence_generation = lifecycle.get("provider_fence_generation")
    revoked = lifecycle.get("revoked")
    allowed_arm_keys = lifecycle.get("allowed_arm_keys")
    dispatch_bindings = lifecycle.get("dispatch_bindings")
    required_alert_digest = lifecycle.get(
        "required_restrictive_alert_bundle_digest"
    )
    durable_alert_digest = lifecycle.get(
        "persisted_restrictive_alert_bundle_digest"
    )
    if not isinstance(posture, str) or not posture:
        raise ValueError("Card13 lifecycle posture is invalid")
    if (
        isinstance(state_sequence, bool)
        or not isinstance(state_sequence, int)
        or state_sequence < 1
    ):
        raise ValueError("Card13 lifecycle state sequence is invalid")
    if type(launch_allowed) is not bool or type(revoked) is not bool:
        raise TypeError("Card13 lifecycle launch/revocation state must be boolean")
    if pending_reason is not None and (
        not isinstance(pending_reason, str) or not pending_reason
    ):
        raise ValueError("Card13 lifecycle pending fence reason is invalid")
    if (
        isinstance(fence_generation, bool)
        or not isinstance(fence_generation, int)
        or fence_generation < 0
    ):
        raise ValueError("Card13 lifecycle provider fence generation is invalid")
    if not isinstance(allowed_arm_keys, (list, tuple)) or not isinstance(
        dispatch_bindings, (list, tuple)
    ):
        raise TypeError("Card13 lifecycle arm counts require closed arrays")
    for value, label in (
        (required_alert_digest, "Card13 required restrictive alert digest"),
        (durable_alert_digest, "Card13 durable restrictive alert digest"),
    ):
        if value is not None:
            _digest(value, label)
    restrictive_alert_required = required_alert_digest is not None
    restrictive_alert_durable = durable_alert_digest is not None
    if restrictive_alert_durable and (
        not restrictive_alert_required
        or durable_alert_digest != required_alert_digest
    ):
        raise ValueError("Card13 durable restrictive alert marker is impossible")
    restrictive_pending = pending_reason in {"narrow", "pause", "stop", "revoke"}
    if restrictive_alert_required is not restrictive_pending:
        raise ValueError("Card13 restrictive alert requirement and pending state disagree")

    now = _view(
        ViewKind.NOW,
        {
            "research_control_projection_sha256": (
                research_control_snapshot.projection.digest_sha256
            ),
            "card13_control": {
                "operation_id": operation_id,
                "posture": posture,
                "state_sequence": state_sequence,
                "launch_allowed": launch_allowed,
                "pending_reason": pending_reason,
                "provider_fence_generation": fence_generation,
                "revoked": revoked,
                "allowed_arm_count": len(allowed_arm_keys),
                "dispatched_arm_count": len(dispatch_bindings),
                "restrictive_alert_required": restrictive_alert_required,
                "restrictive_alert_durable": restrictive_alert_durable,
                "effective_coordination_owner": (
                    research_control_snapshot.effective_coordination_owner
                ),
            },
            "proof_status": {
                "status_literal": proof_status.status_literal.value,
                "canonical_source_id": proof_status.canonical_source_id,
                "canonical_authority_digest": (
                    proof_status.canonical_authority_digest
                ),
            },
            "adapter_state": research_control_snapshot.adapter_state,
            "mathematical_effect": "none",
        },
        source_revisions=source_revisions,
        generated_at=generated_at,
    )
    packets = _persisted_alert_packets(operator_control_snapshot)
    attention = _attention_from_packets(
        source_revisions=source_revisions,
        generated_at=generated_at,
        packets=packets,
    )
    return TaskPresentationPacket((now, attention))
