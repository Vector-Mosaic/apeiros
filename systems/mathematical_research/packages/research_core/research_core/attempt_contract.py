"""Inactive Session intent and Workstation-owned Attempt result contracts.

The records here are transport-independent, proof-neutral value objects.  They
do not enqueue, lease, launch, cancel, retry, or settle provider work.  Concrete
Attempt lifecycle and raw telemetry remain owned by Workstation Control.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

from .json_support import canonical_json_bytes, loads_strict_json_object
from .mission_model import MissionBundle
from .research_model import OperationFailure, OperationResult, deep_freeze, deep_thaw
from .validator import _schema_violations


SESSION_EXECUTION_INTENT_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "research_session_execution_intent.schema.json"
)
ATTEMPT_RESULT_ENVELOPE_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "research_attempt_result_envelope.schema.json"
)
_SETTLEMENT_TRANSITION_ISSUER_TOKEN = object()
_SETTLEMENT_TRANSITION_ISSUER_SECRET = os.urandom(32)
_CONTROL_ADMISSION_ISSUER_TOKEN = object()


@dataclass(frozen=True, slots=True)
class ResearchSessionExecutionIntent:
    document: Mapping[str, Any]
    digest_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self.digest_sha256 != _sha256(canonical_json_bytes(self.document)):
            raise ValueError("Session intent digest does not match its document")


@dataclass(frozen=True, slots=True)
class ResearchAttemptResultEnvelope:
    document: Mapping[str, Any]
    digest_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self.digest_sha256 != _sha256(canonical_json_bytes(self.document)):
            raise ValueError("Attempt result digest does not match its document")


@dataclass(frozen=True, slots=True)
class ResearchControlAttemptAdmission:
    """Proof-neutral P11-D validation of one v3 Session against shared control.

    This is not a provider launch permit.  It exists so both ``branch_work``
    and non-owning ``mission_support`` Sessions can be checked before a later
    Workstation intent schema is designed, without changing the historical v1
    transport contract.
    """

    project_id: str
    mission_id: str
    session_id: str
    topology: str
    session_function: str
    mission_bundle_sha256: str
    research_control_source_sha256: str
    research_control_projection_sha256: str
    zero_launch_reasons: tuple[str, ...]
    dispatch_authorized: bool = False
    adapter_state: str = "inactive"
    mathematical_effect: str = "none"
    _issuer_token: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._issuer_token is not _CONTROL_ADMISSION_ISSUER_TOKEN:
            raise ValueError(
                "research-control Attempt admission must be issued by its validator"
            )
        if any(
            not isinstance(value, str) or not value
            for value in (
                self.project_id,
                self.mission_id,
                self.session_id,
                self.topology,
                self.session_function,
            )
        ):
            raise ValueError("research-control Attempt admission identity is invalid")
        for digest in (
            self.mission_bundle_sha256,
            self.research_control_source_sha256,
            self.research_control_projection_sha256,
        ):
            if len(digest) != 64 or any(
                character not in "0123456789abcdef" for character in digest
            ):
                raise ValueError("research-control Attempt admission digest is invalid")
        if (
            self.dispatch_authorized
            or self.adapter_state != "inactive"
            or self.mathematical_effect != "none"
        ):
            raise ValueError(
                "pre-Card-11 Attempt admission remains inactive and proof-neutral"
            )
        if (
            not self.zero_launch_reasons
            or any(not isinstance(item, str) or not item for item in self.zero_launch_reasons)
            or len(set(self.zero_launch_reasons)) != len(self.zero_launch_reasons)
        ):
            raise ValueError("inactive Attempt admission requires exact zero-launch reasons")
        object.__setattr__(self, "zero_launch_reasons", tuple(sorted(self.zero_launch_reasons)))

    def to_mapping(self) -> dict[str, Any]:
        return {
            "kind": "research_control_attempt_admission",
            "project_id": self.project_id,
            "mission_id": self.mission_id,
            "session_id": self.session_id,
            "topology": self.topology,
            "session_function": self.session_function,
            "mission_bundle_sha256": self.mission_bundle_sha256,
            "research_control_source_sha256": self.research_control_source_sha256,
            "research_control_projection_sha256": (
                self.research_control_projection_sha256
            ),
            "zero_launch_reasons": list(self.zero_launch_reasons),
            "dispatch_authorized": self.dispatch_authorized,
            "adapter_state": self.adapter_state,
            "mathematical_effect": self.mathematical_effect,
        }

    @property
    def digest_sha256(self) -> str:
        return _sha256(canonical_json_bytes(self.to_mapping()))


@dataclass(frozen=True, slots=True)
class AttemptSettlementTransition:
    """Module-issued proof of one exact inactive Attempt settlement transition.

    The transition is not a command and grants no writer, provider, campaign,
    or mathematical authority.  It only binds a validated pre-state to the
    exact post-state derived by the incumbent Mission transition functions.
    """

    before_mission: MissionBundle
    after_mission: MissionBundle
    intent: ResearchSessionExecutionIntent
    result: ResearchAttemptResultEnvelope
    settlement_id: str
    reservation_ids: tuple[str, ...]
    transition_sha256: str
    mathematical_effect: str = "none"
    adapter_state: str = "inactive"
    _issuer_token: object = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._issuer_token is not _SETTLEMENT_TRANSITION_ISSUER_TOKEN:
            raise ValueError(
                "Attempt settlement transitions are issued only by "
                "issue_attempt_settlement_transition"
            )
        self._verify_value_bindings()
        expected_digest = _sha256(canonical_json_bytes(self.to_mapping()))
        if not hmac.compare_digest(self.transition_sha256, expected_digest):
            raise ValueError("Attempt settlement transition digest is stale")
        expected_seal = _settlement_transition_seal(
            self.to_mapping(), self.transition_sha256
        )
        if not hmac.compare_digest(self._issuer_seal, expected_seal):
            raise ValueError("Attempt settlement transition issuer binding is stale")

    def _verify_value_bindings(self) -> None:
        if type(self.before_mission) is not MissionBundle or type(
            self.after_mission
        ) is not MissionBundle:
            raise TypeError("Attempt settlement transition requires Mission bundles")
        if type(self.intent) is not ResearchSessionExecutionIntent or type(
            self.result
        ) is not ResearchAttemptResultEnvelope:
            raise TypeError(
                "Attempt settlement transition requires validated intent and result"
            )
        values = (
            (self.before_mission.document, self.before_mission.digest_sha256),
            (self.after_mission.document, self.after_mission.digest_sha256),
            (self.intent.document, self.intent.digest_sha256),
            (self.result.document, self.result.digest_sha256),
        )
        if any(
            _sha256(canonical_json_bytes(document)) != digest
            for document, digest in values
        ):
            raise ValueError("Attempt settlement transition contains a stale value object")
        if not isinstance(self.settlement_id, str) or not self.settlement_id:
            raise ValueError("settlement_id must be non-empty")
        if (
            not self.reservation_ids
            or any(not isinstance(value, str) or not value for value in self.reservation_ids)
            or len(set(self.reservation_ids)) != len(self.reservation_ids)
        ):
            raise ValueError(
                "reservation_ids must be a non-empty unique sequence"
            )
        if self.mathematical_effect != "none" or self.adapter_state != "inactive":
            raise ValueError(
                "Attempt settlement transitions remain inactive and proof-neutral"
            )

    def to_mapping(self) -> Mapping[str, Any]:
        return _settlement_transition_mapping(
            before_mission=self.before_mission,
            after_mission=self.after_mission,
            intent=self.intent,
            result=self.result,
            settlement_id=self.settlement_id,
            reservation_ids=self.reservation_ids,
            mathematical_effect=self.mathematical_effect,
            adapter_state=self.adapter_state,
        )

    def verify_issued(self) -> None:
        """Reject construction, replacement, or nested value-object tampering."""

        self._verify_value_bindings()
        expected_digest = _sha256(canonical_json_bytes(self.to_mapping()))
        expected_seal = _settlement_transition_seal(
            self.to_mapping(), expected_digest
        )
        if (
            self._issuer_token is not _SETTLEMENT_TRANSITION_ISSUER_TOKEN
            or not hmac.compare_digest(self.transition_sha256, expected_digest)
            or not hmac.compare_digest(self._issuer_seal, expected_seal)
        ):
            raise ValueError(
                "Attempt settlement transition was not issued by the contract"
            )


@dataclass(frozen=True, slots=True)
class InactiveOutboxRecord:
    record_id: str
    intent_id: str
    intent_sha256: str
    state: str = "inactive"
    delivery_allowed: bool = False

    def __post_init__(self) -> None:
        if self.state != "inactive" or self.delivery_allowed:
            raise ValueError("pre-cutover outbox records must remain inactive")


@dataclass(frozen=True, slots=True)
class InactiveInboxRecord:
    record_id: str
    attempt_id: str
    result_sha256: str
    state: str
    semantic_settlement: str
    delivery_allowed: bool = False

    def __post_init__(self) -> None:
        if self.state != "inactive" or self.delivery_allowed:
            raise ValueError("pre-cutover inbox records must remain inactive")


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _settlement_transition_mapping(
    *,
    before_mission: MissionBundle,
    after_mission: MissionBundle,
    intent: ResearchSessionExecutionIntent,
    result: ResearchAttemptResultEnvelope,
    settlement_id: str,
    reservation_ids: tuple[str, ...],
    mathematical_effect: str,
    adapter_state: str,
) -> Mapping[str, Any]:
    return {
        "kind": "attempt_settlement_transition",
        "before_mission_sha256": before_mission.digest_sha256,
        "after_mission_sha256": after_mission.digest_sha256,
        "intent_sha256": intent.digest_sha256,
        "result_sha256": result.digest_sha256,
        "mission_id": intent.document["mission_id"],
        "session_id": intent.document["session_id"],
        "intent_id": intent.document["intent_id"],
        "attempt_id": result.document["attempt_id"],
        "settlement_id": settlement_id,
        "reservation_ids": list(reservation_ids),
        "mathematical_effect": mathematical_effect,
        "adapter_state": adapter_state,
    }


def _settlement_transition_seal(
    mapping: Mapping[str, Any], transition_sha256: str
) -> str:
    material = {
        "transition": deep_thaw(mapping),
        "transition_sha256": transition_sha256,
    }
    return hmac.new(
        _SETTLEMENT_TRANSITION_ISSUER_SECRET,
        canonical_json_bytes(material),
        hashlib.sha256,
    ).hexdigest()


def session_semantic_intent_digest(document: Mapping[str, Any]) -> str:
    """Digest every frozen intent field except the self-referential digest slot."""

    material = {
        key: deep_thaw(value)
        for key, value in document.items()
        if key != "semantic_intent_sha256"
    }
    return _sha256(canonical_json_bytes(material))


def _failure(code: str, location: str, message: str) -> OperationResult[Any]:
    return OperationResult(
        value=None,
        failure=OperationFailure(code, location, message),
    )


def _timestamp(value: Any, location: str, *, nullable: bool = False) -> tuple[datetime | None, OperationResult[Any] | None]:
    if value is None and nullable:
        return None, None
    if not isinstance(value, str) or not value:
        return None, _failure("attempt_timestamp_invalid", location, "must be an exact timezone-aware ISO-8601 timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        parsed = None
    if parsed is None or parsed.tzinfo is None:
        return None, _failure("attempt_timestamp_invalid", location, "must be an exact timezone-aware ISO-8601 timestamp")
    return parsed, None


def _schema(repo_root: Path | str, relative: str) -> tuple[Mapping[str, Any] | None, OperationResult[Any] | None]:
    path = (Path(repo_root).resolve() / relative).resolve()
    try:
        schema = loads_strict_json_object(path.read_bytes())
    except (OSError, UnicodeDecodeError, TypeError, ValueError) as exc:
        return None, _failure("attempt_contract_schema_invalid", str(path), str(exc))
    return schema, None


def _validate_schema(
    document: Mapping[str, Any], *, repo_root: Path | str, relative: str, contract_name: str
) -> OperationResult[Any] | None:
    schema, failed = _schema(repo_root, relative)
    if failed is not None or schema is None:
        return failed
    violations = _schema_violations(document, schema, schema, "$")
    if violations:
        location, message = violations[0]
        return _failure(
            "attempt_contract_invalid",
            f"{contract_name}.{location}",
            message,
        )
    return None


def validate_session_execution_intent(
    document: Mapping[str, Any], *, repo_root: Path | str
) -> OperationResult[ResearchSessionExecutionIntent]:
    """Validate a strict inactive intent; this never creates an outbox job."""

    if not isinstance(document, Mapping):
        return _failure("attempt_contract_invalid", "execution_intent", "must be an object")
    failed = _validate_schema(
        document,
        repo_root=repo_root,
        relative=SESSION_EXECUTION_INTENT_SCHEMA_REPO_PATH,
        contract_name="execution_intent",
    )
    if failed is not None:
        return failed
    _, timestamp_failure = _timestamp(
        document["created_at"], "execution_intent.created_at"
    )
    if timestamp_failure is not None:
        return timestamp_failure
    if bool(document["candidate_revisions"]) == bool(document["explicit_no_candidate"]):
        return _failure(
            "attempt_contract_invalid",
            "execution_intent.candidate_revisions",
            "frozen Candidate revisions and explicit-no-candidate must be exclusive",
        )
    if document["network_policy"] == "denied" and document["network_allowlist"]:
        return _failure(
            "attempt_contract_invalid",
            "execution_intent.network_allowlist",
            "denied network policy requires an empty allowlist",
        )
    if document["network_policy"] == "allowlisted" and not document["network_allowlist"]:
        return _failure(
            "attempt_contract_invalid",
            "execution_intent.network_allowlist",
            "allowlisted network policy requires at least one exact destination",
        )
    expected_semantic_digest = session_semantic_intent_digest(document)
    if document["semantic_intent_sha256"] != expected_semantic_digest:
        return _failure(
            "attempt_contract_invalid",
            "execution_intent.semantic_intent_sha256",
            "does not bind the complete frozen Session intent",
        )
    material = deep_thaw(document)
    digest = _sha256(canonical_json_bytes(material))
    value = ResearchSessionExecutionIntent(material, digest)
    return OperationResult(value=value, metrics={"dispatch_authorized": False})


def validate_inactive_attempt_admission(
    *,
    session_id: str,
    mission_bundle: MissionBundle,
    control_snapshot: object,
) -> OperationResult[ResearchControlAttemptAdmission]:
    """Bind one Mission-v3 Session to the sole shared store projection.

    ``adapter_not_active`` and the Cards-1-to-10 active-Session lifecycle are
    expected inactive boundary reasons.  Every mathematical/control reason
    (stale Context, ceiling debt mismatch, hold, A1 gap, or ambiguity) remains
    blocking.
    """

    from .workspace_store import (
        ResearchControlStoreSnapshot,
        WorkspaceIntegrityError,
    )

    if not isinstance(session_id, str) or not session_id:
        return _failure(
            "attempt_control_invalid",
            "attempt_admission.session_id",
            "must be a non-empty Session identity",
        )
    if type(mission_bundle) is not MissionBundle:
        return _failure(
            "attempt_control_invalid",
            "attempt_admission.mission_bundle",
            "requires an exact MissionBundle",
        )
    if type(control_snapshot) is not ResearchControlStoreSnapshot:
        return _failure(
            "attempt_control_invalid",
            "attempt_admission.control_snapshot",
            "requires an exact store-issued research-control snapshot",
        )
    try:
        control_snapshot.verify_issued()
    except (TypeError, ValueError, WorkspaceIntegrityError) as exc:
        return _failure(
            "attempt_control_invalid",
            "attempt_admission.control_snapshot",
            str(exc),
        )
    bundle = mission_bundle.document
    if (
        bundle.get("schema_version") != 3
        or mission_bundle.digest_sha256 != control_snapshot.mission_bundle_sha256
        or bundle.get("project_id") != control_snapshot.project_id
    ):
        return _failure(
            "attempt_control_stale",
            "attempt_admission.mission_bundle",
            "does not bind the snapshot's exact Mission-v3 source",
        )
    sessions = [
        item for item in bundle["sessions"] if item["session_id"] == session_id
    ]
    eligibility = [
        item
        for item in control_snapshot.projection.payload["session_eligibility"]
        if item["session_id"] == session_id
    ]
    if len(sessions) != 1 or len(eligibility) != 1:
        return _failure(
            "attempt_control_invalid",
            "attempt_admission.session_id",
            "does not identify one projection-bound Session",
        )
    session = sessions[0]
    item = eligibility[0]
    permitted_inactive_reasons = {"adapter_not_active", "session_not_planned"}
    blocking_reasons = sorted(
        set(item["ineligibility_reasons"]) - permitted_inactive_reasons
    )
    if control_snapshot.projection.payload["ambiguity"]["present"]:
        blocking_reasons = sorted(
            set(blocking_reasons) | {"research_control_ambiguity"}
        )
    if blocking_reasons:
        return _failure(
            "attempt_control_blocked",
            "attempt_admission.control_snapshot",
            "Session is blocked by shared control: " + ",".join(blocking_reasons),
        )
    zero_launch_reasons = tuple(
        sorted(
            set(control_snapshot.projection.payload["zero_launch_reasons"])
            | {"adapter_not_active"}
        )
    )
    value = ResearchControlAttemptAdmission(
        project_id=control_snapshot.project_id,
        mission_id=str(session["mission_id"]),
        session_id=session_id,
        topology=str(session["topology"]),
        session_function=str(session["session_function"]),
        mission_bundle_sha256=mission_bundle.digest_sha256,
        research_control_source_sha256=(
            control_snapshot.source_snapshot.digest_sha256
        ),
        research_control_projection_sha256=(
            control_snapshot.projection.digest_sha256
        ),
        zero_launch_reasons=zero_launch_reasons,
        _issuer_token=_CONTROL_ADMISSION_ISSUER_TOKEN,
    )
    return OperationResult(
        value=value,
        metrics={
            "dispatch_authorized": False,
            "research_control_projection_sha256": (
                control_snapshot.projection.digest_sha256
            ),
        },
    )


def validate_intent_against_research_control(
    intent: ResearchSessionExecutionIntent,
    mission_bundle: MissionBundle,
    *,
    control_snapshot: object,
) -> OperationResult[ResearchSessionExecutionIntent]:
    """Add the P11-D control binding to the unchanged legacy branch intent."""

    scoped = validate_intent_against_mission(intent, mission_bundle)
    if not scoped.ok or scoped.value is None:
        return scoped
    admitted = validate_inactive_attempt_admission(
        session_id=str(intent.document["session_id"]),
        mission_bundle=mission_bundle,
        control_snapshot=control_snapshot,
    )
    if not admitted.ok:
        return OperationResult(value=None, failure=admitted.failure)
    return OperationResult(
        value=intent,
        metrics={
            "dispatch_authorized": False,
            "research_control_projection_sha256": (
                admitted.value.research_control_projection_sha256
            ),
        },
    )


def validate_attempt_result_envelope(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str,
    intent: ResearchSessionExecutionIntent | None = None,
) -> OperationResult[ResearchAttemptResultEnvelope]:
    """Validate a Workstation-owned result reference and its lifecycle semantics."""

    if not isinstance(document, Mapping):
        return _failure("attempt_contract_invalid", "attempt_result", "must be an object")
    failed = _validate_schema(
        document,
        repo_root=repo_root,
        relative=ATTEMPT_RESULT_ENVELOPE_SCHEMA_REPO_PATH,
        contract_name="attempt_result",
    )
    if failed is not None:
        return failed
    lifecycle = document["lifecycle"]
    terminal_lifecycles = {"succeeded", "failed", "cancelled"}
    if document["terminal"] != (lifecycle in terminal_lifecycles):
        return _failure("attempt_lifecycle_invalid", "attempt_result.terminal", "does not match lifecycle")
    if lifecycle == "unknown":
        if not document["unknown_effect"] or document["settlement_state"] != "reserved":
            return _failure("attempt_unknown_blocks", "attempt_result", "unknown outcome must preserve reservation and block semantic settlement")
    elif document["unknown_effect"]:
        return _failure("attempt_lifecycle_invalid", "attempt_result.unknown_effect", "is allowed only for unknown lifecycle")
    if document["late"]:
        if not document["terminal"] or document["settlement_state"] != "evidence_only":
            return _failure("attempt_late_result_invalid", "attempt_result", "late result must be terminal evidence-only")
    elif lifecycle in terminal_lifecycles and document["settlement_state"] != "eligible":
        return _failure("attempt_settlement_invalid", "attempt_result.settlement_state", "on-time terminal result may only be marked eligible for semantic settlement")
    elif lifecycle in {"planned", "leased", "running", "unknown"} and document["settlement_state"] != "reserved":
        return _failure("attempt_settlement_invalid", "attempt_result.settlement_state", "nonterminal or unknown result must preserve reservation")
    started, started_failure = _timestamp(
        document["started_at"], "attempt_result.started_at", nullable=True
    )
    if started_failure is not None:
        return started_failure
    finished, finished_failure = _timestamp(
        document["finished_at"], "attempt_result.finished_at", nullable=True
    )
    if finished_failure is not None:
        return finished_failure
    output = document["output_artifact_sha256"]
    receipt = document["receipt_sha256"]
    if lifecycle in {"planned", "leased"} and any(
        value is not None for value in (started, finished, output, receipt)
    ):
        return _failure("attempt_lifecycle_invalid", "attempt_result", "planned/leased result cannot claim start, finish, output, or receipt")
    if lifecycle == "running" and (
        started is None
        or finished is not None
        or output is not None
        or receipt is not None
    ):
        return _failure("attempt_lifecycle_invalid", "attempt_result", "running result requires only a start timestamp")
    if lifecycle == "unknown" and (
        started is None or finished is not None or output is not None
    ):
        return _failure("attempt_lifecycle_invalid", "attempt_result", "unknown result requires a start, no finish, and no final output")
    if lifecycle in terminal_lifecycles:
        if started is None or finished is None or receipt is None:
            return _failure("attempt_lifecycle_invalid", "attempt_result", "terminal result requires start, finish, and receipt")
        if finished < started:
            return _failure("attempt_timestamp_invalid", "attempt_result.finished_at", "precedes started_at")
        if lifecycle == "succeeded" and output is None:
            return _failure("attempt_lifecycle_invalid", "attempt_result.output_artifact_sha256", "successful result requires output")
    if document["attempt_sequence"] == 1:
        if document["retry_of_attempt_id"] is not None or document["attempt_chain_id"] != document["attempt_id"]:
            return _failure("attempt_retry_invalid", "attempt_result", "first Attempt must root its own chain with no retry parent")
    elif document["retry_of_attempt_id"] is None:
        return _failure("attempt_retry_invalid", "attempt_result.retry_of_attempt_id", "retry sequence requires a parent Attempt")
    if intent is not None:
        expected = intent.document
        comparisons = {
            "execution_intent_id": expected["intent_id"],
            "session_id": expected["session_id"],
            "semantic_intent_sha256": expected["semantic_intent_sha256"],
        }
        for key, value in comparisons.items():
            if document[key] != value:
                return _failure("attempt_intent_mismatch", f"attempt_result.{key}", "does not match the frozen Session intent")
        created, created_failure = _timestamp(
            expected["created_at"], "execution_intent.created_at"
        )
        if created_failure is not None:
            return created_failure
        if started is not None and created is not None and started < created:
            return _failure("attempt_timestamp_invalid", "attempt_result.started_at", "precedes the execution intent")
    material = deep_thaw(document)
    digest = _sha256(canonical_json_bytes(material))
    value = ResearchAttemptResultEnvelope(material, digest)
    return OperationResult(
        value=value,
        metrics={
            "terminal": document["terminal"],
            "late": document["late"],
            "unknown_effect": document["unknown_effect"],
        },
    )


def validate_retry_result(
    original: ResearchAttemptResultEnvelope,
    retry: ResearchAttemptResultEnvelope,
) -> OperationResult[ResearchAttemptResultEnvelope]:
    """Require a new Attempt identity with byte-identical semantic intent."""

    left = original.document
    right = retry.document
    if left["lifecycle"] == "unknown" or left["unknown_effect"]:
        return _failure("attempt_unknown_blocks", "original_attempt.lifecycle", "unknown Attempt blocks retry until reconciled")
    if (
        left["lifecycle"] not in {"failed", "cancelled"}
        or not left["terminal"]
        or left["late"]
        or left["unknown_effect"]
    ):
        return _failure("attempt_retry_invalid", "original_attempt.lifecycle", "retry requires an on-time terminal failed or cancelled Attempt")
    if right["attempt_id"] == left["attempt_id"]:
        return _failure("attempt_retry_invalid", "retry_attempt.attempt_id", "retry requires a new Attempt identity")
    if right["retry_of_attempt_id"] != left["attempt_id"]:
        return _failure("attempt_retry_invalid", "retry_attempt.retry_of_attempt_id", "must bind the original Attempt")
    if right["attempt_chain_id"] != left["attempt_chain_id"]:
        return _failure("attempt_retry_invalid", "retry_attempt.attempt_chain_id", "must preserve the Attempt chain identity")
    if right["attempt_sequence"] != left["attempt_sequence"] + 1:
        return _failure("attempt_retry_invalid", "retry_attempt.attempt_sequence", "must advance the Attempt chain exactly once")
    for key in (
        "execution_intent_id",
        "session_id",
        "semantic_intent_sha256",
        "input_artifact_sha256",
    ):
        if right[key] != left[key]:
            return _failure("attempt_retry_semantic_drift", f"retry_attempt.{key}", "retry changed frozen semantic identity")
    return OperationResult(value=retry)


def validate_intent_against_mission(
    intent: ResearchSessionExecutionIntent,
    mission_bundle: MissionBundle,
    *,
    _require_forward_authority: bool = True,
) -> OperationResult[ResearchSessionExecutionIntent]:
    """Prove that an inactive intent is a restrictive projection of Mission authority."""

    document = intent.document
    bundle = mission_bundle.document
    missions = [item for item in bundle["missions"] if item["mission_id"] == document["mission_id"]]
    strategies = [item for item in bundle["strategies"] if item["strategy_id"] == document["strategy_id"]]
    branches = [item for item in bundle["branches"] if item["branch_id"] == document["branch_id"]]
    contexts = [item for item in bundle["contexts"] if item["context_id"] == document["context_id"]]
    sessions = [item for item in bundle["sessions"] if item["session_id"] == document["session_id"]]
    if any(len(items) != 1 for items in (missions, strategies, branches, contexts, sessions)):
        return _failure("attempt_mission_scope_invalid", "execution_intent", "contains an unresolved Mission topology reference")
    mission, strategy, branch, context, session = (
        missions[0], strategies[0], branches[0], contexts[0], sessions[0]
    )
    forward_binding_failed = (
        _require_forward_authority
        and (
            not strategy["is_current"]
            or strategy["lifecycle"] != "active"
            or branch["current_strategy_id"] != strategy["strategy_id"]
            or not mission["effective"]
            or mission["lifecycle"] != "active"
            or session["lifecycle"] != "active"
        )
    )
    historical_binding_failed = (
        not _require_forward_authority
        and (
            session["lifecycle"] not in {"active", "held"}
            or (
                mission["lifecycle"] == "active" and not mission["effective"]
            )
            or (
                mission["lifecycle"] == "held"
                and (mission["effective"] or mission["fence_reason"] is None)
            )
            or mission["lifecycle"] not in {"active", "held"}
        )
    )
    if forward_binding_failed or historical_binding_failed:
        return _failure(
            "attempt_mission_scope_invalid",
            "execution_intent.session_id",
            "Session, Strategy, and Mission do not satisfy the required current or frozen binding",
        )
    if (
        document["project_id"] != bundle["project_id"]
        or document["coordination_epoch"] != bundle["coordination_epoch"]
        or session["project_id"] != document["project_id"]
        or session["coordination_epoch"] != document["coordination_epoch"]
    ):
        return _failure("attempt_mission_scope_invalid", "execution_intent.project_id", "does not bind the exact Session project and coordination epoch")
    revisions = {
        "mission_revision": session["mission_revision"],
        "strategy_revision": session["strategy_revision"],
        "branch_revision": session["branch_revision"],
        "context_revision": context["revision"],
        "session_revision": session["revision"],
    }
    for key, expected in revisions.items():
        if document[key] != expected:
            return _failure("attempt_mission_scope_invalid", f"execution_intent.{key}", "does not bind the frozen Session topology revision")
    if strategy["mission_id"] != mission["mission_id"] or strategy["branch_id"] != branch["branch_id"]:
        return _failure("attempt_mission_scope_invalid", "execution_intent.strategy_id", "crosses Mission topology")
    if session["context_id"] != context["context_id"] or session["mission_id"] != mission["mission_id"] or session["strategy_id"] != strategy["strategy_id"] or session["branch_id"] != branch["branch_id"]:
        return _failure("attempt_mission_scope_invalid", "execution_intent.session_id", "does not bind the frozen Session topology")
    if deep_thaw(document["candidate_revisions"]) != deep_thaw(session["candidate_revisions"]) or document["explicit_no_candidate"] != session["explicit_no_candidate"]:
        return _failure("attempt_mission_scope_invalid", "execution_intent.candidate_revisions", "does not match the frozen Session Candidates")
    for key in ("requested_action", "role", "question", "output_contract_sha256"):
        if document[key] != session[key]:
            return _failure("attempt_mission_scope_invalid", f"execution_intent.{key}", "does not match the frozen Session execution semantics")
    authorizations = [item for item in bundle["authorizations"] if item["authorization_id"] == mission["authorization_id"]]
    if (
        len(authorizations) != 1
        or session["authorization_id"] != mission["authorization_id"]
        or (
            _require_forward_authority
            and mission["authorization_id"] != bundle["effective_authorization_id"]
        )
    ):
        return _failure("attempt_mission_scope_invalid", "execution_intent.mission_id", "Mission authorization is unresolved")
    authorization = authorizations[0]
    if (
        document["authorization_revision"] != session["authorization_revision"]
        or document["control_revision"] != session["control_revision"]
        or session["authorization_revision"] != authorization["authorization_revision"]
        or session["control_revision"] < authorization["control_revision"]
        or session["control_revision"] > mission["control_revision"]
    ):
        return _failure(
            "attempt_mission_scope_invalid",
            "execution_intent.authorization_revision",
            "does not bind the frozen Session authorization and realized Mission control revision",
        )
    if document["requested_action"] not in authorization["allowed_actions"]:
        return _failure("attempt_mission_scope_invalid", "execution_intent.requested_action", "exceeds Mission action authority")
    if not set(document["allowed_tools"]).issubset(set(authorization["allowed_tools"])):
        return _failure("attempt_mission_scope_invalid", "execution_intent.allowed_tools", "exceeds Mission tool authority")
    provider = document["provider_profile"].split(".", 1)[0]
    if provider not in authorization["allowed_providers"]:
        return _failure("attempt_mission_scope_invalid", "execution_intent.provider_profile", "exceeds Mission provider authority")
    if document["network_policy"] == "denied":
        if "none" not in authorization["allowed_network_scopes"]:
            return _failure("attempt_mission_scope_invalid", "execution_intent.network_policy", "denied-network execution is outside Mission scope")
    elif not set(document["network_allowlist"]).issubset(set(authorization["allowed_network_scopes"])):
        return _failure("attempt_mission_scope_invalid", "execution_intent.network_allowlist", "exceeds Mission network authority")
    resource_request = document["resource_request"]
    for key, requested in resource_request.items():
        ceiling = authorization["resource_ceilings"].get(key)
        if ceiling is None or requested > ceiling:
            return _failure("attempt_mission_scope_invalid", f"execution_intent.resource_request.{key}", "exceeds Mission resource authority")
    required_resources: dict[str, float] = {
        key: float(value) for key, value in resource_request.items()
    }
    required_resources["vcpu_hours"] = (
        float(resource_request["vcpu"])
        * float(resource_request["timeout_seconds"])
        / 3600.0
    )
    vcpu_hour_ceiling = authorization["resource_ceilings"].get("vcpu_hours")
    if (
        vcpu_hour_ceiling is None
        or required_resources["vcpu_hours"] > vcpu_hour_ceiling
    ):
        return _failure(
            "attempt_mission_scope_invalid",
            "execution_intent.resource_request.vcpu_hours",
            "derived worst-case vCPU-hours exceed Mission resource authority",
        )
    reserved: dict[str, float] = {}
    for reservation in bundle["reservations"]:
        if (
            reservation["session_id"] == document["session_id"]
            and reservation["status"] in {"reserved", "held"}
        ):
            kind = reservation["resource_kind"]
            reserved[kind] = reserved.get(kind, 0.0) + float(reservation["amount"])
    for key, required in required_resources.items():
        if reserved.get(key, 0.0) < required:
            return _failure(
                "attempt_reservation_incomplete",
                f"execution_intent.resource_request.{key}",
                "Session reservation does not cover the complete worst-case resource request",
            )
    created, created_failure = _timestamp(
        document["created_at"], "execution_intent.created_at"
    )
    if created_failure is not None:
        return created_failure
    expires, expires_failure = _timestamp(
        authorization["expires_at"],
        "mission_authorization.expires_at",
        nullable=True,
    )
    if expires_failure is not None:
        return expires_failure
    if expires is not None and created is not None and created >= expires:
        return _failure(
            "attempt_authorization_expired",
            "execution_intent.created_at",
            "execution intent was not created before effective authorization expiry",
        )
    return OperationResult(value=intent)


def validate_frozen_intent_binding(
    intent: ResearchSessionExecutionIntent,
    mission_bundle: MissionBundle,
) -> OperationResult[ResearchSessionExecutionIntent]:
    """Validate an already-created intent without restoring forward authority."""

    return validate_intent_against_mission(
        intent,
        mission_bundle,
        _require_forward_authority=False,
    )


def validate_attempt_timing_against_mission(
    intent: ResearchSessionExecutionIntent,
    result: ResearchAttemptResultEnvelope,
    mission_bundle: MissionBundle,
) -> OperationResult[ResearchAttemptResultEnvelope]:
    """Derive Attempt timing validity from Session and authorization state."""

    if not isinstance(intent, ResearchSessionExecutionIntent) or not isinstance(
        result, ResearchAttemptResultEnvelope
    ):
        return _failure(
            "attempt_timing_invalid",
            "attempt_timing",
            "requires validated intent and result value objects",
        )
    scoped = validate_frozen_intent_binding(intent, mission_bundle)
    if not scoped.ok:
        return _failure(
            "attempt_settlement_stale", scoped.failure.location, scoped.failure.message
        )
    bundle = mission_bundle.document
    mission = next(
        item
        for item in bundle["missions"]
        if item["mission_id"] == intent.document["mission_id"]
    )
    authorizations = [
        item
        for item in bundle["authorizations"]
        if item["authorization_id"] == mission["authorization_id"]
    ]
    if len(authorizations) != 1:
        return _failure(
            "attempt_settlement_stale",
            "execution_intent.mission_id",
            "the frozen Mission authorization is unresolved",
        )
    expires, expires_failure = _timestamp(
        authorizations[0]["expires_at"],
        "mission_authorization.expires_at",
        nullable=True,
    )
    if expires_failure is not None:
        return expires_failure
    started, started_failure = _timestamp(
        result.document["started_at"],
        "attempt_result.started_at",
        nullable=True,
    )
    if started_failure is not None:
        return started_failure
    created, created_failure = _timestamp(
        intent.document["created_at"], "execution_intent.created_at"
    )
    if created_failure is not None:
        return created_failure
    if started is not None and created is not None and started < created:
        return _failure(
            "attempt_timestamp_invalid",
            "attempt_result.started_at",
            "precedes the exact execution intent",
        )
    terminal_at = None
    if mission["fenced_at"] is not None:
        terminal_at, terminal_failure = _timestamp(
            mission["fenced_at"], "mission.fenced_at"
        )
        if terminal_failure is not None:
            return terminal_failure
    boundary = min(
        value for value in (expires, terminal_at) if value is not None
    ) if expires is not None or terminal_at is not None else None
    if boundary is not None and started is not None and started >= boundary:
        return _failure(
            "attempt_authorization_expired",
            "attempt_result.started_at",
            "Attempt did not start before its authorization or Mission terminal boundary",
        )
    finished, finished_failure = _timestamp(
        result.document["finished_at"],
        "attempt_result.finished_at",
        nullable=True,
    )
    if finished_failure is not None:
        return finished_failure
    if (
        boundary is not None
        and finished is not None
        and finished >= boundary
        and not result.document["late"]
    ):
        return _failure(
            "attempt_late_result_invalid",
            "attempt_result.late",
            "must mark output completed after its authorization or Mission terminal boundary as late evidence-only",
        )
    return OperationResult(value=result)


def validate_settlement_eligibility(
    intent: ResearchSessionExecutionIntent,
    result: ResearchAttemptResultEnvelope,
    mission_bundle: MissionBundle,
) -> OperationResult[ResearchAttemptResultEnvelope]:
    """Prove that one on-time terminal result may be semantically settled."""

    if not isinstance(intent, ResearchSessionExecutionIntent) or not isinstance(
        result, ResearchAttemptResultEnvelope
    ):
        return _failure("attempt_settlement_invalid", "settlement", "requires validated intent and result value objects")
    scoped = validate_frozen_intent_binding(intent, mission_bundle)
    if not scoped.ok:
        return _failure("attempt_settlement_stale", scoped.failure.location, scoped.failure.message)
    timed = validate_attempt_timing_against_mission(intent, result, mission_bundle)
    if not timed.ok:
        return timed
    intent_document = intent.document
    result_document = result.document
    expected = {
        "execution_intent_id": intent_document["intent_id"],
        "session_id": intent_document["session_id"],
        "semantic_intent_sha256": intent_document["semantic_intent_sha256"],
        "input_artifact_sha256": intent_document["source_tree_sha256"],
    }
    for key, wanted in expected.items():
        if result_document[key] != wanted:
            return _failure("attempt_settlement_stale", f"attempt_result.{key}", "does not match the exact frozen intent")
    if (
        result_document["lifecycle"] not in {"succeeded", "failed", "cancelled"}
        or not result_document["terminal"]
        or result_document["late"]
        or result_document["unknown_effect"]
        or result_document["settlement_state"] != "eligible"
    ):
        return _failure("attempt_settlement_invalid", "attempt_result", "late, unknown, nonterminal, or ineligible result cannot settle")
    sessions = [
        item for item in mission_bundle.document["sessions"]
        if item["session_id"] == intent_document["session_id"]
    ]
    attempt_references = [
        item
        for item in mission_bundle.document["attempt_references"]
        if item["attempt_id"] == result_document["attempt_id"]
    ]
    if (
        len(sessions) != 1
        or sessions[0]["lifecycle"] not in {"active", "held"}
        or result_document["attempt_id"] not in sessions[0]["attempt_refs"]
        or len(attempt_references) != 1
        or attempt_references[0]["result_envelope_sha256"]
        != result.digest_sha256
        or attempt_references[0]["intent_sha256"] != intent.digest_sha256
    ):
        return _failure("attempt_settlement_stale", "attempt_result.attempt_id", "Session does not bind this Workstation Attempt")
    return OperationResult(value=result)


def issue_attempt_settlement_transition(
    before_mission: MissionBundle,
    after_mission: MissionBundle,
    intent: ResearchSessionExecutionIntent,
    result: ResearchAttemptResultEnvelope,
    *,
    settlement_id: str,
    reservation_ids: Sequence[str],
) -> OperationResult[AttemptSettlementTransition]:
    """Issue proof of the sole allowed inactive Attempt settlement composition.

    The caller supplies both Mission endpoints, but the post-state is accepted
    only when it is exactly the value independently derived by appending the
    Workstation Attempt reference and settling the complete Session reservation
    vector once.  This function performs no persistence or external action.
    """

    if type(before_mission) is not MissionBundle or type(
        after_mission
    ) is not MissionBundle:
        return _failure(
            "attempt_settlement_transition_invalid",
            "settlement_transition.mission",
            "requires exact before and after Mission bundles",
        )
    if type(intent) is not ResearchSessionExecutionIntent or type(
        result
    ) is not ResearchAttemptResultEnvelope:
        return _failure(
            "attempt_settlement_transition_invalid",
            "settlement_transition",
            "requires validated intent and result value objects",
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
        return _failure(
            "attempt_settlement_transition_invalid",
            "settlement_transition.intent",
            "is not an exact contract-validated Session intent",
        )
    validated_result = validate_attempt_result_envelope(
        deep_thaw(result.document), repo_root=repo_root, intent=intent
    )
    if (
        not validated_result.ok
        or validated_result.value is None
        or validated_result.value.digest_sha256 != result.digest_sha256
    ):
        return _failure(
            "attempt_settlement_transition_invalid",
            "settlement_transition.result",
            "is not an exact contract-validated Workstation result envelope",
        )
    if not isinstance(settlement_id, str) or not settlement_id:
        return _failure(
            "attempt_settlement_transition_invalid",
            "settlement_transition.settlement_id",
            "must be a non-empty settlement identity",
        )
    try:
        wanted_reservations = tuple(reservation_ids)
    except TypeError:
        wanted_reservations = ()
    if (
        not wanted_reservations
        or any(
            not isinstance(value, str) or not value
            for value in wanted_reservations
        )
        or len(set(wanted_reservations)) != len(wanted_reservations)
    ):
        return _failure(
            "attempt_settlement_transition_invalid",
            "settlement_transition.reservation_ids",
            "must be a non-empty unique sequence",
        )

    # Local imports preserve the incumbent Mission module as the sole owner of
    # topology and accounting transitions without creating an import cycle.
    from .mission_model import (
        append_workstation_attempt_reference,
        settle_session_once,
        validate_mission_bundle,
    )

    for label, bundle in (
        ("before_mission", before_mission),
        ("after_mission", after_mission),
    ):
        validated_bundle = validate_mission_bundle(deep_thaw(bundle.document))
        if (
            not validated_bundle.ok
            or validated_bundle.value is None
            or validated_bundle.value.digest_sha256 != bundle.digest_sha256
        ):
            return _failure(
                "attempt_settlement_transition_invalid",
                f"settlement_transition.{label}",
                "is not an exact validated Mission bundle",
            )

    scoped = validate_frozen_intent_binding(intent, before_mission)
    if not scoped.ok:
        return OperationResult(value=None, failure=scoped.failure)
    timed = validate_attempt_timing_against_mission(intent, result, before_mission)
    if not timed.ok:
        return OperationResult(value=None, failure=timed.failure)

    bound = append_workstation_attempt_reference(before_mission, intent, result)
    if not bound.ok:
        return OperationResult(value=None, failure=bound.failure)
    eligible = validate_settlement_eligibility(intent, result, bound.value)
    if not eligible.ok:
        return OperationResult(value=None, failure=eligible.failure)
    derived = settle_session_once(
        bound.value,
        intent,
        result,
        settlement_id=settlement_id,
        reservation_ids=wanted_reservations,
    )
    if not derived.ok:
        return OperationResult(value=None, failure=derived.failure)
    if (
        derived.value.digest_sha256 != after_mission.digest_sha256
        or canonical_json_bytes(derived.value.document)
        != canonical_json_bytes(after_mission.document)
    ):
        return _failure(
            "attempt_settlement_transition_mismatch",
            "settlement_transition.after_mission",
            "caller-supplied post-state is not the exact derived settlement state",
        )

    mapping = _settlement_transition_mapping(
        before_mission=before_mission,
        after_mission=after_mission,
        intent=intent,
        result=result,
        settlement_id=settlement_id,
        reservation_ids=wanted_reservations,
        mathematical_effect="none",
        adapter_state="inactive",
    )
    transition_sha256 = _sha256(canonical_json_bytes(mapping))
    transition = AttemptSettlementTransition(
        before_mission=before_mission,
        after_mission=after_mission,
        intent=intent,
        result=result,
        settlement_id=settlement_id,
        reservation_ids=wanted_reservations,
        transition_sha256=transition_sha256,
        _issuer_token=_SETTLEMENT_TRANSITION_ISSUER_TOKEN,
        _issuer_seal=_settlement_transition_seal(mapping, transition_sha256),
    )
    return OperationResult(
        value=transition,
        metrics={
            "adapter_state": "inactive",
            "mathematical_effect": "none",
            "settlement_transition_verified": True,
        },
    )


def inactive_outbox_record(intent: ResearchSessionExecutionIntent) -> InactiveOutboxRecord:
    """Render an explicitly non-deliverable pre-cutover outbox record."""

    return InactiveOutboxRecord(
        record_id=f"outbox.{intent.document['intent_id']}",
        intent_id=intent.document["intent_id"],
        intent_sha256=intent.digest_sha256,
    )


def inactive_inbox_record(result: ResearchAttemptResultEnvelope) -> InactiveInboxRecord:
    """Render an explicitly non-deliverable pre-cutover result reference."""

    document = result.document
    settlement = (
        "blocked_unknown"
        if document["lifecycle"] == "unknown"
        else "evidence_only"
        if document["late"]
        else document["settlement_state"]
    )
    return InactiveInboxRecord(
        record_id=f"inbox.{document['attempt_id']}",
        attempt_id=document["attempt_id"],
        result_sha256=result.digest_sha256,
        state="inactive",
        semantic_settlement=settlement,
    )
