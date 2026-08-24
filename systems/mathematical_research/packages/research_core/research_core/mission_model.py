"""Closed, proof-neutral Mission topology and accounting control model.

This module deliberately has no repository writer, scheduler, provider adapter,
or canonical-state authority.  It validates synthetic Mission documents and
returns deeply immutable value objects for bounded autonomous research control.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from threading import RLock
from typing import Any, Mapping, Sequence

from .context_manifest import (
    context_manifest_schema_digest,
    validate_context_manifest_document,
)
from .json_support import canonical_json_bytes, loads_strict_json_object
from .research_model import (
    CONTEXT_RENDERER_CONTRACT_VERSION,
    OperationFailure,
    OperationResult,
    deep_freeze,
    deep_thaw,
)
from .research_semantics import (
    AttentionTransition,
    ResolutionRequirementKind,
    SessionFunction,
    SessionTopology,
    StrategyDecisionClass,
    clears_requirement,
)


MISSION_MODEL_SCHEMA_VERSION = 6
SUCCESSOR_MISSION_OBJECTIVE = (
    "Advance the Riemann Hypothesis frontier through the highest-value "
    "mathematically credible work available: select the next question, "
    "delegate adaptively when independent work helps, preserve and interpret "
    "useful results, revise Strategy from what was learned, and commit a "
    "concise truthful Continuation Checkpoint."
)
_SQLITE_INTEGER_MAX = (1 << 63) - 1
_MISSION_TRANSITION_ISSUER_TOKEN = object()
_MISSION_TRANSITION_ISSUER_SECRET = os.urandom(32)
_MISSION_VALIDATION_SUCCESS_CACHE_MAX_ENTRIES = 8
_MISSION_VALIDATION_SUCCESS_CACHE: OrderedDict[
    tuple[int, str, str, bytes], tuple[str, Mapping[str, Any]]
] = OrderedDict()
_MISSION_VALIDATION_SUCCESS_CACHE_LOCK = RLock()

_BUNDLE_KEYS = {
    "schema_version",
    "kind",
    "authority_class",
    "coordination_mode",
    "project_id",
    "coordination_epoch",
    "evaluated_at",
    "effective_authorization_id",
    "authorizations",
    "missions",
    "branches",
    "strategies",
    "contexts",
    "sessions",
    "candidates",
    "reservations",
    "holds",
    "attempt_references",
    "settlements",
}
_AUTHORIZATION_KEYS = {
    "authorization_id",
    "project_id",
    "coordination_epoch",
    "authorization_revision",
    "control_revision",
    "mode",
    "parent_authorization_id",
    "authority_source_ref",
    "allowed_program_ids",
    "allowed_branch_ids",
    "allowed_actions",
    "allowed_tools",
    "allowed_execution_profiles",
    "allowed_security_classifications",
    "allowed_network_scopes",
    "resource_ceilings",
    "allow_no_program",
    "expires_at",
}
_EXECUTION_PROFILE_KEYS = {
    "provider_id",
    "provider_profile",
    "model_profile",
    "reasoning_effort",
}
_CONTEXT_RESOURCE_CEILINGS = {
    "context_utf8_bytes",
    "context_references",
    "context_attachment_count",
    "context_attachment_bytes",
}
MISSION_SUPPORT_SESSION_FUNCTIONS = frozenset(
    {
        SessionFunction.NORMALIZATION,
        SessionFunction.COLLISION,
        SessionFunction.SOURCE_WORK,
        SessionFunction.REVIEW,
        SessionFunction.RECOMBINATION,
        SessionFunction.SYNTHESIS,
        SessionFunction.STRATEGY_WORK,
        SessionFunction.ADMISSION_CASE,
        SessionFunction.ADMISSION_REVIEW,
        SessionFunction.ADMISSION_DECISION,
        SessionFunction.CALIBRATION,
    }
)
BRANCH_WORK_SESSION_FUNCTIONS = frozenset(SessionFunction).difference(
    MISSION_SUPPORT_SESSION_FUNCTIONS
)
if (
    MISSION_SUPPORT_SESSION_FUNCTIONS.intersection(BRANCH_WORK_SESSION_FUNCTIONS)
    or MISSION_SUPPORT_SESSION_FUNCTIONS.union(BRANCH_WORK_SESSION_FUNCTIONS)
    != frozenset(SessionFunction)
):
    raise RuntimeError("Session topology/function partition is not closed")

CONTROLLER_ONLY_SESSION_FUNCTIONS = frozenset(
    {
        SessionFunction.STRATEGY_WORK,
        SessionFunction.ADMISSION_CASE,
        SessionFunction.ADMISSION_REVIEW,
        SessionFunction.ADMISSION_DECISION,
    }
)
STRATEGY_READY_SESSION_FUNCTIONS = frozenset(SessionFunction).difference(
    CONTROLLER_ONLY_SESSION_FUNCTIONS
)
if (
    CONTROLLER_ONLY_SESSION_FUNCTIONS.intersection(
        STRATEGY_READY_SESSION_FUNCTIONS
    )
    or CONTROLLER_ONLY_SESSION_FUNCTIONS.union(
        STRATEGY_READY_SESSION_FUNCTIONS
    )
    != frozenset(SessionFunction)
):
    raise RuntimeError("Strategy-ready/controller-only function partition is not closed")


def session_function_allowed_for_topology(
    topology: SessionTopology | str,
    function: SessionFunction | str,
) -> bool:
    """Return the sole closed topology/function ownership decision."""

    try:
        exact_topology = SessionTopology(topology)
        exact_function = SessionFunction(function)
    except (TypeError, ValueError):
        return False
    owners = (
        BRANCH_WORK_SESSION_FUNCTIONS
        if exact_topology is SessionTopology.BRANCH_WORK
        else MISSION_SUPPORT_SESSION_FUNCTIONS
    )
    return exact_function in owners
_MISSION_KEYS = {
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
}
_LEGACY_MISSION_KEYS = _MISSION_KEYS | {"unresolved_decision_bundle_ceiling"}
_SUCCESSOR_MISSION_KEYS = _MISSION_KEYS | {"purpose", "execution_policy"}
_LEGACY_SUCCESSOR_MISSION_KEYS = _LEGACY_MISSION_KEYS | {
    "purpose",
    "execution_policy",
}
_SUCCESSOR_MISSION_CONTRACT_KEYS = {"purpose", "execution_policy"}
_SUCCESSOR_MISSION_PURPOSE_KEYS = {
    "objective",
    "proof_standard",
    "non_goals",
    "closeout_conditions",
}
_SUCCESSOR_MISSION_CLOSEOUT_KEYS = {
    "strategy_mission_continuation",
    "semantic_effect",
}
_SUCCESSOR_MISSION_EXECUTION_POLICY_KEYS = {
    "provider",
    "model",
    "reasoning_effort",
    "model_fallback",
    "baseline_capabilities",
    "selected_local_roots",
    "network",
    "filesystem",
    "automatic_installation",
}
_SUCCESSOR_MISSION_NETWORK_KEYS = {
    "public_egress",
    "secretless",
    "credential_inheritance",
    "denied_destinations",
}
_SUCCESSOR_MISSION_FILESYSTEM_KEYS = {
    "release_access",
    "goal_workspace",
    "protected_credentials_access",
}
_SUCCESSOR_MISSION_LOCAL_ROOT_KEYS = {"id", "release_relative_path"}
_BRANCH_KEYS = {
    "branch_id",
    "revision",
    "project_id",
    "coordination_epoch",
    "current_strategy_id",
    "current_disposition",
    "disposition_actor_kind",
    "lifecycle",
}
_STRATEGY_KEYS = {
    "strategy_id",
    "revision",
    "mission_id",
    "branch_id",
    "is_current",
    "lifecycle",
    "branch_revision",
    "attention_state",
    "decision_capsule",
    "decision_capsule_sha256",
}
_READY_UNIT_KEYS = {
    "unit_kind",
    "exact_reference",
    "question",
    "decisive_discriminator",
    "expected_decision_consequence",
    "stop_or_reconsideration_condition",
    "output_contract_sha256",
    "resolution_requirement_ref",
}
_ELIGIBILITY_ITEM_KEYS = {"unit_kind", "exact_reference", "status", "basis"}
_SUCCESSOR_MAPPING_KEYS = {"successor_target", "changed_leverage"}
_DECISION_CAPSULE_KEYS = {
    "decision_class",
    "attention_transition",
    "selected_action",
    "selected_ready_unit",
    "exact_no_unit_reason",
    "concise_rationale",
    "evidence_basis",
    "eligibility_frontier",
    "successor_mapping",
}
_CONTEXT_KEYS = {
    "context_id",
    "revision",
    "project_id",
    "coordination_epoch",
    "canonical_baseline_sha256",
    "program_revision",
    "explicit_no_program",
    "branch_id",
    "branch_revision",
    "strategy_id",
    "strategy_revision",
    "mission_id",
    "mission_revision",
    "planned_session_digest",
    "topology",
    "session_function",
    "ready_unit_digest",
    "support_function",
    "input_references",
    "resolution_requirement_ref",
    "context_manifest",
    "context_manifest_sha256",
    "context_packet",
    "prompt_input_assessment",
    "prompt_input_assessment_sha256",
}
_LEGACY_SESSION_KEYS = {
    "session_id",
    "revision",
    "context_id",
    "project_id",
    "coordination_epoch",
    "canonical_baseline_sha256",
    "program_revision",
    "explicit_no_program",
    "branch_id",
    "branch_revision",
    "strategy_id",
    "strategy_revision",
    "mission_id",
    "mission_revision",
    "authorization_id",
    "authorization_revision",
    "control_revision",
    "requested_action",
    "role",
    "question",
    "output_contract_sha256",
    "planned_session_digest",
    "candidate_revisions",
    "explicit_no_candidate",
    "lifecycle",
    "attempt_refs",
    "semantic_outcome_binding",
    "topology",
    "session_function",
    "ready_unit_digest",
    "support_function",
    "input_references",
    "resolution_requirement_ref",
    "context_revision",
    "context_manifest_sha256",
    "context_packet_sha256",
    "context_packet_byte_length",
    "context_renderer_contract_version",
    "prompt_input_assessment_sha256",
}
_CURRENT_SESSION_KEYS = _LEGACY_SESSION_KEYS | {
    "attempt_policy",
    "execution_chain",
    "execution_chain_sha256",
}
_ATTEMPT_POLICY_KEYS = {
    "schema_version",
    "max_attempts",
    "retryable_termination_classes",
}
_EXECUTION_CHAIN_ENTRY_KEYS = {"attempt_id", "current_disposition"}
_CURRENT_DISPOSITION_KEYS = {
    "disposition_id",
    "disposition_sha256",
    "action",
    "termination_observation_sha256",
}
CURRENT_ATTEMPT_DISPOSITION_ACTIONS = frozenset(
    {
        "blocked_unknown",
        "retry_authorized",
        "semantic_pending",
        "terminal_operational",
    }
)
CURRENT_ATTEMPT_TERMINATION_CLASSES = frozenset(
    {
        "provider_succeeded",
        "provider_failed",
        "provider_cancelled",
        "cancelled_before_effect",
        "provider_rejected_before_effect",
        "fenced_before_effect",
        "fenced_after_effect",
        "unknown_effect",
    }
)
CURRENT_PEAK_RESOURCE_KINDS = (
    "disk_mb",
    "memory_mb",
    "timeout_seconds",
    "vcpu",
)
CURRENT_CUMULATIVE_RESOURCE_KINDS = (
    "attempt_count",
    "output_bytes",
    "retained_disk_mb",
    "runtime_seconds",
    "vcpu_seconds",
)
CURRENT_ATTEMPT_RESOURCE_KINDS = tuple(
    sorted(CURRENT_PEAK_RESOURCE_KINDS + CURRENT_CUMULATIVE_RESOURCE_KINDS)
)
_CONTEXT_PACKET_KEYS = {
    "profile",
    "renderer_contract_version",
    "sha256",
    "byte_length",
    "media_type",
    "encoding",
}
_PROMPT_INPUT_ASSESSMENT_KEYS = {
    "provider_id",
    "provider_profile",
    "model_profile",
    "reasoning_effort",
    "provider_input_capability_sha256",
    "prompt_digest",
    "prompt_byte_length",
    "prompt_transport",
    "prompt_measurement_profile",
    "measured_units",
    "fits",
}
_PROMPT_INPUT_ASSESSMENT_SCHEMA = (
    "wc.research_attempt_prompt_input_assessment.v2"
)
_INPUT_REFERENCE_KEYS = {"kind", "identity", "revision"}
_EVIDENCE_INPUT_REFERENCE_KEYS = {
    "kind",
    "identity",
    "revision",
    "digest_sha256",
    "closure_id",
    "closure_digest",
    "blob_sha256",
    "blob_byte_length",
}
_SEMANTIC_OUTCOME_BINDING_KEYS = {
    "kind",
    "outcome_class",
    "semantic_output_kind",
    "semantic_output_id",
    "semantic_output_digest",
    "source_mission_bundle_digest",
    "session_id",
    "session_plan_digest",
    "context_id",
    "context_digest",
    "context_manifest_sha256",
    "attempt_id",
    "result_digest",
    "finished_at",
    "evidence_id",
    "evidence_revision",
    "evidence_payload_digest",
    "closure_id",
    "closure_digest",
    "blob_sha256",
    "blob_byte_length",
    "evidence_read_authorization_sha256",
    "observed_project_commit",
    "observed_root_digest",
    "canonical_effect",
    "mathematical_effect",
}
_RESOLUTION_REQUIREMENT_REF_KEYS = {
    "relation_id",
    "requirement_evidence_id",
    "requirement_revision",
    "requirement_kind",
}
_CANDIDATE_KEYS = {
    "schema_version",
    "kind",
    "contract_schema_sha256",
    "candidate_id",
    "revision",
    "previous_revision",
    "branch_id",
    "producing_session_id",
    "producing_attempt_id",
    "author",
    "lifecycle",
    "exact_statement",
    "claimed_scope",
    "domain",
    "objects",
    "hypotheses",
    "normalizations",
    "argument_steps",
    "dependencies",
    "component_evidence_refs",
    "objections",
    "gaps",
    "circularity_risks",
    "smallest_falsifier",
    "genealogy",
    "non_inferences",
    "full_rh_case",
    "evidence_closure",
    "created_at",
    "authority_class",
    "canonical_effect",
    "admission_state",
}
_CANDIDATE_REVISION_KEYS = {"candidate_id", "revision"}
_RESERVATION_KEYS = {
    "reservation_id",
    "session_id",
    "resource_kind",
    "amount",
    "status",
    "attempt_id",
}
_HOLD_KEYS = {"hold_id", "session_id", "reason", "status"}
_SETTLEMENT_KEYS = {
    "settlement_id",
    "session_id",
    "reservation_ids",
    "attempt_id",
    "execution_intent_id",
    "coordination_epoch",
    "authorization_revision",
    "control_revision",
    "mission_revision",
    "strategy_revision",
    "branch_revision",
    "session_revision",
    "result_envelope_sha256",
    "outcome",
    "semantic_intent_sha256",
}
_LEGACY_ATTEMPT_REFERENCE_KEYS = {
    "attempt_id",
    "session_id",
    "session_revision",
    "execution_intent_id",
    "intent_sha256",
    "result_envelope_sha256",
    "semantic_intent_sha256",
    "input_artifact_sha256",
    "attempt_owner",
    "observed_lifecycle",
}
_CURRENT_ATTEMPT_REFERENCE_KEYS = {
    "contract_version",
    "attempt_id",
    "session_id",
    "session_revision",
    "execution_intent_id",
    "intent_sha256",
    "allocation_id",
    "allocation_sha256",
    "attempt_chain_id",
    "attempt_sequence",
    "previous_attempt_id",
    "fence_id",
    "fence_sha256",
    "intent_binding_digest",
    "journal_record_sha256",
    "staged_inventory_sha256",
    "prepared_receipt_sha256",
    "journal_schema_version",
    "attempt_owner",
}
_ATOMIC_KEYS = {"context", "session", "reservations"}


class _MissionContractError(ValueError):
    def __init__(self, code: str, location: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.location = location
        self.message = message


@dataclass(frozen=True, slots=True)
class MissionBundle:
    """One validated, deeply immutable synthetic Mission-state document."""

    document: Mapping[str, Any]
    digest_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self.digest_sha256 != _sha256(canonical_json_bytes(self.document)):
            raise ValueError("Mission bundle digest does not match its document")


class MissionTransitionKind(str, Enum):
    REVISE_STRATEGY = "revise_strategy"
    REGISTER_CANDIDATE_REVISION = "register_candidate_revision"
    RECORD_SESSION_SEMANTIC_OUTCOME = "record_session_semantic_outcome"
    CREATE_PLANNED_SESSION = "create_planned_session"
    ACTIVATE_PLANNED_SESSION = "activate_planned_session"
    FENCE_MISSION = "fence_mission"
    CLOSE_MISSION = "close_mission"


class MissionFenceReason(str, Enum):
    """Closed reasons that make an inactive Mission permanently ineffective."""

    EXPIRED = "expired"
    REVOKED = "revoked"
    SUPERSEDED = "superseded"


@dataclass(frozen=True, slots=True)
class MissionStateTransitionCertificate:
    """Module-issued proof of one exact inactive Mission state transition."""

    before_mission: MissionBundle
    after_mission: MissionBundle
    transition_kind: MissionTransitionKind
    parameters: Mapping[str, Any]
    transition_sha256: str
    mathematical_effect: str = "none"
    adapter_state: str = "inactive"
    _issuer_token: object = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._issuer_token is not _MISSION_TRANSITION_ISSUER_TOKEN:
            raise ValueError(
                "Mission state transitions are issued only by "
                "issue_mission_state_transition"
            )
        object.__setattr__(self, "transition_kind", MissionTransitionKind(self.transition_kind))
        object.__setattr__(self, "parameters", deep_freeze(self.parameters))
        self._verify_value_bindings()
        expected_digest = _sha256(canonical_json_bytes(self.to_mapping()))
        if not hmac.compare_digest(self.transition_sha256, expected_digest):
            raise ValueError("Mission state transition digest is stale")
        expected_seal = _mission_transition_seal(
            self.to_mapping(), self.transition_sha256
        )
        if not hmac.compare_digest(self._issuer_seal, expected_seal):
            raise ValueError("Mission state transition issuer binding is stale")

    def _verify_value_bindings(self) -> None:
        if type(self.before_mission) is not MissionBundle or type(
            self.after_mission
        ) is not MissionBundle:
            raise TypeError("Mission transition requires exact MissionBundle values")
        for bundle in (self.before_mission, self.after_mission):
            if _sha256(canonical_json_bytes(bundle.document)) != bundle.digest_sha256:
                raise ValueError("Mission transition contains a stale MissionBundle")
        if self.mathematical_effect != "none" or self.adapter_state != "inactive":
            raise ValueError("Mission transition remains inactive and proof-neutral")

    def to_mapping(self) -> Mapping[str, Any]:
        return _mission_transition_mapping(
            before_mission=self.before_mission,
            after_mission=self.after_mission,
            transition_kind=self.transition_kind,
            parameters=self.parameters,
            mathematical_effect=self.mathematical_effect,
            adapter_state=self.adapter_state,
        )

    def verify_issued(self) -> None:
        """Reject construction, replacement, or nested bundle tampering."""

        if type(self) is not MissionStateTransitionCertificate:
            raise ValueError("Mission transition subclasses have no authority")
        self._verify_value_bindings()
        expected_digest = _sha256(canonical_json_bytes(self.to_mapping()))
        expected_seal = _mission_transition_seal(
            self.to_mapping(), expected_digest
        )
        if (
            self._issuer_token is not _MISSION_TRANSITION_ISSUER_TOKEN
            or not hmac.compare_digest(self.transition_sha256, expected_digest)
            or not hmac.compare_digest(self._issuer_seal, expected_seal)
        ):
            raise ValueError("Mission transition was not issued by the Mission model")


@dataclass(frozen=True, slots=True)
class AtomicSessionCreation:
    context: Mapping[str, Any]
    session: Mapping[str, Any]
    reservations: tuple[Mapping[str, Any], ...]
    digest_sha256: str
    _composed_context: object | None = field(
        default=None, repr=False, compare=False
    )
    _research_control_snapshot: object | None = field(
        default=None, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        object.__setattr__(self, "context", deep_freeze(self.context))
        object.__setattr__(self, "session", deep_freeze(self.session))
        object.__setattr__(
            self,
            "reservations",
            tuple(deep_freeze(item) for item in self.reservations),
        )
        if self._research_control_snapshot is not None:
            from .workspace_store import ResearchControlStoreSnapshot

            if type(self._research_control_snapshot) is not ResearchControlStoreSnapshot:
                raise TypeError(
                    "atomic Session creation requires an exact store-issued "
                    "research-control snapshot"
                )
            self._research_control_snapshot.verify_issued()
        material = {
            "context": deep_thaw(self.context),
            "session": deep_thaw(self.session),
            "reservations": [deep_thaw(item) for item in self.reservations],
        }
        if self.digest_sha256 != _sha256(canonical_json_bytes(material)):
            raise ValueError("atomic Session creation digest does not match its payload")


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _mission_transition_mapping(
    *,
    before_mission: MissionBundle,
    after_mission: MissionBundle,
    transition_kind: MissionTransitionKind,
    parameters: Mapping[str, Any],
    mathematical_effect: str,
    adapter_state: str,
) -> Mapping[str, Any]:
    return {
        "kind": "mission_state_transition_certificate",
        "transition_kind": transition_kind.value,
        "parameters": deep_thaw(parameters),
        "before_mission_sha256": before_mission.digest_sha256,
        "after_mission_sha256": after_mission.digest_sha256,
        "project_id": before_mission.document["project_id"],
        "coordination_epoch": before_mission.document["coordination_epoch"],
        "mathematical_effect": mathematical_effect,
        "adapter_state": adapter_state,
    }


def _mission_transition_seal(
    mapping: Mapping[str, Any], transition_sha256: str
) -> str:
    return hmac.new(
        _MISSION_TRANSITION_ISSUER_SECRET,
        canonical_json_bytes(
            {
                "transition": deep_thaw(mapping),
                "transition_sha256": transition_sha256,
            }
        ),
        hashlib.sha256,
    ).hexdigest()


def _error(code: str, location: str, message: str) -> _MissionContractError:
    return _MissionContractError(code, location, message)


def _failure(exc: _MissionContractError) -> OperationResult[Any]:
    return OperationResult(
        value=None,
        failure=OperationFailure(exc.code, exc.location, exc.message),
    )


def _mapping(value: Any, location: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise _error("mission_contract_invalid", location, "must be an object")
    return value


def _sequence(value: Any, location: str) -> Sequence[Any]:
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        raise _error("mission_contract_invalid", location, "must be an array")
    return value


def _exact(value: Mapping[str, Any], keys: set[str], location: str) -> None:
    missing = sorted(keys - set(value))
    extra = sorted(set(value) - keys)
    if missing or extra:
        raise _error(
            "mission_contract_invalid",
            location,
            f"closed object mismatch; missing={missing}, extra={extra}",
        )


def _string(value: Any, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _error("mission_contract_invalid", location, "must be a non-empty string")
    return value


def _positive_int(value: Any, location: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise _error("mission_contract_invalid", location, "must be a positive integer")
    return value


def _sha(value: Any, location: str) -> str:
    text = _string(value, location)
    if len(text) != 64 or any(ch not in "0123456789abcdef" for ch in text):
        raise _error("mission_contract_invalid", location, "must be a lowercase SHA-256")
    return text


def _unique_strings(value: Any, location: str) -> tuple[str, ...]:
    items = tuple(_string(item, f"{location}[{index}]") for index, item in enumerate(_sequence(value, location)))
    if len(items) != len(set(items)):
        raise _error("mission_contract_invalid", location, "contains duplicate values")
    return items


def successor_mission_contract(
    contract: Mapping[str, Any] | None = None,
    *,
    selected_local_roots: Sequence[Mapping[str, Any]] = (),
) -> Mapping[str, Any]:
    """Build or validate the one direct successor Mission-owned contract.

    The durable purpose and fixed baseline execution policy are exact.  A later
    Mission revision may deliberately select local, read-only capability roots,
    but each selection remains a closed release-relative value rather than an
    ambient skill/plugin discovery path.  Calling with no ``contract`` builds
    the current contract; calling with one validates and canonicalizes it.
    """

    if contract is None:
        roots_input: Any = selected_local_roots
    else:
        if selected_local_roots:
            raise _error(
                "successor_mission_contract_invalid",
                "selected_local_roots",
                "cannot override roots while validating a persisted contract",
            )
        persisted = _mapping(contract, "successor_mission_contract")
        _exact(
            persisted,
            _SUCCESSOR_MISSION_CONTRACT_KEYS,
            "successor_mission_contract",
        )
        purpose = _mapping(
            persisted["purpose"],
            "successor_mission_contract.purpose",
        )
        _exact(
            purpose,
            _SUCCESSOR_MISSION_PURPOSE_KEYS,
            "successor_mission_contract.purpose",
        )
        closeout = _mapping(
            purpose["closeout_conditions"],
            "successor_mission_contract.purpose.closeout_conditions",
        )
        _exact(
            closeout,
            _SUCCESSOR_MISSION_CLOSEOUT_KEYS,
            "successor_mission_contract.purpose.closeout_conditions",
        )
        policy = _mapping(
            persisted["execution_policy"],
            "successor_mission_contract.execution_policy",
        )
        _exact(
            policy,
            _SUCCESSOR_MISSION_EXECUTION_POLICY_KEYS,
            "successor_mission_contract.execution_policy",
        )
        network = _mapping(
            policy["network"],
            "successor_mission_contract.execution_policy.network",
        )
        _exact(
            network,
            _SUCCESSOR_MISSION_NETWORK_KEYS,
            "successor_mission_contract.execution_policy.network",
        )
        filesystem = _mapping(
            policy["filesystem"],
            "successor_mission_contract.execution_policy.filesystem",
        )
        _exact(
            filesystem,
            _SUCCESSOR_MISSION_FILESYSTEM_KEYS,
            "successor_mission_contract.execution_policy.filesystem",
        )
        roots_input = policy["selected_local_roots"]

    normalized_roots: list[Mapping[str, str]] = []
    root_ids: set[str] = set()
    root_paths: set[str] = set()
    for index, raw_root in enumerate(
        _sequence(roots_input, "successor_mission_contract.execution_policy.selected_local_roots")
    ):
        location = (
            "successor_mission_contract.execution_policy."
            f"selected_local_roots[{index}]"
        )
        root = _mapping(raw_root, location)
        _exact(root, _SUCCESSOR_MISSION_LOCAL_ROOT_KEYS, location)
        root_id = _string(root["id"], f"{location}.id")
        relative_path = _string(
            root["release_relative_path"],
            f"{location}.release_relative_path",
        )
        path_parts = relative_path.split("/")
        if (
            relative_path.startswith("/")
            or "\\" in relative_path
            or any(part in {"", ".", ".."} for part in path_parts)
        ):
            raise _error(
                "successor_mission_contract_invalid",
                f"{location}.release_relative_path",
                "must be one canonical path strictly relative to the immutable release",
            )
        if root_id in root_ids or relative_path in root_paths:
            raise _error(
                "successor_mission_contract_invalid",
                location,
                "selected local root ids and release-relative paths must be unique",
            )
        root_ids.add(root_id)
        root_paths.add(relative_path)
        normalized_roots.append(
            {"id": root_id, "release_relative_path": relative_path}
        )

    expected = {
        "purpose": {
            "objective": SUCCESSOR_MISSION_OBJECTIVE,
            "proof_standard": (
                "A genuinely correct, novel, self-contained, independently "
                "checkable proof or disproof of the Riemann Hypothesis whose "
                "exact statement, dependencies, derivation, assumptions, and "
                "verification package withstand independent reconstruction; "
                "computation, model confidence, repeated agreement, or system "
                "state cannot establish it."
            ),
            "non_goals": [
                (
                    "Claiming a theorem from finite moments, bounded-degree "
                    "tests, floating-point evidence, model agreement, or a "
                    "green verification target."
                ),
                "Reusing PatchProof's code-patch semantics.",
                (
                    "Owning public answer synthesis, repo retrieval, or "
                    "Protocol Runner execution."
                ),
                "Treating the system as an automated theorem prover.",
                (
                    "Requiring research operator to act as the mathematical strategist or "
                    "routine proof reviewer, or treating AI agreement as a "
                    "substitute for checkable mathematics."
                ),
                (
                    "Treating an immortal process, unattended daemon, completed "
                    "Goal, worker count, artifact count, or infrastructure "
                    "qualification as research success."
                ),
            ],
            "closeout_conditions": {
                "strategy_mission_continuation": "closeout",
                "semantic_effect": (
                    "Closeout is a Strategy-owned coordination decision; it "
                    "does not establish proof, disproof, Admission, or research "
                    "success."
                ),
            },
        },
        "execution_policy": {
            "provider": "openai",
            "model": "gpt-5.6-sol",
            "reasoning_effort": "ultra",
            "model_fallback": False,
            "baseline_capabilities": [
                "rh_mission",
                "shell",
                "web_search",
                "native_delegation",
            ],
            "selected_local_roots": normalized_roots,
            "network": {
                "public_egress": True,
                "secretless": True,
                "credential_inheritance": False,
                "denied_destinations": [
                    "loopback",
                    "private_internal",
                    "link_local",
                    "cloud_metadata",
                ],
            },
            "filesystem": {
                "release_access": "read_only",
                "goal_workspace": "fresh_private_writable",
                "protected_credentials_access": "denied",
            },
            "automatic_installation": False,
        },
    }
    if contract is not None and canonical_json_bytes(persisted) != canonical_json_bytes(expected):
        raise _error(
            "successor_mission_contract_invalid",
            "successor_mission_contract",
            "persisted purpose or execution policy differs from the successor Mission contract",
        )
    return deep_freeze(expected)


def _unique_records(
    value: Any, *, location: str, keys: set[str], identity_key: str
) -> tuple[Mapping[str, Any], ...]:
    records: list[Mapping[str, Any]] = []
    identities: set[str] = set()
    for index, item in enumerate(_sequence(value, location)):
        record = _mapping(item, f"{location}[{index}]")
        _exact(record, keys, f"{location}[{index}]")
        identity = _string(record.get(identity_key), f"{location}[{index}].{identity_key}")
        if identity in identities:
            raise _error("mission_identity_collision", location, f"duplicate {identity_key} {identity!r}")
        identities.add(identity)
        records.append(record)
    return tuple(records)


def _unique_mission_records(
    value: Any, *, location: str
) -> tuple[Mapping[str, Any], ...]:
    """Accept historical Mission shapes plus the direct successor extension."""

    records: list[Mapping[str, Any]] = []
    identities: set[str] = set()
    for index, item in enumerate(_sequence(value, location)):
        item_location = f"{location}[{index}]"
        record = _mapping(item, item_location)
        keys = set(record)
        allowed_shapes = (
            _MISSION_KEYS,
            _LEGACY_MISSION_KEYS,
            _SUCCESSOR_MISSION_KEYS,
            _LEGACY_SUCCESSOR_MISSION_KEYS,
        )
        if keys not in allowed_shapes:
            missing = sorted(_MISSION_KEYS - keys)
            extra = sorted(keys - _LEGACY_SUCCESSOR_MISSION_KEYS)
            raise _error(
                "mission_contract_invalid",
                item_location,
                "Mission is neither a historical nor direct successor closed shape; "
                f"missing={missing}, extra={extra}",
            )
        if keys in (_SUCCESSOR_MISSION_KEYS, _LEGACY_SUCCESSOR_MISSION_KEYS):
            successor_mission_contract(
                {
                    "purpose": record["purpose"],
                    "execution_policy": record["execution_policy"],
                }
            )
        identity = _string(record.get("mission_id"), f"{item_location}.mission_id")
        if identity in identities:
            raise _error(
                "mission_identity_collision",
                location,
                f"duplicate mission_id {identity!r}",
            )
        identities.add(identity)
        records.append(record)
    return tuple(records)


def _session_contract_generation(
    session: Mapping[str, Any], location: str
) -> str:
    keys = set(session)
    if keys == _CURRENT_SESSION_KEYS:
        return "current"
    if keys == _LEGACY_SESSION_KEYS:
        return "legacy"
    missing_current = sorted(_CURRENT_SESSION_KEYS - keys)
    extra_current = sorted(keys - _CURRENT_SESSION_KEYS)
    raise _error(
        "mission_contract_invalid",
        location,
        "Session is neither the exact legacy nor current closed shape; "
        f"current_missing={missing_current}, current_extra={extra_current}",
    )


def _unique_session_records(
    value: Any, *, location: str
) -> tuple[Mapping[str, Any], ...]:
    records: list[Mapping[str, Any]] = []
    identities: set[str] = set()
    for index, item in enumerate(_sequence(value, location)):
        item_location = f"{location}[{index}]"
        record = _mapping(item, item_location)
        _session_contract_generation(record, item_location)
        identity = _string(record.get("session_id"), f"{item_location}.session_id")
        if identity in identities:
            raise _error(
                "mission_identity_collision",
                location,
                f"duplicate session_id {identity!r}",
            )
        identities.add(identity)
        records.append(record)
    return tuple(records)


def _attempt_reference_generation(
    reference: Mapping[str, Any], location: str
) -> str:
    keys = set(reference)
    if keys == _CURRENT_ATTEMPT_REFERENCE_KEYS:
        return "current"
    if keys == _LEGACY_ATTEMPT_REFERENCE_KEYS:
        return "legacy"
    raise _error(
        "mission_contract_invalid",
        location,
        "Attempt reference is neither the exact legacy result projection nor current PREPARED identity",
    )


def _unique_attempt_reference_records(
    value: Any, *, location: str
) -> tuple[Mapping[str, Any], ...]:
    records: list[Mapping[str, Any]] = []
    identities: set[str] = set()
    for index, item in enumerate(_sequence(value, location)):
        item_location = f"{location}[{index}]"
        reference = _mapping(item, item_location)
        _attempt_reference_generation(reference, item_location)
        identity = _string(
            reference.get("attempt_id"), f"{item_location}.attempt_id"
        )
        if identity in identities:
            raise _error(
                "mission_identity_collision",
                location,
                f"duplicate attempt_id {identity!r}",
            )
        identities.add(identity)
        records.append(reference)
    return tuple(records)


def _validate_attempt_policy(
    value: Any, location: str
) -> Mapping[str, Any]:
    policy = _mapping(value, location)
    _exact(policy, _ATTEMPT_POLICY_KEYS, location)
    if policy["schema_version"] != 1:
        raise _error(
            "mission_attempt_policy_invalid",
            f"{location}.schema_version",
            "must be the current attempt-policy version 1",
        )
    max_attempts = _positive_int(policy["max_attempts"], f"{location}.max_attempts")
    if max_attempts > _SQLITE_INTEGER_MAX:
        raise _error(
            "mission_attempt_policy_invalid",
            f"{location}.max_attempts",
            "exceeds signed SQLite INTEGER storage",
        )
    retryable = _unique_strings(
        policy["retryable_termination_classes"],
        f"{location}.retryable_termination_classes",
    )
    expected = () if max_attempts == 1 else ("provider_failed",)
    if retryable != expected:
        raise _error(
            "mission_attempt_policy_invalid",
            f"{location}.retryable_termination_classes",
            "v1 permits no retry at max one and provider_failed only above one",
        )
    return policy


def session_execution_chain_digest(value: Sequence[Mapping[str, Any]]) -> str:
    """Digest current mutable Attempt disposition bookkeeping, not the plan."""

    return _sha256(
        canonical_json_bytes(
            {
                "schema": "mathematical_research.session_execution_chain.v1",
                "entries": [deep_thaw(item) for item in value],
            }
        )
    )


def _nonnegative_int(value: Any, location: str) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 0
        or value > _SQLITE_INTEGER_MAX
    ):
        raise _error(
            "mission_accounting_invalid",
            location,
            "must be a nonnegative signed SQLite INTEGER",
        )
    return value


def _current_resource_vector(
    value: Any, location: str, *, positive: bool
) -> Mapping[str, int]:
    vector = _mapping(value, location)
    _exact(vector, set(CURRENT_ATTEMPT_RESOURCE_KINDS), location)
    for kind in CURRENT_ATTEMPT_RESOURCE_KINDS:
        amount = _nonnegative_int(vector[kind], f"{location}.{kind}")
        if positive and amount < 1:
            raise _error(
                "mission_accounting_invalid",
                f"{location}.{kind}",
                "must be a positive integer",
            )
    return vector  # type: ignore[return-value]


def _validate_current_whole_chain_reservation(
    attempt_policy: Mapping[str, Any],
    value: Mapping[str, Any],
    location: str,
) -> Mapping[str, int]:
    policy = _validate_attempt_policy(attempt_policy, f"{location}.attempt_policy")
    vector = _current_resource_vector(value, location, positive=True)
    max_attempts = int(policy["max_attempts"])
    expected = {
        "attempt_count": max_attempts,
        "retained_disk_mb": max_attempts * vector["disk_mb"],
        "runtime_seconds": max_attempts * vector["timeout_seconds"],
        "vcpu_seconds": max_attempts * vector["vcpu"] * vector["timeout_seconds"],
    }
    for kind, amount in expected.items():
        if amount > _SQLITE_INTEGER_MAX or vector[kind] != amount:
            raise _error(
                "mission_accounting_invalid",
                f"{location}.{kind}",
                "does not equal the exact whole-chain allocation",
            )
    if vector["output_bytes"] % max_attempts:
        raise _error(
            "mission_accounting_invalid",
            f"{location}.output_bytes",
            "is not an exact integer whole-chain allocation",
        )
    if (
        vector["output_bytes"] // max_attempts
        > vector["disk_mb"] * 1024 * 1024
    ):
        raise _error(
            "mission_accounting_invalid",
            f"{location}.output_bytes",
            "does not fit the per-Attempt disk capacity",
        )
    return vector


def derive_current_attempt_allocation(
    attempt_policy: Mapping[str, Any],
    *,
    vcpu: int,
    memory_mb: int,
    disk_mb: int,
    timeout_seconds: int,
    max_output_bytes: int,
) -> Mapping[str, int]:
    """Derive the exact sequential peak and whole-chain cumulative reservation."""

    policy = _validate_attempt_policy(attempt_policy, "attempt_policy")
    parameters = {
        "vcpu": vcpu,
        "memory_mb": memory_mb,
        "disk_mb": disk_mb,
        "timeout_seconds": timeout_seconds,
        "max_output_bytes": max_output_bytes,
    }
    for name, value in parameters.items():
        _positive_int(value, name)
        if value > _SQLITE_INTEGER_MAX:
            raise _error(
                "mission_accounting_invalid",
                name,
                "exceeds signed SQLite INTEGER storage",
            )
    if max_output_bytes > disk_mb * 1024 * 1024:
        raise _error(
            "mission_accounting_invalid",
            "max_output_bytes",
            "must fit one Attempt disk capacity",
        )
    count = int(policy["max_attempts"])
    material = {
            "attempt_count": count,
            "disk_mb": disk_mb,
            "memory_mb": memory_mb,
            "output_bytes": count * max_output_bytes,
            "retained_disk_mb": count * disk_mb,
            "runtime_seconds": count * timeout_seconds,
            "timeout_seconds": timeout_seconds,
            "vcpu": vcpu,
            "vcpu_seconds": count * vcpu * timeout_seconds,
        }
    for name, value in material.items():
        if value > _SQLITE_INTEGER_MAX:
            raise _error(
                "mission_accounting_invalid",
                name,
                "derived allocation exceeds signed SQLite INTEGER storage",
            )
    return deep_freeze(material)


def derive_current_final_accounting(
    *,
    attempt_policy: Mapping[str, Any],
    reserved: Mapping[str, Any],
    termination_classes: Sequence[str],
) -> OperationResult[Mapping[str, Mapping[str, int]]]:
    """Derive the sole current charged/released conversion for one Attempt chain."""

    try:
        policy = _validate_attempt_policy(attempt_policy, "attempt_policy")
        reserved_vector = _validate_current_whole_chain_reservation(
            attempt_policy, reserved, "reserved"
        )
        classes = tuple(
            _string(item, f"termination_classes[{index}]")
            for index, item in enumerate(_sequence(termination_classes, "termination_classes"))
        )
        if not classes or len(classes) > int(policy["max_attempts"]):
            raise _error(
                "mission_accounting_invalid",
                "termination_classes",
                "must be a nonempty chain within the frozen attempt ceiling",
            )
        if any(item not in CURRENT_ATTEMPT_TERMINATION_CLASSES for item in classes):
            raise _error(
                "mission_accounting_invalid",
                "termination_classes",
                "contains an unsupported termination class",
            )
        if "unknown_effect" in classes:
            raise _error(
                "mission_accounting_unknown_held",
                "termination_classes",
                "UNKNOWN retains the complete reservation and has no final conversion",
            )
        if any(item != "provider_failed" for item in classes[:-1]):
            raise _error(
                "mission_attempt_chain_invalid",
                "termination_classes",
                "every non-final v1 Attempt must be provider_failed and retry-authorized",
            )
        if (
            classes[-1] == "provider_failed"
            and len(classes) < int(policy["max_attempts"])
        ):
            raise _error(
                "mission_attempt_chain_invalid",
                "termination_classes",
                "provider_failed remains retry-authorized until the frozen ceiling",
            )
        max_attempts = int(policy["max_attempts"])
        for kind in CURRENT_CUMULATIVE_RESOURCE_KINDS:
            if reserved_vector[kind] % max_attempts:
                raise _error(
                    "mission_accounting_invalid",
                    f"reserved.{kind}",
                    "is not an exact integer whole-chain allocation",
                )
        effectful = sum(
            item
            not in {
                "cancelled_before_effect",
                "provider_rejected_before_effect",
                "fenced_before_effect",
            }
            for item in classes
        )
        charged = {
            kind: (
                (reserved_vector[kind] // max_attempts) * effectful
                if kind in CURRENT_CUMULATIVE_RESOURCE_KINDS
                else 0
            )
            for kind in CURRENT_ATTEMPT_RESOURCE_KINDS
        }
        released = {
            kind: reserved_vector[kind] - charged[kind]
            for kind in CURRENT_ATTEMPT_RESOURCE_KINDS
        }
        return OperationResult(
            value=deep_freeze(
                {
                    "charge_basis": deep_thaw(charged),
                    "release_conversion": deep_thaw(released),
                }
            )
        )
    except _MissionContractError as exc:
        return _failure(exc)


def validate_current_final_accounting(
    *,
    attempt_policy: Mapping[str, Any],
    reserved: Mapping[str, Any],
    charge_basis: Mapping[str, Any],
    release_conversion: Mapping[str, Any],
    termination_classes: Sequence[str],
) -> OperationResult[Mapping[str, Mapping[str, int]]]:
    """Validate one final conversion against the sole current derivation."""

    derived = derive_current_final_accounting(
        attempt_policy=attempt_policy,
        reserved=reserved,
        termination_classes=termination_classes,
    )
    if not derived.ok or derived.value is None:
        return derived
    try:
        charged = _current_resource_vector(
            charge_basis, "charge_basis", positive=False
        )
        released = _current_resource_vector(
            release_conversion, "release_conversion", positive=False
        )
        expected_charge = derived.value["charge_basis"]
        expected_release = derived.value["release_conversion"]
        for kind in CURRENT_ATTEMPT_RESOURCE_KINDS:
            if charged[kind] != expected_charge[kind]:
                message = (
                    "sequential peak capacity is released rather than charged"
                    if kind in CURRENT_PEAK_RESOURCE_KINDS
                    else "does not equal the conservative effectful-Attempt debit"
                )
                raise _error(
                    "mission_accounting_invalid",
                    f"charge_basis.{kind}",
                    message,
                )
            if released[kind] != expected_release[kind]:
                raise _error(
                    "mission_accounting_invalid",
                    f"release_conversion.{kind}",
                    "charged plus released must exactly equal reserved",
                )
        return derived
    except _MissionContractError as exc:
        return _failure(exc)


def aggregate_current_authorization_resources(
    *,
    open_reservations: Sequence[Mapping[str, Any]],
    final_charge_bases: Sequence[Mapping[str, Any]],
) -> OperationResult[Mapping[str, int]]:
    """Aggregate full open vectors plus charged cumulative final amounts only."""

    try:
        total = {kind: 0 for kind in CURRENT_ATTEMPT_RESOURCE_KINDS}
        for index, value in enumerate(
            _sequence(open_reservations, "open_reservations")
        ):
            vector = _current_resource_vector(
                value, f"open_reservations[{index}]", positive=True
            )
            for kind in CURRENT_ATTEMPT_RESOURCE_KINDS:
                total[kind] = _nonnegative_int(
                    total[kind] + vector[kind],
                    f"authorization_resource_total.{kind}",
                )
        for index, value in enumerate(
            _sequence(final_charge_bases, "final_charge_bases")
        ):
            vector = _current_resource_vector(
                value, f"final_charge_bases[{index}]", positive=False
            )
            for kind in CURRENT_PEAK_RESOURCE_KINDS:
                if vector[kind] != 0:
                    raise _error(
                        "mission_accounting_invalid",
                        f"final_charge_bases[{index}].{kind}",
                        "finalized peak capacity cannot remain charged",
                    )
            for kind in CURRENT_CUMULATIVE_RESOURCE_KINDS:
                total[kind] = _nonnegative_int(
                    total[kind] + vector[kind],
                    f"authorization_resource_total.{kind}",
                )
        return OperationResult(value=deep_freeze(total))
    except _MissionContractError as exc:
        return _failure(exc)


def _iso(value: Any, location: str) -> datetime | None:
    if value is None:
        return None
    text = _string(value, location)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("timezone required")
        return parsed
    except ValueError as exc:
        raise _error("mission_contract_invalid", location, "must be an ISO-8601 timestamp or null") from exc


def _authorization(record: Mapping[str, Any], location: str) -> None:
    _string(record["authorization_id"], f"{location}.authorization_id")
    _string(record["project_id"], f"{location}.project_id")
    _string(record["coordination_epoch"], f"{location}.coordination_epoch")
    _positive_int(record["authorization_revision"], f"{location}.authorization_revision")
    _positive_int(record["control_revision"], f"{location}.control_revision")
    mode = record["mode"]
    root_modes = {"owner_root", "system_root"}
    expansion_modes = {"owner_expansion", "system_expansion"}
    if mode not in root_modes | expansion_modes | {"restrictive_descendant"}:
        raise _error("mission_authorization_invalid", f"{location}.mode", "unsupported authorization mode")
    parent = record["parent_authorization_id"]
    authority_source = record["authority_source_ref"]
    expected_prefix = (
        "owner.authorization."
        if mode.startswith("owner_")
        else "system.policy."
    )
    source_matches_mode = (
        isinstance(authority_source, str)
        and authority_source.startswith(expected_prefix)
        and len(authority_source) > len(expected_prefix)
    )
    if mode in root_modes:
        if parent is not None or not source_matches_mode:
            raise _error(
                "mission_authorization_invalid",
                location,
                "root authorization requires an exact matching authority source and no parent",
            )
    elif mode in expansion_modes:
        if not isinstance(parent, str) or not parent or not source_matches_mode:
            raise _error(
                "mission_authorization_invalid",
                location,
                "authorization expansion requires a parent and matching authority source",
            )
    elif not isinstance(parent, str) or not parent or authority_source is not None:
        raise _error(
            "mission_authorization_invalid",
            location,
            "restrictive_descendant requires parent and no new authority source",
        )
    for key in (
        "allowed_program_ids",
        "allowed_branch_ids",
        "allowed_actions",
        "allowed_tools",
        "allowed_network_scopes",
    ):
        _unique_strings(record[key], f"{location}.{key}")
    execution_profiles: list[tuple[str, str, str, str]] = []
    for index, value in enumerate(
        _sequence(
            record["allowed_execution_profiles"],
            f"{location}.allowed_execution_profiles",
        )
    ):
        profile_location = f"{location}.allowed_execution_profiles[{index}]"
        profile = _mapping(value, profile_location)
        _exact(profile, _EXECUTION_PROFILE_KEYS, profile_location)
        execution_profiles.append(
            tuple(
                _string(profile[field_name], f"{profile_location}.{field_name}")
                for field_name in (
                    "provider_id",
                    "provider_profile",
                    "model_profile",
                    "reasoning_effort",
                )
            )
        )
    if (
        not execution_profiles
        or execution_profiles != sorted(execution_profiles)
        or len(execution_profiles) != len(set(execution_profiles))
    ):
        raise _error(
            "mission_authorization_invalid",
            f"{location}.allowed_execution_profiles",
            "must be a nonempty, unique, lexicographically sorted tuple set",
        )
    classifications = _unique_strings(
        record["allowed_security_classifications"],
        f"{location}.allowed_security_classifications",
    )
    if not classifications or classifications != tuple(sorted(classifications)):
        raise _error(
            "mission_authorization_invalid",
            f"{location}.allowed_security_classifications",
            "must be nonempty and sorted",
        )
    ceilings = _mapping(record["resource_ceilings"], f"{location}.resource_ceilings")
    for key, amount in ceilings.items():
        _string(key, f"{location}.resource_ceilings")
        if isinstance(amount, bool) or not isinstance(amount, (int, float)) or amount < 0:
            raise _error("mission_authorization_invalid", f"{location}.resource_ceilings.{key}", "must be a non-negative number")
    for key in _CONTEXT_RESOURCE_CEILINGS.intersection(ceilings):
        if isinstance(ceilings[key], bool) or not isinstance(ceilings[key], int) or ceilings[key] < 1:
            raise _error(
                "mission_authorization_invalid",
                f"{location}.resource_ceilings.{key}",
                "must be a positive integer",
            )
    if not isinstance(record["allow_no_program"], bool):
        raise _error("mission_authorization_invalid", f"{location}.allow_no_program", "must be boolean")
    _iso(record["expires_at"], f"{location}.expires_at")


def restrictive_subset_failure(
    parent: Mapping[str, Any], child: Mapping[str, Any]
) -> OperationFailure | None:
    """Return why ``child`` is not a genuinely restrictive descendant."""

    try:
        _exact(parent, _AUTHORIZATION_KEYS, "parent_authorization")
        _exact(child, _AUTHORIZATION_KEYS, "child_authorization")
        _authorization(parent, "parent_authorization")
        _authorization(child, "child_authorization")
        if child["mode"] != "restrictive_descendant":
            raise _error("mission_authorization_expansion", "child_authorization.mode", "child must use restrictive_descendant")
        if child["parent_authorization_id"] != parent["authorization_id"]:
            raise _error("mission_authorization_expansion", "child_authorization.parent_authorization_id", "does not bind the parent")
        for key in ("project_id", "coordination_epoch"):
            if child[key] != parent[key]:
                raise _error("mission_authorization_expansion", f"child_authorization.{key}", "cannot change parent scope")
        if child["authorization_revision"] <= parent["authorization_revision"]:
            raise _error("mission_authorization_expansion", "child_authorization.authorization_revision", "must advance")
        if child["control_revision"] < parent["control_revision"]:
            raise _error("mission_authorization_expansion", "child_authorization.control_revision", "cannot reset the control revision")
        for key in (
            "allowed_program_ids",
            "allowed_branch_ids",
            "allowed_actions",
            "allowed_tools",
            "allowed_security_classifications",
            "allowed_network_scopes",
        ):
            if not set(child[key]).issubset(set(parent[key])):
                raise _error("mission_authorization_expansion", f"child_authorization.{key}", "is not a subset of parent authority")
        parent_profiles = {
            (
                item["provider_id"],
                item["provider_profile"],
                item["model_profile"],
                item["reasoning_effort"],
            )
            for item in parent["allowed_execution_profiles"]
        }
        child_profiles = {
            (
                item["provider_id"],
                item["provider_profile"],
                item["model_profile"],
                item["reasoning_effort"],
            )
            for item in child["allowed_execution_profiles"]
        }
        if not child_profiles.issubset(parent_profiles):
            raise _error(
                "mission_authorization_expansion",
                "child_authorization.allowed_execution_profiles",
                "is not a subset of parent execution-profile authority",
            )
        parent_ceilings = parent["resource_ceilings"]
        child_ceilings = child["resource_ceilings"]
        if not set(parent_ceilings).issubset(set(child_ceilings)):
            raise _error(
                "mission_authorization_expansion",
                "child_authorization.resource_ceilings",
                "removes a parent resource ceiling",
            )
        if any(
            child_ceilings[key] > parent_ceilings[key] for key in parent_ceilings
        ):
            raise _error("mission_authorization_expansion", "child_authorization.resource_ceilings", "raises a resource ceiling")
        if child["allow_no_program"] and not parent["allow_no_program"]:
            raise _error("mission_authorization_expansion", "child_authorization.allow_no_program", "adds no-program authority")
        parent_expiry = _iso(parent["expires_at"], "parent_authorization.expires_at")
        child_expiry = _iso(child["expires_at"], "child_authorization.expires_at")
        if parent_expiry is not None and (child_expiry is None or child_expiry > parent_expiry):
            raise _error("mission_authorization_expansion", "child_authorization.expires_at", "extends parent expiry")
    except _MissionContractError as exc:
        return OperationFailure(exc.code, exc.location, exc.message)
    return None


def _strategy_capsule_digest(capsule: Mapping[str, Any]) -> str:
    return _sha256(canonical_json_bytes(capsule))


def _validate_ready_unit(value: Any, location: str) -> Mapping[str, Any]:
    unit = _mapping(value, location)
    _exact(unit, _READY_UNIT_KEYS, location)
    try:
        function = SessionFunction(unit["unit_kind"])
    except (TypeError, ValueError):
        raise _error(
            "mission_contract_invalid",
            f"{location}.unit_kind",
            "is not a closed Session function",
        ) from None
    if function not in STRATEGY_READY_SESSION_FUNCTIONS:
        raise _error(
            "mission_topology_invalid",
            f"{location}.unit_kind",
            "is controller-only and cannot be selected as a Strategy ready unit",
        )
    for key in (
        "exact_reference",
        "question",
        "decisive_discriminator",
        "expected_decision_consequence",
        "stop_or_reconsideration_condition",
    ):
        _string(unit[key], f"{location}.{key}")
    _sha(unit["output_contract_sha256"], f"{location}.output_contract_sha256")
    requirement = _validate_requirement_ref(
        unit["resolution_requirement_ref"],
        f"{location}.resolution_requirement_ref",
    )
    if requirement is not None and not clears_requirement(
        requirement["requirement_kind"], unit["unit_kind"]
    ):
        raise _error(
            "mission_topology_invalid",
            f"{location}.resolution_requirement_ref",
            "does not match the ready unit's debt-clearing function",
        )
    return unit


def _validate_strategy_v3(strategy: Mapping[str, Any], location: str) -> None:
    _positive_int(strategy["branch_revision"], f"{location}.branch_revision")
    if strategy["attention_state"] not in {
        "active",
        "ready_unallocated",
        "dormant",
        "superseded",
    }:
        raise _error(
            "mission_contract_invalid",
            f"{location}.attention_state",
            "is not a supported Strategy attention state",
        )
    capsule = _mapping(strategy["decision_capsule"], f"{location}.decision_capsule")
    _exact(capsule, _DECISION_CAPSULE_KEYS, f"{location}.decision_capsule")
    try:
        decision_class = StrategyDecisionClass(capsule["decision_class"])
        transition = AttentionTransition(capsule["attention_transition"])
    except (TypeError, ValueError):
        raise _error(
            "mission_contract_invalid",
            f"{location}.decision_capsule",
            "contains an unsupported decision class or attention transition",
        ) from None
    _string(capsule["selected_action"], f"{location}.decision_capsule.selected_action")
    _string(capsule["concise_rationale"], f"{location}.decision_capsule.concise_rationale")
    _unique_strings(capsule["evidence_basis"], f"{location}.decision_capsule.evidence_basis")
    selected = capsule["selected_ready_unit"]
    no_unit_reason = capsule["exact_no_unit_reason"]
    if selected is None:
        _string(no_unit_reason, f"{location}.decision_capsule.exact_no_unit_reason")
    else:
        _validate_ready_unit(selected, f"{location}.decision_capsule.selected_ready_unit")
        if no_unit_reason is not None:
            raise _error(
                "mission_topology_invalid",
                f"{location}.decision_capsule",
                "selected ready unit and no-unit reason are exclusive",
            )
    if decision_class is StrategyDecisionClass.ORDINARY_CONTINUATION and selected is None:
        raise _error(
            "mission_topology_invalid",
            f"{location}.decision_capsule.selected_ready_unit",
            "ordinary continuation requires one selected unit",
        )
    if decision_class is StrategyDecisionClass.NO_UNIT and selected is not None:
        raise _error(
            "mission_topology_invalid",
            f"{location}.decision_capsule.selected_ready_unit",
            "no-unit decisions cannot select a unit",
        )
    frontier = _sequence(
        capsule["eligibility_frontier"],
        f"{location}.decision_capsule.eligibility_frontier",
    )
    seen: set[str] = set()
    for index, raw in enumerate(frontier):
        item_location = f"{location}.decision_capsule.eligibility_frontier[{index}]"
        item = _mapping(raw, item_location)
        _exact(item, _ELIGIBILITY_ITEM_KEYS, item_location)
        try:
            function = SessionFunction(item["unit_kind"])
        except (TypeError, ValueError):
            raise _error(
                "mission_contract_invalid",
                f"{item_location}.unit_kind",
                "is not a closed Session function",
            ) from None
        if function not in STRATEGY_READY_SESSION_FUNCTIONS:
            raise _error(
                "mission_topology_invalid",
                f"{item_location}.unit_kind",
                "is controller-only and cannot enter a Strategy eligibility frontier",
            )
        reference = _string(item["exact_reference"], f"{item_location}.exact_reference")
        if reference in seen:
            raise _error(
                "mission_contract_invalid",
                f"{location}.decision_capsule.eligibility_frontier",
                "contains duplicate exact references",
            )
        seen.add(reference)
        if item["status"] not in {"eligible", "rejected", "blocked"}:
            raise _error(
                "mission_contract_invalid",
                f"{item_location}.status",
                "is not a supported eligibility status",
            )
        _string(item["basis"], f"{item_location}.basis")
    frontier_required = decision_class in {
        StrategyDecisionClass.NO_UNIT,
        StrategyDecisionClass.VALIDATION,
        StrategyDecisionClass.REBALANCE,
        StrategyDecisionClass.CONTESTED,
        StrategyDecisionClass.CURSOR_CHANGE,
    }
    if frontier_required != bool(frontier):
        raise _error(
            "mission_contract_invalid",
            f"{location}.decision_capsule.eligibility_frontier",
            "must be present exactly for bounded-frontier decision classes",
        )
    successor = capsule["successor_mapping"]
    if successor is not None:
        successor = _mapping(successor, f"{location}.decision_capsule.successor_mapping")
        _exact(successor, _SUCCESSOR_MAPPING_KEYS, f"{location}.decision_capsule.successor_mapping")
        _string(successor["successor_target"], f"{location}.decision_capsule.successor_mapping.successor_target")
        _string(successor["changed_leverage"], f"{location}.decision_capsule.successor_mapping.changed_leverage")
        if transition is not AttentionTransition.SUPERSEDE:
            raise _error(
                "mission_topology_invalid",
                f"{location}.decision_capsule.successor_mapping",
                "successor mapping requires the ordinary supersede transition",
            )
    attention_state = strategy["attention_state"]
    lifecycle = strategy["lifecycle"]
    if attention_state in {"active", "ready_unallocated"}:
        if lifecycle != "active" or transition in {
            AttentionTransition.PAUSE,
            AttentionTransition.SUPERSEDE,
        }:
            raise _error(
                "mission_topology_invalid",
                f"{location}.attention_state",
                "active attention must bind an active lifecycle and a non-pausing transition",
            )
    elif attention_state == "dormant":
        if lifecycle != "dormant" or transition is not AttentionTransition.PAUSE:
            raise _error(
                "mission_topology_invalid",
                f"{location}.attention_state",
                "dormant attention requires the ordinary pause transition and dormant lifecycle",
            )
    else:
        if (
            lifecycle != "closed"
            or transition is not AttentionTransition.SUPERSEDE
            or successor is None
        ):
            raise _error(
                "mission_topology_invalid",
                f"{location}.attention_state",
                "superseded attention requires a successor mapping, supersede transition, and closed lifecycle",
            )
    if attention_state == "ready_unallocated" and selected is None:
        raise _error(
            "mission_topology_invalid",
            f"{location}.attention_state",
            "ready-unallocated attention requires one selected ready unit",
        )
    if decision_class is StrategyDecisionClass.NO_UNIT and attention_state != "dormant":
        raise _error(
            "mission_topology_invalid",
            f"{location}.decision_capsule.decision_class",
            "a no-unit decision must pause the Strategy as dormant",
        )
    if transition is AttentionTransition.REVIVE and attention_state not in {
        "active",
        "ready_unallocated",
    }:
        raise _error(
            "mission_topology_invalid",
            f"{location}.decision_capsule.attention_transition",
            "revival must restore active or ready-unallocated attention",
        )
    if strategy["decision_capsule_sha256"] != _strategy_capsule_digest(capsule):
        raise _error(
            "mission_topology_invalid",
            f"{location}.decision_capsule_sha256",
            "does not match the progressive Strategy decision capsule",
        )


def _validate_input_references(value: Any, location: str) -> tuple[Mapping[str, Any], ...]:
    references = _sequence(value, location)
    seen: set[tuple[str, str, int]] = set()
    result: list[Mapping[str, Any]] = []
    for index, raw in enumerate(references):
        item_location = f"{location}[{index}]"
        item = _mapping(raw, item_location)
        kind = item.get("kind")
        _exact(
            item,
            (
                _EVIDENCE_INPUT_REFERENCE_KEYS
                if kind == "evidence"
                else _INPUT_REFERENCE_KEYS
            ),
            item_location,
        )
        if kind not in {"program", "branch", "candidate", "evidence"}:
            raise _error(
                "mission_contract_invalid",
                f"{item_location}.kind",
                "is not a supported non-owning input kind",
            )
        identity = _string(item["identity"], f"{item_location}.identity")
        revision = _positive_int(item["revision"], f"{item_location}.revision")
        if kind == "evidence":
            for field in (
                "digest_sha256",
                "closure_digest",
                "blob_sha256",
            ):
                _sha(item[field], f"{item_location}.{field}")
            _string(item["closure_id"], f"{item_location}.closure_id")
            length = item["blob_byte_length"]
            if isinstance(length, bool) or not isinstance(length, int) or length < 0:
                raise _error(
                    "mission_contract_invalid",
                    f"{item_location}.blob_byte_length",
                    "must be a nonnegative integer",
                )
        key = (str(kind), identity, revision)
        if key in seen:
            raise _error("mission_contract_invalid", location, "contains duplicate inputs")
        seen.add(key)
        result.append(item)
    return tuple(result)


def _validate_semantic_outcome_binding(
    value: Any,
    *,
    session: Mapping[str, Any],
    location: str,
) -> Mapping[str, Any] | None:
    if value is None:
        return None
    binding = _mapping(value, location)
    _exact(binding, _SEMANTIC_OUTCOME_BINDING_KEYS, location)
    if binding["kind"] != "session_semantic_outcome_binding":
        raise _error(
            "mission_semantic_outcome_invalid",
            f"{location}.kind",
            "must use the one Session semantic-outcome binding kind",
        )
    outcome_class = binding["outcome_class"]
    output_kind = binding["semantic_output_kind"]
    expected_class_by_kind = {
        "research_synthesis_outcome": {"candidate", "noncandidate"},
        "research_strategy_decision": {"strategy_proposal"},
        "research_admission_case_outcome": {"admission_case"},
        "research_admission_review_outcome": {"admission_review"},
        "research_admission_decision_outcome": {"admission_decision"},
    }
    if outcome_class not in {
        "candidate",
        "noncandidate",
        "strategy_proposal",
        "admission_case",
        "admission_review",
        "admission_decision",
    }:
        raise _error(
            "mission_semantic_outcome_invalid",
            f"{location}.outcome_class",
            "is not a supported proof-neutral Session outcome class",
        )
    if outcome_class not in expected_class_by_kind.get(output_kind, set()):
        raise _error(
            "mission_semantic_outcome_invalid",
            f"{location}.semantic_output_kind",
            "does not match the exact outcome class",
        )
    exact_function_by_kind = {
        "research_strategy_decision": SessionFunction.STRATEGY_WORK.value,
        "research_admission_case_outcome": SessionFunction.ADMISSION_CASE.value,
        "research_admission_review_outcome": (
            SessionFunction.ADMISSION_REVIEW.value
        ),
        "research_admission_decision_outcome": (
            SessionFunction.ADMISSION_DECISION.value
        ),
    }
    expected_function = exact_function_by_kind.get(output_kind)
    if (
        expected_function is not None
        and session["session_function"] != expected_function
    ) or (
        output_kind == "research_synthesis_outcome"
        and session["session_function"] in set(exact_function_by_kind.values())
    ):
        raise _error(
            "mission_semantic_outcome_invalid",
            f"{location}.semantic_output_kind",
            "is incompatible with the exact Session function",
        )
    for field_name in (
        "semantic_output_id",
        "session_id",
        "context_id",
        "attempt_id",
        "evidence_id",
        "closure_id",
    ):
        _string(binding[field_name], f"{location}.{field_name}")
    for field_name in (
        "semantic_output_digest",
        "source_mission_bundle_digest",
        "session_plan_digest",
        "context_digest",
        "context_manifest_sha256",
        "result_digest",
        "evidence_payload_digest",
        "closure_digest",
        "blob_sha256",
        "evidence_read_authorization_sha256",
        "observed_root_digest",
    ):
        _sha(binding[field_name], f"{location}.{field_name}")
    _positive_int(binding["evidence_revision"], f"{location}.evidence_revision")
    _positive_int(binding["blob_byte_length"], f"{location}.blob_byte_length")
    if (
        isinstance(binding["observed_project_commit"], bool)
        or not isinstance(binding["observed_project_commit"], int)
        or binding["observed_project_commit"] < 0
    ):
        raise _error(
            "mission_semantic_outcome_invalid",
            f"{location}.observed_project_commit",
            "must be a nonnegative project commit",
        )
    if _iso(binding["finished_at"], f"{location}.finished_at") is None:
        raise _error(
            "mission_semantic_outcome_invalid",
            f"{location}.finished_at",
            "must be an exact result timestamp",
        )
    if (
        binding["canonical_effect"] != "none"
        or binding["mathematical_effect"] != "none"
    ):
        raise _error(
            "mission_authority_violation",
            location,
            "semantic output remains proof-neutral",
        )
    if (
        binding["session_id"] != session["session_id"]
        or binding["context_id"] != session["context_id"]
        or binding["session_plan_digest"] != session["planned_session_digest"]
        or binding["context_manifest_sha256"]
        != session["context_manifest_sha256"]
        or binding["attempt_id"] not in session["attempt_refs"]
    ):
        raise _error(
            "mission_semantic_outcome_invalid",
            location,
            "does not bind the exact Session plan, Context, and Attempt",
        )
    if session["lifecycle"] != "closed":
        raise _error(
            "mission_lifecycle_invalid",
            location,
            "a semantic outcome may exist only on its closed Session",
        )
    return binding


def _validate_requirement_ref(value: Any, location: str) -> Mapping[str, Any] | None:
    if value is None:
        return None
    reference = _mapping(value, location)
    _exact(reference, _RESOLUTION_REQUIREMENT_REF_KEYS, location)
    _string(reference["relation_id"], f"{location}.relation_id")
    _string(reference["requirement_evidence_id"], f"{location}.requirement_evidence_id")
    _positive_int(reference["requirement_revision"], f"{location}.requirement_revision")
    try:
        ResolutionRequirementKind(reference["requirement_kind"])
    except (TypeError, ValueError):
        raise _error(
            "mission_contract_invalid",
            f"{location}.requirement_kind",
            "is not a closed resolution-requirement kind",
        ) from None
    return reference


def _planning_tuple(record: Mapping[str, Any]) -> tuple[Any, ...]:
    common = (
        record["project_id"],
        record["coordination_epoch"],
        record["canonical_baseline_sha256"],
        record["program_revision"],
        record["explicit_no_program"],
        record["branch_id"],
        record["branch_revision"],
        record["strategy_id"],
        record["strategy_revision"],
        record["mission_id"],
        record["mission_revision"],
        record["planned_session_digest"],
    )
    if "topology" not in record:
        return common
    return common + (
        record["topology"],
        record["session_function"],
        record["ready_unit_digest"],
        record["support_function"],
        deep_thaw(record["input_references"]),
        deep_thaw(record["resolution_requirement_ref"]),
    )


def session_plan_digest(session: Mapping[str, Any]) -> str:
    """Digest the immutable Session plan without lifecycle/attempt bookkeeping."""

    keys = [
            "session_id",
            "revision",
            "context_id",
            "project_id",
            "coordination_epoch",
            "canonical_baseline_sha256",
            "program_revision",
            "explicit_no_program",
            "branch_id",
            "branch_revision",
            "strategy_id",
            "strategy_revision",
            "mission_id",
            "mission_revision",
            "authorization_id",
            "authorization_revision",
            "control_revision",
            "requested_action",
            "role",
            "question",
            "output_contract_sha256",
            "context_revision",
            "context_manifest_sha256",
            "context_packet_sha256",
            "context_packet_byte_length",
            "context_renderer_contract_version",
            "prompt_input_assessment_sha256",
            "candidate_revisions",
            "explicit_no_candidate",
    ]
    if "topology" in session:
        keys.extend(
            (
                "topology",
                "session_function",
                "ready_unit_digest",
                "support_function",
                "input_references",
                "resolution_requirement_ref",
            )
        )
    if set(session) == _CURRENT_SESSION_KEYS:
        keys.append("attempt_policy")
    material = {key: deep_thaw(session[key]) for key in keys}
    return _sha256(canonical_json_bytes(material))


def prompt_input_assessment_digest(document: Mapping[str, Any]) -> str:
    """Digest one exact persisted Workstation prompt assessment document."""

    return _sha256(
        (
            json.dumps(
                {
                    "schema": _PROMPT_INPUT_ASSESSMENT_SCHEMA,
                    **deep_thaw(document),
                },
                ensure_ascii=True,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
        ).encode("utf-8")
    )


def _validate_prompt_input_assessment(
    value: Any,
    location: str,
) -> Mapping[str, Any]:
    assessment = _mapping(value, location)
    _exact(assessment, _PROMPT_INPUT_ASSESSMENT_KEYS, location)
    for field_name in (
        "provider_id",
        "provider_profile",
        "model_profile",
        "reasoning_effort",
        "prompt_transport",
        "prompt_measurement_profile",
    ):
        _string(assessment[field_name], f"{location}.{field_name}")
    for field_name in (
        "provider_input_capability_sha256",
        "prompt_digest",
    ):
        _sha(assessment[field_name], f"{location}.{field_name}")
    for field_name in ("prompt_byte_length", "measured_units"):
        item = assessment[field_name]
        if isinstance(item, bool) or not isinstance(item, int) or item < 0:
            raise _error(
                "mission_prompt_assessment_invalid",
                f"{location}.{field_name}",
                "must be a nonnegative integer",
            )
    if assessment["fits"] is not True:
        raise _error(
            "mission_prompt_assessment_invalid",
            location,
            "must be an exact fitting provider-issued assessment",
        )
    return assessment


def _validate_current_execution_chain(
    session: Mapping[str, Any], location: str
) -> tuple[Mapping[str, Any], ...]:
    policy = _validate_attempt_policy(session["attempt_policy"], f"{location}.attempt_policy")
    attempt_ids = _unique_strings(session["attempt_refs"], f"{location}.attempt_refs")
    raw_chain = _sequence(session["execution_chain"], f"{location}.execution_chain")
    if len(raw_chain) > int(policy["max_attempts"]):
        raise _error(
            "mission_attempt_chain_invalid",
            f"{location}.execution_chain",
            "exceeds the frozen maximum Attempt count",
        )
    chain: list[Mapping[str, Any]] = []
    disposition_ids: set[str] = set()
    for index, value in enumerate(raw_chain):
        item_location = f"{location}.execution_chain[{index}]"
        item = _mapping(value, item_location)
        _exact(item, _EXECUTION_CHAIN_ENTRY_KEYS, item_location)
        _string(item["attempt_id"], f"{item_location}.attempt_id")
        disposition_value = item["current_disposition"]
        if disposition_value is None:
            if index != len(raw_chain) - 1:
                raise _error(
                    "mission_attempt_chain_invalid",
                    f"{item_location}.current_disposition",
                    "only the current chain tail may await its first disposition",
                )
        else:
            disposition = _mapping(
                disposition_value, f"{item_location}.current_disposition"
            )
            _exact(
                disposition,
                _CURRENT_DISPOSITION_KEYS,
                f"{item_location}.current_disposition",
            )
            disposition_id = _string(
                disposition["disposition_id"],
                f"{item_location}.current_disposition.disposition_id",
            )
            if disposition_id in disposition_ids:
                raise _error(
                    "mission_attempt_disposition_invalid",
                    f"{item_location}.current_disposition.disposition_id",
                    "duplicates another Session disposition identity",
                )
            disposition_ids.add(disposition_id)
            _sha(
                disposition["disposition_sha256"],
                f"{item_location}.current_disposition.disposition_sha256",
            )
            action = _string(
                disposition["action"],
                f"{item_location}.current_disposition.action",
            )
            _sha(
                disposition["termination_observation_sha256"],
                f"{item_location}.current_disposition.termination_observation_sha256",
            )
            if action not in CURRENT_ATTEMPT_DISPOSITION_ACTIONS:
                raise _error(
                    "mission_attempt_disposition_invalid",
                    f"{item_location}.current_disposition.action",
                    "is not a closed current disposition action",
                )
            if index != len(raw_chain) - 1 and action != "retry_authorized":
                raise _error(
                    "mission_attempt_chain_invalid",
                    f"{item_location}.current_disposition.action",
                    "a child Attempt may follow only retry_authorized",
                )
        chain.append(item)
    if tuple(item["attempt_id"] for item in chain) != attempt_ids:
        raise _error(
            "mission_attempt_chain_invalid",
            f"{location}.execution_chain",
            "must exactly project the ordered Session Attempt identities",
        )
    _sha(session["execution_chain_sha256"], f"{location}.execution_chain_sha256")
    if session["execution_chain_sha256"] != session_execution_chain_digest(chain):
        raise _error(
            "mission_attempt_chain_invalid",
            f"{location}.execution_chain_sha256",
            "does not bind the exact current disposition projection",
        )
    return tuple(chain)


def _has_exact_provider_succeeded_semantic_pending_disposition(
    session: Mapping[str, Any],
) -> bool:
    """Return whether one current Session has durably completed semantic work.

    A current Session remains active until the later semantic-outcome transition,
    but its frozen inputs become historical as soon as its exact provider-success
    disposition is committed.  Reconstruct the disposition digest here rather
    than trusting the caller-visible action label alone.
    """

    if set(session) != _CURRENT_SESSION_KEYS:
        return False
    chain = session["execution_chain"]
    if not chain:
        return False
    entry = chain[-1]
    disposition = entry["current_disposition"]
    if disposition is None or disposition["action"] != "semantic_pending":
        return False
    expected = {
        "schema_version": 1,
        "kind": "session_attempt_disposition",
        "disposition_id": disposition["disposition_id"],
        "attempt_id": entry["attempt_id"],
        "transition_sequence": len(chain),
        "action": "semantic_pending",
        "normalized_reason": "provider_succeeded",
        "termination_observation_sha256": disposition[
            "termination_observation_sha256"
        ],
    }
    return disposition["disposition_sha256"] == _sha256(
        canonical_json_bytes(expected)
    )


def _validate_context_session(context: Mapping[str, Any], session: Mapping[str, Any], location: str) -> None:
    is_v3 = "topology" in context or "topology" in session
    if ("topology" in context) != ("topology" in session):
        raise _error(
            "mission_topology_invalid",
            location,
            "Context and Session must use the same schema generation",
        )
    _exact(
        context,
        _CONTEXT_KEYS,
        f"{location}.context",
    )
    session_generation = _session_contract_generation(
        session, f"{location}.session"
    )
    _string(context["context_id"], f"{location}.context.context_id")
    _positive_int(context["revision"], f"{location}.context.revision")
    _string(session["session_id"], f"{location}.session.session_id")
    _positive_int(session["revision"], f"{location}.session.revision")
    for record_name, record in (("context", context), ("session", session)):
        _string(record["project_id"], f"{location}.{record_name}.project_id")
        _string(record["coordination_epoch"], f"{location}.{record_name}.coordination_epoch")
        _sha(record["canonical_baseline_sha256"], f"{location}.{record_name}.canonical_baseline_sha256")
        if not isinstance(record["explicit_no_program"], bool):
            raise _error("mission_contract_invalid", f"{location}.{record_name}.explicit_no_program", "must be boolean")
        if (record["program_revision"] is None) == (record["explicit_no_program"] is False):
            raise _error("mission_topology_invalid", f"{location}.{record_name}", "program revision and explicit-no-program must be exclusive")
        if record["program_revision"] is not None:
            _string(record["program_revision"], f"{location}.{record_name}.program_revision")
        _string(record["mission_id"], f"{location}.{record_name}.mission_id")
        _positive_int(record["mission_revision"], f"{location}.{record_name}.mission_revision")
        if not is_v3:
            for key in ("branch_id", "strategy_id"):
                _string(record[key], f"{location}.{record_name}.{key}")
            for key in ("branch_revision", "strategy_revision"):
                _positive_int(record[key], f"{location}.{record_name}.{key}")
        _sha(record["planned_session_digest"], f"{location}.{record_name}.planned_session_digest")
    for key in ("authorization_id", "requested_action", "role", "question"):
        _string(session[key], f"{location}.session.{key}")
    for key in ("authorization_revision", "control_revision"):
        _positive_int(session[key], f"{location}.session.{key}")
    _sha(session["output_contract_sha256"], f"{location}.session.output_contract_sha256")
    # Mission state persists the exact issued manifest document and digest,
    # not the compositor's in-process issuer token.  Revalidate those durable
    # bytes structurally/semantically here; live runtime requests separately
    # require the issuer-sealed composed Context value before persistence.
    manifest_result = validate_context_manifest_document(
        deep_thaw(context["context_manifest"])
    )
    if not manifest_result.ok or manifest_result.value is None:
        failure = manifest_result.failure
        raise _error(
            "mission_context_manifest_invalid",
            f"{location}.context.context_manifest",
            failure.message if failure is not None else "cannot be validated",
        )
    manifest = manifest_result.value
    _sha(
        context["context_manifest_sha256"],
        f"{location}.context.context_manifest_sha256",
    )
    if (
        _sha256(canonical_json_bytes(manifest))
        != context["context_manifest_sha256"]
        or manifest["context_id"] != context["context_id"]
        or manifest["revision"] != context["revision"]
        or manifest["project_id"] != session["project_id"]
        or manifest["mission_id"] != session["mission_id"]
        or manifest["mission_revision"] != session["mission_revision"]
        or manifest["session_id"] != session["session_id"]
        or manifest["session_revision"] != session["revision"]
        or manifest["canonical_baseline_sha256"]
        != session["canonical_baseline_sha256"]
        or manifest["role"] != session["role"]
        or manifest["exact_question"] != session["question"]
        or manifest["semantic_contract_sha256"]
        != session["output_contract_sha256"]
        or (
            is_v3
            and (
                manifest["topology"] != session["topology"]
                or manifest["session_function"] != session["session_function"]
                or canonical_json_bytes(manifest["input_references"])
                != canonical_json_bytes(session["input_references"])
                or canonical_json_bytes(manifest["resolution_requirement_ref"])
                != canonical_json_bytes(session["resolution_requirement_ref"])
            )
        )
    ):
        raise _error(
            "mission_context_manifest_invalid",
            f"{location}.context.context_manifest",
            "does not bind the exact Context identity and Session assignment",
        )
    packet = _mapping(context["context_packet"], f"{location}.context.context_packet")
    _exact(packet, _CONTEXT_PACKET_KEYS, f"{location}.context.context_packet")
    if (
        packet["profile"] != manifest["profile"]
        or packet["renderer_contract_version"]
        != CONTEXT_RENDERER_CONTRACT_VERSION
        or packet["media_type"] not in {"application/json", "text/plain"}
        or packet["encoding"] != "utf-8"
    ):
        raise _error(
            "mission_context_packet_invalid",
            f"{location}.context.context_packet",
            "does not use the manifest profile and current deterministic renderer contract",
        )
    _sha(packet["sha256"], f"{location}.context.context_packet.sha256")
    _positive_int(
        packet["byte_length"], f"{location}.context.context_packet.byte_length"
    )
    assessment = _validate_prompt_input_assessment(
        context["prompt_input_assessment"],
        f"{location}.context.prompt_input_assessment",
    )
    _sha(
        context["prompt_input_assessment_sha256"],
        f"{location}.context.prompt_input_assessment_sha256",
    )
    _sha(
        session["prompt_input_assessment_sha256"],
        f"{location}.session.prompt_input_assessment_sha256",
    )
    if (
        assessment["prompt_digest"] != packet["sha256"]
        or assessment["prompt_byte_length"] != packet["byte_length"]
        or prompt_input_assessment_digest(assessment)
        != context["prompt_input_assessment_sha256"]
        or session["prompt_input_assessment_sha256"]
        != context["prompt_input_assessment_sha256"]
    ):
        raise _error(
            "mission_prompt_assessment_invalid",
            f"{location}.context.prompt_input_assessment",
            "does not bind the exact Session Context packet and assessment digest",
        )
    for index, condition in enumerate(manifest["invalidation_conditions"]):
        if (
            condition["kind"] == "canonical_baseline_changed"
            and condition["expected_sha256"]
            != context["canonical_baseline_sha256"]
        ):
            raise _error(
                "mission_context_manifest_invalid",
                f"{location}.context.context_manifest.invalidation_conditions[{index}]",
                "does not bind the Context canonical baseline",
            )
        if (
            condition["kind"] == "renderer_contract_changed"
            and condition["expected_sha256"]
            != _sha256(CONTEXT_RENDERER_CONTRACT_VERSION.encode("utf-8"))
        ):
            raise _error(
                "mission_context_manifest_invalid",
                f"{location}.context.context_manifest.invalidation_conditions[{index}]",
                "does not bind the current Context renderer contract",
            )
    if (
        session["context_revision"] != context["revision"]
        or session["context_manifest_sha256"]
        != context["context_manifest_sha256"]
        or session["context_packet_sha256"] != packet["sha256"]
        or session["context_packet_byte_length"] != packet["byte_length"]
        or session["context_renderer_contract_version"]
        != packet["renderer_contract_version"]
    ):
        raise _error(
            "mission_context_packet_invalid",
            f"{location}.session",
            "does not bind the exact Context manifest revision and packet",
        )
    if is_v3:
        try:
            topology = SessionTopology(session["topology"])
            function = SessionFunction(session["session_function"])
        except (TypeError, ValueError):
            raise _error(
                "mission_contract_invalid",
                f"{location}.session",
                "contains an unsupported topology or Session function",
            ) from None
        if context["topology"] != topology.value or context["session_function"] != function.value:
            raise _error(
                "mission_topology_invalid",
                location,
                "Context and Session do not bind the same topology and function",
            )
        if not session_function_allowed_for_topology(topology, function):
            raise _error(
                "mission_topology_invalid",
                f"{location}.session.session_function",
                "is not owned by the bound Session topology",
            )
        inputs = _validate_input_references(session["input_references"], f"{location}.session.input_references")
        context_inputs = _validate_input_references(context["input_references"], f"{location}.context.input_references")
        requirement = _validate_requirement_ref(
            session["resolution_requirement_ref"],
            f"{location}.session.resolution_requirement_ref",
        )
        context_requirement = _validate_requirement_ref(
            context["resolution_requirement_ref"],
            f"{location}.context.resolution_requirement_ref",
        )
        if canonical_json_bytes(inputs) != canonical_json_bytes(context_inputs) or canonical_json_bytes(requirement) != canonical_json_bytes(context_requirement):
            raise _error(
                "mission_topology_invalid",
                location,
                "Context and Session do not bind the same inputs and resolution requirement",
            )
        if requirement is not None and not clears_requirement(
            requirement["requirement_kind"], function
        ):
            raise _error(
                "mission_topology_invalid",
                f"{location}.session.resolution_requirement_ref",
                "does not match the Session's debt-clearing function",
            )
        if topology is SessionTopology.BRANCH_WORK:
            if (
                session["program_revision"] is None
                or session["explicit_no_program"]
                or session["branch_id"] is None
                or session["branch_revision"] is None
                or session["strategy_id"] is None
                or session["strategy_revision"] is None
                or session["ready_unit_digest"] is None
                or session["support_function"] is not None
                or bool(inputs)
            ):
                raise _error(
                    "mission_topology_invalid",
                    f"{location}.session",
                    "branch_work requires owning program, Branch, Strategy, and ready unit with no support owner or non-owning inputs",
                )
            for record_name, record in (("context", context), ("session", session)):
                for key in ("branch_id", "strategy_id"):
                    _string(record[key], f"{location}.{record_name}.{key}")
                for key in ("branch_revision", "strategy_revision"):
                    _positive_int(record[key], f"{location}.{record_name}.{key}")
                _sha(record["ready_unit_digest"], f"{location}.{record_name}.ready_unit_digest")
        else:
            if (
                session["program_revision"] is not None
                or not session["explicit_no_program"]
                or any(
                    session[key] is not None
                    for key in (
                        "branch_id",
                        "branch_revision",
                        "strategy_id",
                        "strategy_revision",
                        "ready_unit_digest",
                    )
                )
                or session["support_function"] != function.value
                or not inputs
            ):
                raise _error(
                    "mission_topology_invalid",
                    f"{location}.session",
                    "mission_support requires explicit absent owning program, Branch, Strategy, and ready unit plus its exact support function and non-owning input",
                )
    if session["context_id"] != context["context_id"] or _planning_tuple(session) != _planning_tuple(context):
        raise _error("mission_topology_invalid", location, "Context and Session do not bind the same exact planning tuple")
    revisions = _sequence(session["candidate_revisions"], f"{location}.session.candidate_revisions")
    seen: set[str] = set()
    for index, item in enumerate(revisions):
        revision = _mapping(item, f"{location}.session.candidate_revisions[{index}]")
        _exact(revision, _CANDIDATE_REVISION_KEYS, f"{location}.session.candidate_revisions[{index}]")
        identity = _string(revision["candidate_id"], f"{location}.session.candidate_revisions[{index}].candidate_id")
        _positive_int(revision["revision"], f"{location}.session.candidate_revisions[{index}].revision")
        if identity in seen:
            raise _error("mission_topology_invalid", f"{location}.session.candidate_revisions", "contains duplicate candidates")
        seen.add(identity)
    if not isinstance(session["explicit_no_candidate"], bool):
        raise _error("mission_contract_invalid", f"{location}.session.explicit_no_candidate", "must be boolean")
    if bool(revisions) == session["explicit_no_candidate"]:
        raise _error("mission_topology_invalid", f"{location}.session", "frozen candidates and explicit-no-candidate must be exclusive")
    _unique_strings(session["attempt_refs"], f"{location}.session.attempt_refs")
    if session_generation == "current":
        _validate_current_execution_chain(session, f"{location}.session")
    if session["lifecycle"] not in {"planned", "active", "held", "closed"}:
        raise _error("mission_contract_invalid", f"{location}.session.lifecycle", "unsupported lifecycle")
    if session_generation == "current" and session["lifecycle"] == "closed":
        binding = session["semantic_outcome_binding"]
        binding_attempt_id = (
            binding.get("attempt_id") if isinstance(binding, Mapping) else None
        )
        matching = [
            (index, item)
            for index, item in enumerate(session["execution_chain"])
            if binding_attempt_id is not None
            and item["attempt_id"] == binding_attempt_id
        ]
        disposition = (
            matching[0][1]["current_disposition"]
            if len(matching) == 1
            else None
        )
        expected_disposition = (
            None
            if disposition is None
            else {
                "schema_version": 1,
                "kind": "session_attempt_disposition",
                "disposition_id": disposition["disposition_id"],
                "attempt_id": matching[0][1]["attempt_id"],
                "transition_sequence": matching[0][0] + 1,
                "action": "semantic_pending",
                "normalized_reason": "provider_succeeded",
                "termination_observation_sha256": disposition[
                    "termination_observation_sha256"
                ],
            }
        )
        if (
            binding is None
            or disposition is None
            or disposition["action"] != "semantic_pending"
            or disposition["disposition_sha256"]
            != _sha256(canonical_json_bytes(expected_disposition))
        ):
            raise _error(
                "mission_settlement_invalid",
                f"{location}.session.lifecycle",
                "current semantic close requires the exact provider-succeeded disposition; the Store owns final-accounting verification",
            )
    if session["lifecycle"] == "planned" and (
        session["attempt_refs"]
        or (
            session_generation == "current"
            and session["execution_chain"]
        )
    ):
        raise _error(
            "mission_lifecycle_invalid",
            f"{location}.session.attempt_refs",
            "planned Session cannot already bind a Workstation Attempt",
        )
    _validate_semantic_outcome_binding(
        session["semantic_outcome_binding"],
        session=session,
        location=f"{location}.session.semantic_outcome_binding",
    )
    expected_digest = session_plan_digest(session)
    if session["planned_session_digest"] != expected_digest:
        raise _error("mission_topology_invalid", f"{location}.session.planned_session_digest", "does not match the immutable Session plan")


def validate_atomic_session_creation(
    payload: Mapping[str, Any],
    *,
    existing: MissionBundle | None = None,
    composed_context: object | None = None,
    _research_control_snapshot: object | None = None,
) -> OperationResult[AtomicSessionCreation]:
    """Validate one inseparable Context + Session + reservation vector."""

    try:
        document = _mapping(payload, "atomic_session_creation")
        _exact(document, _ATOMIC_KEYS, "atomic_session_creation")
        context = _mapping(document["context"], "atomic_session_creation.context")
        session = _mapping(document["session"], "atomic_session_creation.session")
        reservation_items = _sequence(
            document["reservations"], "atomic_session_creation.reservations"
        )
        if not reservation_items:
            raise _error(
                "mission_accounting_invalid",
                "atomic_session_creation.reservations",
                "must contain the complete nonempty reservation vector",
            )
        reservations: list[Mapping[str, Any]] = []
        reservation_order: list[tuple[str, str]] = []
        for index, item in enumerate(reservation_items):
            location = f"atomic_session_creation.reservations[{index}]"
            reservation = _mapping(item, location)
            _exact(reservation, _RESERVATION_KEYS, location)
            reservation_id = _string(
                reservation["reservation_id"], f"{location}.reservation_id"
            )
            resource_kind = _string(
                reservation["resource_kind"], f"{location}.resource_kind"
            )
            if reservation["session_id"] != session["session_id"]:
                raise _error(
                    "mission_accounting_invalid",
                    f"{location}.session_id",
                    "must bind the planned Session",
                )
            if (
                isinstance(reservation["amount"], bool)
                or not isinstance(reservation["amount"], (int, float))
                or reservation["amount"] <= 0
            ):
                raise _error(
                    "mission_accounting_invalid",
                    f"{location}.amount",
                    "must be positive",
                )
            if (
                reservation["status"] != "reserved"
                or reservation["attempt_id"] is not None
            ):
                raise _error(
                    "mission_accounting_invalid",
                    location,
                    "new Session requires unassigned reserved allocations",
                )
            reservations.append(reservation)
            reservation_order.append((resource_kind, reservation_id))
        if (
            reservation_order != sorted(reservation_order)
            or len(set(reservation_order)) != len(reservation_order)
            or len({item[0] for item in reservation_order})
            != len(reservation_order)
            or len({item[1] for item in reservation_order})
            != len(reservation_order)
        ):
            raise _error(
                "mission_accounting_invalid",
                "atomic_session_creation.reservations",
                "must be sorted and unique by resource kind and reservation identity",
            )
        _validate_context_session(context, session, "atomic_session_creation")
        session_generation = _session_contract_generation(
            session, "atomic_session_creation.session"
        )
        if _research_control_snapshot is not None and (
            existing is None or session_generation != "current"
        ):
            raise _error(
                "research_control_binding_invalid",
                "atomic_session_creation.control_snapshot",
                "is permitted only for current-schema creation against an exact Mission bundle",
            )
        if session_generation == "current":
            reservation_kinds = tuple(item[0] for item in reservation_order)
            if reservation_kinds != CURRENT_ATTEMPT_RESOURCE_KINDS:
                raise _error(
                    "mission_accounting_invalid",
                    "atomic_session_creation.reservations",
                    "current Session requires the exact nine-dimension resource vector",
                )
            for index, reservation in enumerate(reservations):
                amount = _nonnegative_int(
                    reservation["amount"],
                    f"atomic_session_creation.reservations[{index}].amount",
                )
                if amount < 1:
                    raise _error(
                        "mission_accounting_invalid",
                        f"atomic_session_creation.reservations[{index}].amount",
                        "must be a positive signed SQLite INTEGER",
                    )
            policy = _validate_attempt_policy(
                session["attempt_policy"],
                "atomic_session_creation.session.attempt_policy",
            )
            _validate_current_whole_chain_reservation(
                policy,
                {
                    reservation["resource_kind"]: reservation["amount"]
                    for reservation in reservations
                },
                "atomic_session_creation.reservations",
            )
            if int(policy["max_attempts"]) > 1:
                try:
                    from .context_catalog import ComposedContext
                except ImportError as exc:  # pragma: no cover - package wiring failure
                    raise _error(
                        "mission_context_authority_unavailable",
                        "atomic_session_creation.composed_context",
                        str(exc),
                    ) from exc
                if type(composed_context) is not ComposedContext:
                    raise _error(
                        "mission_attempt_policy_invalid",
                        "atomic_session_creation.composed_context",
                        "plural Attempt policy requires the exact issuer-sealed ComposedContext",
                    )
                try:
                    composed_context.verify_issued()
                except (TypeError, ValueError) as exc:
                    raise _error(
                        "mission_attempt_policy_invalid",
                        "atomic_session_creation.composed_context",
                        str(exc),
                    ) from exc
                execution_requirements = composed_context.assignment.execution_policy.document[
                    "execution_policy_requirements"
                ]
                if execution_requirements["resource_minimum"] != "hard":
                    raise _error(
                        "mission_attempt_policy_invalid",
                        "atomic_session_creation.composed_context.execution_policy",
                        "plural Attempt policy requires HARD resource enforcement",
                    )
                if (
                    canonical_json_bytes(composed_context.manifest.document)
                    != canonical_json_bytes(context["context_manifest"])
                    or composed_context.manifest.digest_sha256
                    != context["context_manifest_sha256"]
                ):
                    raise _error(
                        "mission_context_manifest_invalid",
                        "atomic_session_creation.composed_context",
                        "does not bind the exact persisted Context manifest",
                    )
                attachment_count = sum(
                    blob.get("attachment") is not None
                    for entry in composed_context.catalog.document["entries"]
                    for blob in (
                        entry.get("record", {}).get("blobs", [])
                        if isinstance(entry.get("record"), Mapping)
                        else []
                    )
                    if isinstance(blob, Mapping)
                )
                if attachment_count:
                    raise _error(
                        "mission_attempt_policy_invalid",
                        "atomic_session_creation.composed_context.catalog",
                        "plural Attempt policy requires zero Context attachment records",
                    )
        if (
            session["lifecycle"] != "planned"
            or session["attempt_refs"]
            or session["semantic_outcome_binding"] is not None
        ):
            raise _error(
                "mission_topology_invalid",
                "atomic_session_creation.session",
                "initial Session must be planned without Attempt or semantic output",
            )
        if existing is not None:
            source = existing.document
            source_is_current = (
                source["schema_version"] == MISSION_MODEL_SCHEMA_VERSION
            )
            session_is_current = "topology" in session
            if source_is_current != session_is_current:
                raise _error(
                    "mission_contract_invalid",
                    "atomic_session_creation.session",
                    "must use the existing Mission bundle schema generation",
                )
            identities = {
                "context_id": {item["context_id"] for item in source["contexts"]},
                "session_id": {item["session_id"] for item in source["sessions"]},
                "reservation_id": {item["reservation_id"] for item in source["reservations"]},
            }
            for key, record in (("context_id", context), ("session_id", session)):
                if record[key] in identities[key]:
                    raise _error("mission_identity_collision", f"atomic_session_creation.{key}", "already exists")
            if any(
                reservation["reservation_id"] in identities["reservation_id"]
                for reservation in reservations
            ):
                raise _error(
                    "mission_identity_collision",
                    "atomic_session_creation.reservations",
                    "contains an existing reservation identity",
                )
            mission_matches = [
                item for item in source["missions"]
                if item["mission_id"] == session["mission_id"]
            ]
            topology = (
                SessionTopology(session["topology"])
                if session_is_current
                else SessionTopology.BRANCH_WORK
            )
            strategy_matches = (
                [
                    item for item in source["strategies"]
                    if item["strategy_id"] == session["strategy_id"]
                ]
                if topology is SessionTopology.BRANCH_WORK
                else []
            )
            branch_matches = (
                [
                    item for item in source["branches"]
                    if item["branch_id"] == session["branch_id"]
                ]
                if topology is SessionTopology.BRANCH_WORK
                else []
            )
            if len(mission_matches) != 1 or (
                topology is SessionTopology.BRANCH_WORK
                and (len(strategy_matches) != 1 or len(branch_matches) != 1)
            ):
                raise _error("mission_topology_invalid", "atomic_session_creation", "contains unresolved Mission topology")
            mission = mission_matches[0]
            strategy = strategy_matches[0] if strategy_matches else None
            branch = branch_matches[0] if branch_matches else None
            if not mission["effective"] or mission["lifecycle"] != "active":
                raise _error("mission_stale_control", "atomic_session_creation.session.mission_id", "Mission is not the effective active controller")
            if topology is SessionTopology.BRANCH_WORK:
                if strategy is None or branch is None:
                    raise _error(
                        "mission_topology_invalid",
                        "atomic_session_creation.session",
                        "does not resolve its Strategy and Branch owners",
                    )
                if (
                    strategy["mission_id"] != mission["mission_id"]
                    or strategy["branch_id"] != session["branch_id"]
                    or not strategy["is_current"]
                    or strategy["lifecycle"] != "active"
                    or branch["current_strategy_id"] != strategy["strategy_id"]
                ):
                    raise _error("mission_topology_invalid", "atomic_session_creation.session", "crosses its Strategy topology")
                if source_is_current:
                    selected = strategy["decision_capsule"]["selected_ready_unit"]
                    if (
                        selected is None
                        or session["ready_unit_digest"] != strategy["decision_capsule_sha256"]
                        or selected["unit_kind"] != session["session_function"]
                        or selected["question"] != session["question"]
                        or selected["output_contract_sha256"] != session["output_contract_sha256"]
                        or canonical_json_bytes(selected["resolution_requirement_ref"])
                        != canonical_json_bytes(session["resolution_requirement_ref"])
                    ):
                        raise _error(
                            "mission_topology_invalid",
                            "atomic_session_creation.session.ready_unit_digest",
                            "does not bind the current selected Strategy unit",
                        )
            revision_failed = session["mission_revision"] != mission["revision"]
            if topology is SessionTopology.BRANCH_WORK:
                if strategy is None or branch is None:
                    raise _error(
                        "mission_topology_invalid",
                        "atomic_session_creation.session",
                        "does not resolve its Strategy and Branch owners",
                    )
                revision_failed = revision_failed or (
                    session["strategy_revision"] != strategy["revision"]
                    or session["branch_revision"] != branch["revision"]
                )
            if revision_failed:
                raise _error("mission_stale_control", "atomic_session_creation.session", "does not bind current topology revisions")
            authorization = next(
                item for item in source["authorizations"]
                if item["authorization_id"] == mission["authorization_id"]
            )
            current_usage = None
            if source_is_current and _research_control_snapshot is not None:
                try:
                    from .workspace_store import (
                        ResearchControlStoreSnapshot,
                        WorkspaceIntegrityError,
                    )
                except ImportError as exc:  # pragma: no cover - package wiring failure
                    raise _error(
                        "research_control_binding_invalid",
                        "atomic_session_creation.control_snapshot",
                        str(exc),
                    ) from exc
                if type(_research_control_snapshot) is not ResearchControlStoreSnapshot:
                    raise _error(
                        "research_control_binding_invalid",
                        "atomic_session_creation.control_snapshot",
                        "requires an exact store-issued research-control snapshot",
                    )
                try:
                    _research_control_snapshot.verify_issued()
                except (TypeError, ValueError, WorkspaceIntegrityError) as exc:
                    raise _error(
                        "research_control_binding_invalid",
                        "atomic_session_creation.control_snapshot",
                        str(exc),
                    ) from exc
                if (
                    existing is None
                    or existing.digest_sha256
                    != _research_control_snapshot.mission_bundle_sha256
                    or source["project_id"] != _research_control_snapshot.project_id
                ):
                    raise _error(
                        "research_control_binding_stale",
                        "atomic_session_creation.control_snapshot",
                        "does not bind the exact current Mission bundle",
                    )
                usage_by_authorization = _mapping(
                    _research_control_snapshot.current_authorization_resource_usage,
                    "atomic_session_creation.current_authorization_resource_usage",
                )
                current_usage = _current_resource_vector(
                    usage_by_authorization.get(authorization["authorization_id"]),
                    "atomic_session_creation.current_authorization_resource_usage"
                    f".{authorization['authorization_id']}",
                    positive=False,
                )
            for reservation in reservations:
                resource_kind = reservation["resource_kind"]
                ceiling = authorization["resource_ceilings"].get(resource_kind)
                existing_total = (
                    current_usage[resource_kind]
                    if current_usage is not None
                    else sum(
                        item["amount"]
                        for item in source["reservations"]
                        if item["status"] != "released"
                        and next(
                            session_item for session_item in source["sessions"]
                            if session_item["session_id"] == item["session_id"]
                        )["authorization_id"]
                        == authorization["authorization_id"]
                        and item["resource_kind"] == resource_kind
                    )
                )
                if (
                    ceiling is not None
                    and existing_total + reservation["amount"] > ceiling
                ):
                    raise _error(
                        "mission_accounting_invalid",
                        "atomic_session_creation.reservations",
                        f"{resource_kind} exceeds the effective authorization ceiling",
                    )
            active_sessions = sum(
                item["authorization_id"] == authorization["authorization_id"]
                and item["lifecycle"] != "closed"
                for item in source["sessions"]
            )
            session_ceiling = authorization["resource_ceilings"].get("session_count")
            if session_ceiling is not None and active_sessions + 1 > session_ceiling:
                raise _error("mission_accounting_invalid", "atomic_session_creation.session", "exceeds the aggregate Session ceiling")
            if (
                session["project_id"] != source["project_id"]
                or session["coordination_epoch"] != source["coordination_epoch"]
                or session["authorization_id"]
                != source["effective_authorization_id"]
                or session["authorization_id"] != mission["authorization_id"]
                or session["authorization_revision"]
                != authorization["authorization_revision"]
                or session["control_revision"] != mission["control_revision"]
                or session["control_revision"] < authorization["control_revision"]
            ):
                raise _error(
                    "mission_stale_control",
                    "atomic_session_creation.session",
                    "does not bind the exact project, epoch, authorization floor, and current Mission control revision",
                )
            if session["requested_action"] not in authorization["allowed_actions"]:
                raise _error("mission_authority_violation", "atomic_session_creation.session.requested_action", "is outside Mission authorization")
            if session["program_revision"] is not None:
                program_id = session["program_revision"].split("@", 1)[0]
                if program_id not in authorization["allowed_program_ids"]:
                    raise _error("mission_authority_violation", "atomic_session_creation.session.program_revision", "is outside Mission authorization")
            elif not authorization["allow_no_program"]:
                raise _error("mission_authority_violation", "atomic_session_creation.session.explicit_no_program", "effective authorization does not permit no-program Session")
        digest = _sha256(canonical_json_bytes(document))
        value = AtomicSessionCreation(
            context,
            session,
            tuple(reservations),
            digest,
            composed_context,
            _research_control_snapshot,
        )
    except _MissionContractError as exc:
        return _failure(exc)
    return OperationResult(
        value=value,
        metrics={"atomic_records": 2 + len(reservations)},
    )


def apply_atomic_session_creation(
    bundle: MissionBundle,
    creation: AtomicSessionCreation,
) -> OperationResult[MissionBundle]:
    """Append one validated Context/Session/Reservation unit atomically."""

    try:
        if type(bundle) is not MissionBundle or type(creation) is not AtomicSessionCreation:
            raise _error(
                "mission_transition_invalid",
                "atomic_session_creation",
                "requires exact MissionBundle and AtomicSessionCreation values",
            )
        material = {
            "context": deep_thaw(creation.context),
            "session": deep_thaw(creation.session),
            "reservations": [
                deep_thaw(item) for item in creation.reservations
            ],
        }
        validated_creation = validate_atomic_session_creation(
            material,
            existing=bundle,
            composed_context=creation._composed_context,
            _research_control_snapshot=creation._research_control_snapshot,
        )
        if (
            not validated_creation.ok
            or validated_creation.value is None
            or validated_creation.value.digest_sha256 != creation.digest_sha256
        ):
            return OperationResult(
                value=None, failure=validated_creation.failure
            )
        document = deep_thaw(bundle.document)
        document["contexts"].append(deep_thaw(creation.context))
        document["sessions"].append(deep_thaw(creation.session))
        document["reservations"].extend(
            deep_thaw(item) for item in creation.reservations
        )
        missions = [
            item
            for item in document["missions"]
            if item["mission_id"] == creation.session["mission_id"]
        ]
        if len(missions) != 1:
            raise _error(
                "mission_topology_invalid",
                "atomic_session_creation.session.mission_id",
                "does not identify one Mission control head",
            )
        before_control = missions[0]["control_revision"]
        if creation.session["control_revision"] != before_control:
            raise _error(
                "mission_stale_control",
                "atomic_session_creation.session.control_revision",
                "does not match the current Mission control revision",
            )
        missions[0]["control_revision"] = before_control + 1
        validated = validate_mission_bundle(document)
        if not validated.ok:
            return validated
        return OperationResult(
            value=validated.value,
            metrics={
                "atomic_records_appended": 2 + len(creation.reservations),
                "reservation_records_appended": len(creation.reservations),
                "mission_control_revision_before": before_control,
                "mission_control_revision_after": before_control + 1,
            },
        )
    except _MissionContractError as exc:
        return _failure(exc)


def _validate_mission_bundle_uncached(
    document: Mapping[str, Any],
) -> OperationResult[MissionBundle]:
    """Validate the complete closed Mission topology and accounting ledger."""

    try:
        root = _mapping(document, "mission_bundle")
        _exact(root, _BUNDLE_KEYS, "mission_bundle")
        schema_version = root["schema_version"]
        if (
            schema_version != MISSION_MODEL_SCHEMA_VERSION
            or root["kind"] != "research_mission_bundle"
        ):
            raise _error("mission_contract_invalid", "mission_bundle", "unsupported schema or kind")
        if (
            root["authority_class"] != "non_authoritative"
            or root["coordination_mode"] != "bounded_autonomous_control"
        ):
            raise _error(
                "mission_authority_violation",
                "mission_bundle",
                "Mission control must remain proof-neutral and bounded",
            )
        project_id = _string(root["project_id"], "mission_bundle.project_id")
        epoch = _string(root["coordination_epoch"], "mission_bundle.coordination_epoch")
        evaluated_at = _iso(root["evaluated_at"], "mission_bundle.evaluated_at")
        if evaluated_at is None:
            raise _error("mission_contract_invalid", "mission_bundle.evaluated_at", "must be an exact timestamp")
        effective_authorization_id = _string(
            root["effective_authorization_id"],
            "mission_bundle.effective_authorization_id",
        )
        authorizations = _unique_records(root["authorizations"], location="mission_bundle.authorizations", keys=_AUTHORIZATION_KEYS, identity_key="authorization_id")
        missions = _unique_mission_records(
            root["missions"], location="mission_bundle.missions"
        )
        branches = _unique_records(root["branches"], location="mission_bundle.branches", keys=_BRANCH_KEYS, identity_key="branch_id")
        strategies = _unique_records(root["strategies"], location="mission_bundle.strategies", keys=_STRATEGY_KEYS, identity_key="strategy_id")
        contexts = _unique_records(root["contexts"], location="mission_bundle.contexts", keys=_CONTEXT_KEYS, identity_key="context_id")
        sessions = _unique_session_records(
            root["sessions"], location="mission_bundle.sessions"
        )
        candidates = _unique_records(root["candidates"], location="mission_bundle.candidates", keys=_CANDIDATE_KEYS, identity_key="candidate_id")
        reservations = _unique_records(root["reservations"], location="mission_bundle.reservations", keys=_RESERVATION_KEYS, identity_key="reservation_id")
        holds = _unique_records(root["holds"], location="mission_bundle.holds", keys=_HOLD_KEYS, identity_key="hold_id")
        attempt_references = _unique_attempt_reference_records(
            root["attempt_references"],
            location="mission_bundle.attempt_references",
        )
        settlements = _unique_records(root["settlements"], location="mission_bundle.settlements", keys=_SETTLEMENT_KEYS, identity_key="settlement_id")
        settled_session_ids = {
            settlement["session_id"] for settlement in settlements
        }

        auth_by_id = {item["authorization_id"]: item for item in authorizations}
        for index, authorization in enumerate(authorizations):
            _authorization(authorization, f"mission_bundle.authorizations[{index}]")
            if authorization["project_id"] != project_id or authorization["coordination_epoch"] != epoch:
                raise _error("mission_topology_invalid", f"mission_bundle.authorizations[{index}]", "crosses project or coordination epoch")
            if authorization["mode"] == "restrictive_descendant":
                parent = auth_by_id.get(authorization["parent_authorization_id"])
                if parent is None:
                    raise _error("mission_topology_invalid", f"mission_bundle.authorizations[{index}].parent_authorization_id", "is unresolved")
                failure = restrictive_subset_failure(parent, authorization)
                if failure is not None:
                    raise _error(failure.code, failure.location, failure.message)
            elif authorization["mode"] in {"owner_expansion", "system_expansion"}:
                parent = auth_by_id.get(authorization["parent_authorization_id"])
                if parent is None:
                    raise _error("mission_topology_invalid", f"mission_bundle.authorizations[{index}].parent_authorization_id", "is unresolved")
                if any(
                    authorization[key] != parent[key]
                    for key in ("project_id", "coordination_epoch")
                ):
                    raise _error("mission_authorization_invalid", f"mission_bundle.authorizations[{index}]", "authorization expansion cannot cross project or coordination epoch")
                if authorization["authorization_revision"] <= parent["authorization_revision"]:
                    raise _error("mission_authorization_invalid", f"mission_bundle.authorizations[{index}].authorization_revision", "authorization expansion must advance the authorization revision")
                if authorization["control_revision"] < parent["control_revision"]:
                    raise _error("mission_authorization_invalid", f"mission_bundle.authorizations[{index}].control_revision", "authorization expansion cannot reset control revision")

        effective_authorization = auth_by_id.get(effective_authorization_id)
        if effective_authorization is None:
            raise _error("mission_authorization_invalid", "mission_bundle.effective_authorization_id", "is unresolved")
        if any(
            item["parent_authorization_id"] == effective_authorization_id
            for item in authorizations
        ):
            raise _error("mission_authorization_invalid", "mission_bundle.effective_authorization_id", "must identify the restrictive leaf, not an ancestor")
        effective_expiry = _iso(
            effective_authorization["expires_at"],
            "mission_bundle.effective_authorization.expires_at",
        )
        has_live_control = any(
            mission["lifecycle"] == "active" and mission["effective"]
            for mission in missions
        ) or any(session["lifecycle"] in {"planned", "active"} for session in sessions)
        if (
            has_live_control
            and effective_expiry is not None
            and evaluated_at >= effective_expiry
        ):
            raise _error("mission_authorization_expired", "mission_bundle.effective_authorization_id", "effective authorization is expired at evaluated_at")

        mission_by_id = {item["mission_id"]: item for item in missions}
        effective = []
        for index, mission in enumerate(missions):
            for key in ("project_id", "coordination_epoch"):
                expected = project_id if key == "project_id" else epoch
                if mission[key] != expected:
                    raise _error("mission_topology_invalid", f"mission_bundle.missions[{index}].{key}", "crosses bundle scope")
            if mission["authorization_id"] not in auth_by_id:
                raise _error("mission_topology_invalid", f"mission_bundle.missions[{index}].authorization_id", "is unresolved")
            _positive_int(mission["control_revision"], f"mission_bundle.missions[{index}].control_revision")
            _positive_int(mission["revision"], f"mission_bundle.missions[{index}].revision")
            if mission["control_revision"] < auth_by_id[mission["authorization_id"]]["control_revision"]:
                raise _error(
                    "mission_stale_control",
                    f"mission_bundle.missions[{index}].control_revision",
                    "precedes its authorization issuance floor",
                )
            if mission["lifecycle"] not in {"planned", "active", "held", "closed"}:
                raise _error("mission_contract_invalid", f"mission_bundle.missions[{index}].lifecycle", "unsupported lifecycle")
            fence_reason = mission["fence_reason"]
            fenced_at = _iso(
                mission["fenced_at"],
                f"mission_bundle.missions[{index}].fenced_at",
            )
            if (fence_reason is None) != (fenced_at is None):
                raise _error(
                    "mission_contract_invalid",
                    f"mission_bundle.missions[{index}]",
                    "fence reason and immutable fence timestamp must appear together",
                )
            if fenced_at is not None and fenced_at > evaluated_at:
                raise _error(
                    "mission_contract_invalid",
                    f"mission_bundle.missions[{index}].fenced_at",
                    "cannot be later than bundle evaluated_at",
                )
            if mission["lifecycle"] == "held":
                try:
                    MissionFenceReason(fence_reason)
                except (TypeError, ValueError):
                    raise _error(
                        "mission_contract_invalid",
                        f"mission_bundle.missions[{index}].fence_reason",
                        "held Mission requires an allowed fence reason",
                    ) from None
            elif mission["lifecycle"] in {"planned", "active"} and fence_reason is not None:
                raise _error(
                    "mission_contract_invalid",
                    f"mission_bundle.missions[{index}].fence_reason",
                    "actionable Mission cannot carry a terminal fence reason",
                )
            elif mission["lifecycle"] == "closed" and fence_reason is not None:
                try:
                    MissionFenceReason(fence_reason)
                except (TypeError, ValueError):
                    raise _error(
                        "mission_contract_invalid",
                        f"mission_bundle.missions[{index}].fence_reason",
                        "closed Mission carries an unsupported historical fence reason",
                    ) from None
            if not isinstance(mission["autonomous"], bool) or not isinstance(mission["effective"], bool):
                raise _error("mission_contract_invalid", f"mission_bundle.missions[{index}]", "autonomous and effective must be boolean")
            if mission["lifecycle"] == "held" and mission["effective"]:
                raise _error(
                    "mission_topology_invalid",
                    f"mission_bundle.missions[{index}].effective",
                    "held Mission must be ineffective",
                )
            if mission["effective"] and mission["autonomous"]:
                effective.append(mission["mission_id"])
                if mission["lifecycle"] != "active":
                    raise _error("mission_topology_invalid", f"mission_bundle.missions[{index}]", "effective autonomous Mission must be active")
                if mission["authorization_id"] != effective_authorization_id:
                    raise _error("mission_authorization_invalid", f"mission_bundle.missions[{index}].authorization_id", "effective Mission must bind the effective restrictive authorization head")
            if "unresolved_decision_bundle_ceiling" in mission:
                ceiling = mission["unresolved_decision_bundle_ceiling"]
                if isinstance(ceiling, bool) or not isinstance(ceiling, int) or ceiling < 1:
                    raise _error(
                        "mission_contract_invalid",
                        f"mission_bundle.missions[{index}].unresolved_decision_bundle_ceiling",
                        "legacy inert metadata must remain a positive integer",
                    )
        active_autonomous = [
            item for item in missions
            if item["autonomous"] is True and item["lifecycle"] == "active"
        ]
        if len(effective) > 1 or (active_autonomous and len(effective) != 1):
            raise _error("mission_effective_conflict", "mission_bundle.missions", "allows at most one effective autonomous Mission and requires it while autonomous work is active")

        strategy_by_id = {item["strategy_id"]: item for item in strategies}
        branch_by_id = {item["branch_id"]: item for item in branches}
        for index, strategy in enumerate(strategies):
            _positive_int(strategy["revision"], f"mission_bundle.strategies[{index}].revision")
            if strategy["mission_id"] not in mission_by_id or strategy["branch_id"] not in branch_by_id:
                raise _error("mission_topology_invalid", f"mission_bundle.strategies[{index}]", "contains an unresolved Mission or Branch")
            if strategy["lifecycle"] not in {"planned", "active", "dormant", "closed"}:
                raise _error("mission_contract_invalid", f"mission_bundle.strategies[{index}].lifecycle", "unsupported lifecycle")
            if not isinstance(strategy["is_current"], bool):
                raise _error("mission_contract_invalid", f"mission_bundle.strategies[{index}].is_current", "must be boolean")
            if schema_version == MISSION_MODEL_SCHEMA_VERSION:
                _validate_strategy_v3(strategy, f"mission_bundle.strategies[{index}]")
                branch = branch_by_id[strategy["branch_id"]]
                if strategy["is_current"] and strategy["branch_revision"] != branch[
                    "revision"
                ]:
                    raise _error(
                        "mission_stale_control",
                        f"mission_bundle.strategies[{index}].branch_revision",
                        "does not bind the current Branch revision",
                    )
                if (
                    not strategy["is_current"]
                    and strategy["branch_revision"] > branch["revision"]
                ):
                    raise _error(
                        "mission_stale_control",
                        f"mission_bundle.strategies[{index}].branch_revision",
                        "historical Strategy cannot bind a future Branch revision",
                    )
        for index, mission in enumerate(missions):
            declared = _unique_strings(mission["strategy_ids"], f"mission_bundle.missions[{index}].strategy_ids")
            actual = tuple(sorted(item["strategy_id"] for item in strategies if item["mission_id"] == mission["mission_id"]))
            if tuple(sorted(declared)) != actual:
                raise _error("mission_topology_invalid", f"mission_bundle.missions[{index}].strategy_ids", "does not exactly enumerate owned Strategies")
            authorization = auth_by_id[mission["authorization_id"]]
            if any(
                strategy_by_id[strategy_id]["branch_id"]
                not in authorization["allowed_branch_ids"]
                for strategy_id in declared
            ):
                raise _error("mission_authority_violation", f"mission_bundle.missions[{index}].strategy_ids", "contains a Branch outside the bound authorization")
        for index, branch in enumerate(branches):
            _positive_int(branch["revision"], f"mission_bundle.branches[{index}].revision")
            if branch["project_id"] != project_id:
                raise _error("mission_topology_invalid", f"mission_bundle.branches[{index}].project_id", "crosses project")
            if branch["coordination_epoch"] != epoch:
                raise _error("mission_topology_invalid", f"mission_bundle.branches[{index}].coordination_epoch", "crosses coordination epoch")
            if branch["disposition_actor_kind"] == "mission":
                raise _error("mission_authority_violation", f"mission_bundle.branches[{index}].disposition_actor_kind", "a Mission cannot disposition a Branch")
            current = [item for item in strategies if item["branch_id"] == branch["branch_id"] and item["is_current"] is True]
            if len(current) != 1 or current[0]["strategy_id"] != branch["current_strategy_id"]:
                raise _error("mission_topology_invalid", f"mission_bundle.branches[{index}].current_strategy_id", "must identify the sole current Strategy")
            if schema_version == MISSION_MODEL_SCHEMA_VERSION:
                current_attention = current[0]["attention_state"]
                if current_attention in {"active", "ready_unallocated"}:
                    branch_binding_invalid = (
                        branch["lifecycle"] != "active"
                        or branch["current_disposition"] != "continue"
                    )
                elif current_attention == "dormant":
                    branch_binding_invalid = (
                        branch["lifecycle"] != "dormant"
                        or branch["current_disposition"] != "pause"
                    )
                else:
                    branch_binding_invalid = True
                if branch_binding_invalid:
                    raise _error(
                        "mission_topology_invalid",
                        f"mission_bundle.branches[{index}]",
                        "does not agree with its current Strategy attention state",
                    )
            if branch["current_disposition"] not in {"continue", "pause", "exclude", "supersede"}:
                raise _error("mission_contract_invalid", f"mission_bundle.branches[{index}].current_disposition", "unsupported Branch disposition")
            if branch["lifecycle"] not in {"active", "dormant", "closed"}:
                raise _error("mission_contract_invalid", f"mission_bundle.branches[{index}].lifecycle", "unsupported lifecycle")

        context_by_id = {item["context_id"]: item for item in contexts}
        session_by_id = {item["session_id"]: item for item in sessions}
        candidate_by_id = {item["candidate_id"]: item for item in candidates}
        if len(contexts) != len(sessions) or any(
            sum(session["context_id"] == context["context_id"] for session in sessions) != 1
            for context in contexts
        ):
            raise _error("mission_topology_invalid", "mission_bundle.contexts", "each Context must be created with exactly one planned Session")
        for index, candidate in enumerate(candidates):
            from .candidate_contract import validate_candidate_revision

            candidate_validation = validate_candidate_revision(candidate)
            if not candidate_validation.ok:
                assert candidate_validation.failure is not None
                raise _error(
                    candidate_validation.failure.code,
                    f"mission_bundle.candidates[{index}].{candidate_validation.failure.location}",
                    candidate_validation.failure.message,
                )
            if candidate["branch_id"] not in branch_by_id:
                raise _error("mission_topology_invalid", f"mission_bundle.candidates[{index}].branch_id", "is unresolved")
        for index, session in enumerate(sessions):
            context = context_by_id.get(session["context_id"])
            if context is None:
                raise _error("mission_topology_invalid", f"mission_bundle.sessions[{index}].context_id", "is unresolved")
            _validate_context_session(context, session, f"mission_bundle.sessions[{index}]")
            if session["project_id"] != project_id or session["coordination_epoch"] != epoch:
                raise _error("mission_topology_invalid", f"mission_bundle.sessions[{index}]", "crosses project or coordination epoch")
            if session["mission_id"] not in mission_by_id:
                raise _error("mission_topology_invalid", f"mission_bundle.sessions[{index}]", "contains an unresolved Mission reference")
            topology = (
                SessionTopology(session["topology"])
                if schema_version == MISSION_MODEL_SCHEMA_VERSION
                else SessionTopology.BRANCH_WORK
            )
            strategy = None
            branch = None
            if topology is SessionTopology.BRANCH_WORK:
                if session["strategy_id"] not in strategy_by_id or session["branch_id"] not in branch_by_id:
                    raise _error("mission_topology_invalid", f"mission_bundle.sessions[{index}]", "contains unresolved Branch-work topology references")
                strategy = strategy_by_id[session["strategy_id"]]
                branch = branch_by_id[session["branch_id"]]
                if strategy["mission_id"] != session["mission_id"] or strategy["branch_id"] != session["branch_id"]:
                    raise _error("mission_topology_invalid", f"mission_bundle.sessions[{index}]", "crosses its Strategy topology")
                if (
                    schema_version == MISSION_MODEL_SCHEMA_VERSION
                    and session["lifecycle"] in {"planned", "active"}
                ):
                    selected = strategy["decision_capsule"]["selected_ready_unit"]
                    if (
                        selected is None
                        or session["ready_unit_digest"] != strategy["decision_capsule_sha256"]
                        or selected["unit_kind"] != session["session_function"]
                        or selected["question"] != session["question"]
                        or selected["output_contract_sha256"] != session["output_contract_sha256"]
                        or canonical_json_bytes(selected["resolution_requirement_ref"])
                        != canonical_json_bytes(session["resolution_requirement_ref"])
                    ):
                        raise _error(
                            "mission_topology_invalid",
                            f"mission_bundle.sessions[{index}].ready_unit_digest",
                            "does not bind and faithfully instantiate the selected Strategy ready unit",
                        )
            elif session["candidate_revisions"] or not session["explicit_no_candidate"]:
                raise _error(
                    "mission_topology_invalid",
                    f"mission_bundle.sessions[{index}].candidate_revisions",
                    "mission_support uses non-owning input references rather than frozen owned Candidates",
                )
            mission = mission_by_id[session["mission_id"]]
            authorization = auth_by_id.get(session["authorization_id"])
            if authorization is None:
                raise _error(
                    "mission_topology_invalid",
                    f"mission_bundle.sessions[{index}].authorization_id",
                    "does not resolve its immutable authorization binding",
                )
            if session["lifecycle"] in {"planned", "active"}:
                topology_revision_failed = session["mission_revision"] != mission["revision"]
                if topology is SessionTopology.BRANCH_WORK:
                    if strategy is None or branch is None:
                        raise _error(
                            "mission_topology_invalid",
                            f"mission_bundle.sessions[{index}]",
                            "does not resolve its Strategy and Branch owners",
                        )
                    topology_revision_failed = topology_revision_failed or (
                        session["strategy_revision"] != strategy["revision"]
                        or session["branch_revision"] != branch["revision"]
                    )
                if topology_revision_failed:
                    raise _error("mission_stale_control", f"mission_bundle.sessions[{index}]", "does not bind current topology revisions")
                if (
                    session["authorization_id"] != mission["authorization_id"]
                    or session["authorization_revision"]
                    != authorization["authorization_revision"]
                    or session["control_revision"] < authorization["control_revision"]
                    or session["control_revision"] > mission["control_revision"]
                ):
                    raise _error(
                        "mission_stale_control",
                        f"mission_bundle.sessions[{index}]",
                        "does not bind its authorization floor and a realized Mission control revision",
                    )
                common_current_binding_failed = session["authorization_id"] != effective_authorization_id
                if topology is SessionTopology.BRANCH_WORK:
                    if strategy is None or branch is None:
                        raise _error(
                            "mission_topology_invalid",
                            f"mission_bundle.sessions[{index}]",
                            "does not resolve its Strategy and Branch owners",
                        )
                    common_current_binding_failed = common_current_binding_failed or (
                        not strategy["is_current"]
                        or strategy["lifecycle"] != "active"
                        or branch["current_strategy_id"] != strategy["strategy_id"]
                    )
                actionable_binding_failed = (
                    mission["lifecycle"] != "active"
                    or not mission["effective"]
                )
                if (
                    common_current_binding_failed
                    or actionable_binding_failed
                ):
                    raise _error(
                        "mission_stale_control",
                        f"mission_bundle.sessions[{index}].mission_id",
                        "actionable Session must bind the current effective Mission and its topology owners",
                    )
            elif session["lifecycle"] == "held":
                historical_revision_invalid = (
                    session["mission_revision"] > mission["revision"]
                    or session["authorization_revision"]
                    > authorization["authorization_revision"]
                    or session["control_revision"] < authorization["control_revision"]
                    or session["control_revision"] > mission["control_revision"]
                )
                if topology is SessionTopology.BRANCH_WORK:
                    if strategy is None or branch is None:
                        raise _error(
                            "mission_topology_invalid",
                            f"mission_bundle.sessions[{index}]",
                            "does not resolve its Strategy and Branch owners",
                        )
                    historical_revision_invalid = historical_revision_invalid or (
                        session["strategy_revision"] > strategy["revision"]
                        or session["branch_revision"] > branch["revision"]
                    )
                historical_binding_failed = (
                    mission["lifecycle"] != "held"
                    or mission["effective"]
                    or mission["fence_reason"] is None
                    or mission["fenced_at"] is None
                    or session["authorization_id"] != mission["authorization_id"]
                    or session["authorization_revision"]
                    != authorization["authorization_revision"]
                )
                if historical_revision_invalid or historical_binding_failed:
                    raise _error(
                        "mission_stale_control",
                        f"mission_bundle.sessions[{index}]",
                        "held Session does not preserve its exact historical fenced binding",
                    )
            elif (
                session["authorization_revision"]
                != authorization["authorization_revision"]
                or session["authorization_id"] != mission["authorization_id"]
                or session["control_revision"] < authorization["control_revision"]
                or session["control_revision"] > mission["control_revision"]
            ):
                raise _error(
                    "mission_topology_invalid",
                    f"mission_bundle.sessions[{index}].authorization_revision",
                    "historical Session claims an unrealized authorization or Mission control revision",
                )
            if session["requested_action"] not in authorization["allowed_actions"]:
                raise _error("mission_authority_violation", f"mission_bundle.sessions[{index}].requested_action", "is outside Mission authorization")
            if session["program_revision"] is not None:
                program_id = session["program_revision"].split("@", 1)[0]
                if program_id not in authorization["allowed_program_ids"]:
                    raise _error("mission_authority_violation", f"mission_bundle.sessions[{index}].program_revision", "is outside Mission authorization")
            elif not authorization["allow_no_program"]:
                raise _error("mission_authority_violation", f"mission_bundle.sessions[{index}].explicit_no_program", "effective authorization does not permit an explicit no-program Session")
            if schema_version == MISSION_MODEL_SCHEMA_VERSION and topology is SessionTopology.MISSION_SUPPORT:
                historical_support_input = (
                    session["lifecycle"] == "closed"
                    or session["session_id"] in settled_session_ids
                )
                for reference in session["input_references"]:
                    if reference["kind"] == "program":
                        program_id = reference["identity"].split("@", 1)[0]
                        if program_id not in authorization["allowed_program_ids"]:
                            raise _error(
                                "mission_authority_violation",
                                f"mission_bundle.sessions[{index}].input_references",
                                "contains a program input outside Mission authorization",
                            )
                    elif reference["kind"] == "branch":
                        referenced_branch = branch_by_id.get(reference["identity"])
                        if (
                            reference["identity"] not in authorization["allowed_branch_ids"]
                            or referenced_branch is None
                            or (
                                referenced_branch["revision"]
                                < reference["revision"]
                                if historical_support_input
                                else referenced_branch["revision"]
                                != reference["revision"]
                            )
                        ):
                            raise _error(
                                "mission_topology_invalid",
                                f"mission_bundle.sessions[{index}].input_references",
                                "contains an unauthorized or stale Branch input",
                            )
                    elif reference["kind"] == "candidate":
                        referenced_candidate = candidate_by_id.get(reference["identity"])
                        if (
                            referenced_candidate is None
                            or (
                                referenced_candidate["revision"]
                                < reference["revision"]
                                if historical_support_input
                                else referenced_candidate["revision"]
                                != reference["revision"]
                            )
                            or referenced_candidate["branch_id"]
                            not in authorization["allowed_branch_ids"]
                        ):
                            raise _error(
                                "mission_authority_violation",
                                f"mission_bundle.sessions[{index}].input_references",
                                "contains an unauthorized, stale, or unresolved Candidate input",
                            )
                    else:
                        # Evidence is immutable and has no Branch owner.  The
                        # sole WorkspaceStore/CAS boundary reconstructs its
                        # exact digest, closure, and blob before creation.
                        continue
            for frozen in session["candidate_revisions"]:
                candidate = candidate_by_id.get(frozen["candidate_id"])
                historical_candidate_input = (
                    session["lifecycle"] == "closed"
                    or session["session_id"] in settled_session_ids
                    or _has_exact_provider_succeeded_semantic_pending_disposition(
                        session
                    )
                )
                revision_matches = (
                    candidate is not None
                    and (
                        candidate["revision"] >= frozen["revision"]
                        if historical_candidate_input
                        else candidate["revision"] == frozen["revision"]
                    )
                )
                if candidate is None or not revision_matches or candidate["branch_id"] != session["branch_id"]:
                    raise _error("mission_topology_invalid", f"mission_bundle.sessions[{index}].candidate_revisions", "does not bind an exact Candidate revision on the Session Branch")

        attempt_reference_by_id = {
            item["attempt_id"]: item for item in attempt_references
        }
        for index, reference in enumerate(attempt_references):
            location = f"mission_bundle.attempt_references[{index}]"
            generation = _attempt_reference_generation(reference, location)
            for key in (
                "attempt_id",
                "session_id",
                "execution_intent_id",
            ):
                _string(reference[key], f"{location}.{key}")
            if generation == "current":
                if reference["contract_version"] != 2:
                    raise _error(
                        "mission_contract_invalid",
                        f"{location}.contract_version",
                        "current PREPARED Attempt identity requires contract version 2",
                    )
                for key in ("allocation_id", "attempt_chain_id", "fence_id"):
                    _string(reference[key], f"{location}.{key}")
                for key in (
                    "intent_sha256",
                    "allocation_sha256",
                    "intent_binding_digest",
                    "journal_record_sha256",
                    "staged_inventory_sha256",
                    "prepared_receipt_sha256",
                    "fence_sha256",
                ):
                    _sha(reference[key], f"{location}.{key}")
                if reference["journal_schema_version"] != 6:
                    raise _error(
                        "mission_contract_invalid",
                        f"{location}.journal_schema_version",
                        "current PREPARED identity binds Workstation journal v6",
                    )
                sequence = _positive_int(
                    reference["attempt_sequence"],
                    f"{location}.attempt_sequence",
                )
                previous = reference["previous_attempt_id"]
                if previous is not None:
                    _string(previous, f"{location}.previous_attempt_id")
                if (sequence == 1) != (previous is None):
                    raise _error(
                        "mission_attempt_chain_invalid",
                        location,
                        "Attempt sequence and predecessor identity disagree",
                    )
            else:
                for key in (
                    "intent_sha256",
                    "result_envelope_sha256",
                    "semantic_intent_sha256",
                    "input_artifact_sha256",
                ):
                    _sha(reference[key], f"{location}.{key}")
            _positive_int(
                reference["session_revision"],
                f"{location}.session_revision",
            )
            if reference["attempt_owner"] != "workstation_control":
                raise _error(
                    "mission_authority_violation",
                    f"{location}.attempt_owner",
                    "Attempt identity must remain Workstation-owned",
                )
            if generation == "legacy" and reference["observed_lifecycle"] not in {
                "planned",
                "leased",
                "running",
                "succeeded",
                "failed",
                "cancelled",
                "unknown",
            }:
                raise _error(
                    "mission_contract_invalid",
                    f"{location}.observed_lifecycle",
                    "unsupported historical Workstation lifecycle",
                )
            session = session_by_id.get(reference["session_id"])
            if (
                session is None
                or reference["attempt_id"] not in session["attempt_refs"]
                or reference["session_revision"] != session["revision"]
                or _session_contract_generation(
                    session, f"{location}.session"
                )
                != generation
            ):
                raise _error(
                    "mission_topology_invalid",
                    location,
                    "does not resolve the exact same-generation Session reference binding",
                )
        for index, session in enumerate(sessions):
            session_location = f"mission_bundle.sessions[{index}]"
            generation = _session_contract_generation(session, session_location)
            owned = [
                item
                for item in attempt_references
                if item["session_id"] == session["session_id"]
            ]
            owned_ids = tuple(item["attempt_id"] for item in owned)
            references_match = (
                tuple(session["attempt_refs"]) == owned_ids
                if generation == "current"
                else set(session["attempt_refs"]) == set(owned_ids)
            )
            if not references_match:
                raise _error(
                    "mission_topology_invalid",
                    f"{session_location}.attempt_refs",
                    "must exactly enumerate same-generation Workstation Attempt references",
                )
            if generation == "current" and owned:
                first = owned[0]
                for attempt_index, reference in enumerate(owned, start=1):
                    expected_parent = (
                        None if attempt_index == 1 else owned[attempt_index - 2]["attempt_id"]
                    )
                    if (
                        reference["attempt_sequence"] != attempt_index
                        or reference["previous_attempt_id"] != expected_parent
                        or reference["attempt_chain_id"]
                        != first["attempt_chain_id"]
                        or reference["execution_intent_id"]
                        != first["execution_intent_id"]
                        or reference["intent_sha256"] != first["intent_sha256"]
                        or reference["allocation_id"] != first["allocation_id"]
                        or reference["allocation_sha256"]
                        != first["allocation_sha256"]
                        or reference["fence_id"] != first["fence_id"]
                        or reference["fence_sha256"] != first["fence_sha256"]
                        or reference["intent_binding_digest"]
                        != first["intent_binding_digest"]
                    ):
                        raise _error(
                            "mission_attempt_chain_invalid",
                            f"{session_location}.attempt_refs[{attempt_index - 1}]",
                            "does not continue the exact immutable PREPARED identity chain",
                        )

        reservation_by_id = {item["reservation_id"]: item for item in reservations}
        aggregate_reservations: dict[tuple[str, str], int | float] = {}
        for index, reservation in enumerate(reservations):
            if reservation["session_id"] not in session_by_id:
                raise _error("mission_accounting_invalid", f"mission_bundle.reservations[{index}].session_id", "is unresolved")
            if reservation["status"] not in {"reserved", "held", "settled", "released"}:
                raise _error("mission_accounting_invalid", f"mission_bundle.reservations[{index}].status", "unsupported status")
            if isinstance(reservation["amount"], bool) or not isinstance(reservation["amount"], (int, float)) or reservation["amount"] <= 0:
                raise _error("mission_accounting_invalid", f"mission_bundle.reservations[{index}].amount", "must be positive")
            if reservation["status"] in {"reserved", "held"} and reservation["attempt_id"] is not None:
                raise _error("mission_accounting_invalid", f"mission_bundle.reservations[{index}].attempt_id", "an open reservation cannot claim a settled Attempt")
            if reservation["status"] == "settled":
                _string(reservation["attempt_id"], f"mission_bundle.reservations[{index}].attempt_id")
            owning_session = session_by_id[reservation["session_id"]]
            current_reservation = _session_contract_generation(
                owning_session,
                f"mission_bundle.reservations[{index}].session",
            ) == "current"
            if current_reservation:
                amount = _nonnegative_int(
                    reservation["amount"],
                    f"mission_bundle.reservations[{index}].amount",
                )
                if amount < 1:
                    raise _error(
                        "mission_accounting_invalid",
                        f"mission_bundle.reservations[{index}].amount",
                        "must be a positive signed SQLite INTEGER",
                    )
                if reservation["status"] not in {"reserved", "held"}:
                    raise _error(
                        "mission_accounting_invalid",
                        f"mission_bundle.reservations[{index}].status",
                        "current final release requires the v7 accounting owner",
                    )
                if reservation["resource_kind"] not in CURRENT_ATTEMPT_RESOURCE_KINDS:
                    raise _error(
                        "mission_accounting_invalid",
                        f"mission_bundle.reservations[{index}].resource_kind",
                        "is outside the current nine-dimension resource vector",
                    )
            if reservation["status"] != "released" and not (
                current_reservation
                and owning_session["lifecycle"] == "closed"
            ):
                key = (
                    owning_session["authorization_id"],
                    reservation["resource_kind"],
                )
                prior = aggregate_reservations.get(key, 0)
                if current_reservation:
                    if isinstance(prior, bool) or not isinstance(prior, int):
                        raise _error(
                            "mission_accounting_invalid",
                            f"mission_bundle.reservations[{index}]",
                            "current integer reservation cannot share a fractional aggregate",
                        )
                    aggregate_reservations[key] = _nonnegative_int(
                        prior + reservation["amount"],
                        f"mission_bundle.reservations[{index}].aggregate",
                    )
                else:
                    aggregate_reservations[key] = prior + reservation["amount"]
        for index, session in enumerate(sessions):
            if _session_contract_generation(
                session, f"mission_bundle.sessions[{index}]"
            ) != "current":
                continue
            session_kinds = tuple(
                sorted(
                    item["resource_kind"]
                    for item in reservations
                    if item["session_id"] == session["session_id"]
                )
            )
            if session_kinds != CURRENT_ATTEMPT_RESOURCE_KINDS:
                raise _error(
                    "mission_accounting_invalid",
                    f"mission_bundle.sessions[{index}]",
                    "current Session must retain the exact nine-dimension resource vector",
                )
            _validate_current_whole_chain_reservation(
                session["attempt_policy"],
                {
                    item["resource_kind"]: item["amount"]
                    for item in reservations
                    if item["session_id"] == session["session_id"]
                },
                f"mission_bundle.sessions[{index}].reservations",
            )
        for (authorization_id, resource_kind), total in aggregate_reservations.items():
            ceiling = auth_by_id[authorization_id]["resource_ceilings"].get(resource_kind)
            if ceiling is not None and total > ceiling:
                raise _error("mission_accounting_invalid", "mission_bundle.reservations", f"aggregate {resource_kind} reservation {total} exceeds authorization {authorization_id!r}")
        for authorization_id, authorization in auth_by_id.items():
            session_ceiling = authorization["resource_ceilings"].get("session_count")
            active_session_count = sum(
                session["authorization_id"] == authorization_id
                and session["lifecycle"] != "closed"
                for session in sessions
            )
            if session_ceiling is not None and active_session_count > session_ceiling:
                raise _error("mission_accounting_invalid", "mission_bundle.sessions", f"active Session count exceeds authorization {authorization_id!r}")
        for index, hold in enumerate(holds):
            if hold["session_id"] not in session_by_id or hold["status"] not in {"active", "released"}:
                raise _error("mission_accounting_invalid", f"mission_bundle.holds[{index}]", "invalid hold")
            if hold["status"] == "active" and not any(
                reservation["session_id"] == hold["session_id"]
                and reservation["status"] == "held"
                for reservation in reservations
            ):
                raise _error("mission_accounting_invalid", f"mission_bundle.holds[{index}]", "active hold requires a held reservation")
        settled_reservations: set[str] = set()
        for index, settlement in enumerate(settlements):
            reservation_ids = _unique_strings(
                settlement["reservation_ids"],
                f"mission_bundle.settlements[{index}].reservation_ids",
            )
            if not reservation_ids:
                raise _error(
                    "mission_accounting_invalid",
                    f"mission_bundle.settlements[{index}].reservation_ids",
                    "must settle the complete nonempty Session reservation set",
                )
            settlement_reservations = [
                reservation_by_id.get(identity) for identity in reservation_ids
            ]
            if (
                any(item is None for item in settlement_reservations)
                or settlement["session_id"] not in session_by_id
            ):
                raise _error("mission_accounting_invalid", f"mission_bundle.settlements[{index}]", "contains unresolved accounting references")
            if any(identity in settled_reservations for identity in reservation_ids):
                raise _error("mission_settlement_conflict", f"mission_bundle.settlements[{index}].reservation_ids", "reservation settled more than once")
            settled_reservations.update(reservation_ids)
            typed_reservations = [item for item in settlement_reservations if item is not None]
            if any(
                reservation["session_id"] != settlement["session_id"]
                or reservation["status"] != "settled"
                or reservation["attempt_id"] != settlement["attempt_id"]
                for reservation in typed_reservations
            ):
                raise _error("mission_accounting_invalid", f"mission_bundle.settlements[{index}]", "does not match every settled reservation")
            session = session_by_id[settlement["session_id"]]
            if _session_contract_generation(
                session, f"mission_bundle.settlements[{index}].session"
            ) != "legacy":
                raise _error(
                    "mission_settlement_invalid",
                    f"mission_bundle.settlements[{index}]",
                    "legacy settlement rows cannot settle a current Session",
                )
            if settlement["attempt_id"] not in session["attempt_refs"]:
                raise _error("mission_settlement_stale", f"mission_bundle.settlements[{index}].attempt_id", "is not bound by the settled Session")
            reference = attempt_reference_by_id[settlement["attempt_id"]]
            expected_attempt_bindings = {
                "session_id": reference["session_id"],
                "execution_intent_id": reference["execution_intent_id"],
            }
            if _attempt_reference_generation(
                reference, f"mission_bundle.settlements[{index}].attempt_reference"
            ) == "legacy":
                expected_attempt_bindings.update(
                    {
                        "result_envelope_sha256": reference[
                            "result_envelope_sha256"
                        ],
                        "semantic_intent_sha256": reference[
                            "semantic_intent_sha256"
                        ],
                        "outcome": reference["observed_lifecycle"],
                    }
                )
            for key, expected in expected_attempt_bindings.items():
                if settlement[key] != expected:
                    raise _error(
                        "mission_settlement_stale",
                        f"mission_bundle.settlements[{index}].{key}",
                        "does not match the typed Attempt reference",
                    )
            expected_bindings = {
                "coordination_epoch": session["coordination_epoch"],
                "authorization_revision": session["authorization_revision"],
                "control_revision": session["control_revision"],
                "mission_revision": session["mission_revision"],
                "strategy_revision": session["strategy_revision"],
                "branch_revision": session["branch_revision"],
                "session_revision": session["revision"],
            }
            for key, expected in expected_bindings.items():
                if settlement[key] != expected:
                    raise _error("mission_settlement_stale", f"mission_bundle.settlements[{index}].{key}", "does not match the settled Session revision")
            _string(settlement["execution_intent_id"], f"mission_bundle.settlements[{index}].execution_intent_id")
            _sha(settlement["result_envelope_sha256"], f"mission_bundle.settlements[{index}].result_envelope_sha256")
            if settlement["outcome"] not in {"succeeded", "failed", "cancelled"}:
                raise _error("mission_accounting_invalid", f"mission_bundle.settlements[{index}].outcome", "is not a settlement-eligible terminal outcome")
            _sha(settlement["semantic_intent_sha256"], f"mission_bundle.settlements[{index}].semantic_intent_sha256")
            all_session_reservations = {
                item["reservation_id"]
                for item in reservations
                if item["session_id"] == settlement["session_id"]
                and item["status"] != "released"
            }
            if set(reservation_ids) != all_session_reservations:
                raise _error(
                    "mission_accounting_invalid",
                    f"mission_bundle.settlements[{index}].reservation_ids",
                    "must settle the complete Session resource reservation vector",
                )
        for index, reservation in enumerate(reservations):
            if reservation["status"] == "settled" and reservation["reservation_id"] not in settled_reservations:
                raise _error("mission_accounting_invalid", f"mission_bundle.reservations[{index}]", "settled reservation requires exactly one settlement record")

        for index, session in enumerate(sessions):
            binding = session["semantic_outcome_binding"]
            if binding is None:
                continue
            attempt = attempt_reference_by_id.get(binding["attempt_id"])
            if attempt is None:
                raise _error(
                    "mission_semantic_outcome_invalid",
                    f"mission_bundle.sessions[{index}].semantic_outcome_binding",
                    "does not reconstruct one exact Session Attempt",
                )
            attempt_generation = _attempt_reference_generation(
                attempt,
                f"mission_bundle.sessions[{index}].semantic_outcome_binding.attempt",
            )
            if attempt_generation == "legacy":
                matching_settlements = [
                    item
                    for item in settlements
                    if item["session_id"] == session["session_id"]
                    and item["attempt_id"] == binding["attempt_id"]
                ]
                if (
                    len(matching_settlements) != 1
                    or matching_settlements[0]["result_envelope_sha256"]
                    != binding["result_digest"]
                    or matching_settlements[0]["outcome"] != "succeeded"
                    or attempt["observed_lifecycle"] != "succeeded"
                    or attempt["result_envelope_sha256"]
                    != binding["result_digest"]
                ):
                    raise _error(
                        "mission_semantic_outcome_invalid",
                        f"mission_bundle.sessions[{index}].semantic_outcome_binding",
                        "does not reconstruct one successful historical Attempt",
                    )
            else:
                entries = [
                    item
                    for item in session["execution_chain"]
                    if item["attempt_id"] == binding["attempt_id"]
                ]
                if (
                    len(entries) != 1
                    or entries[0]["current_disposition"] is None
                    or entries[0]["current_disposition"]["action"]
                    != "semantic_pending"
                ):
                    raise _error(
                        "mission_semantic_outcome_invalid",
                        f"mission_bundle.sessions[{index}].semantic_outcome_binding",
                        "does not reconstruct one current semantic-pending Attempt; the Store owns result and accounting verification",
                    )

        digest = _sha256(canonical_json_bytes(root))
        value = MissionBundle(root, digest)
    except _MissionContractError as exc:
        return _failure(exc)
    return OperationResult(
        value=value,
        metrics={
            "mission_count": len(missions),
            "session_count": len(sessions),
            "effective_autonomous_missions": len(effective),
        },
    )


def _mission_validation_schema_digests() -> tuple[str, str]:
    """Read the exact schema bytes that participate in Mission validation."""

    # Candidate imports Mission semantic-output types, which in turn import this
    # module.  Keep the existing lazy boundary rather than creating a cycle.
    from .candidate_contract import candidate_schema_digest

    return context_manifest_schema_digest(), candidate_schema_digest()


def _mission_validation_cache_json_value(
    value: Any,
    *,
    ancestors: set[int] | None = None,
) -> Any:
    """Project only the validator's unambiguous JSON container language.

    ``canonical_json_bytes`` deliberately supports broader domain values (for
    example sets, dataclasses, enums, and non-string mapping keys).  Those
    normalizations are useful for derived digests but are not injective with
    respect to Mission validation: a set can normalize to the same bytes as an
    accepted array.  Cache eligibility therefore uses this narrower projection
    and falls back to the full validator for every unsupported value.
    """

    if value is None or type(value) in (str, bool, int):
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError("Mission cache values must be finite")
        return value

    active = ancestors if ancestors is not None else set()
    if type(value) is dict:
        identity = id(value)
        if identity in active:
            raise ValueError("Mission cache values must be acyclic")
        active.add(identity)
        try:
            projected: dict[str, Any] = {}
            for key, item in value.items():
                if type(key) is not str:
                    raise TypeError("Mission cache object keys must be strings")
                projected[key] = _mission_validation_cache_json_value(
                    item,
                    ancestors=active,
                )
            return projected
        finally:
            active.remove(identity)

    if type(value) in (list, tuple):
        identity = id(value)
        if identity in active:
            raise ValueError("Mission cache values must be acyclic")
        active.add(identity)
        try:
            return [
                _mission_validation_cache_json_value(item, ancestors=active)
                for item in value
            ]
        finally:
            active.remove(identity)

    raise TypeError("Mission cache value is outside the validated JSON language")


def _mission_validation_cache_key(
    document: Mapping[str, Any],
) -> tuple[int, str, str, bytes] | None:
    """Return the exact content/schema key, or disable reuse for this call."""

    try:
        cache_document = _mission_validation_cache_json_value(document)
        exact_bytes = json.dumps(
            cache_document,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        context_schema_sha256, candidate_schema_sha256 = (
            _mission_validation_schema_digests()
        )
    except (
        OSError,
        OverflowError,
        RecursionError,
        TypeError,
        UnicodeError,
        ValueError,
    ):
        # The ordinary validator remains the sole source of the resulting
        # failure.  Cache preparation never broadens or replaces its contract.
        return None
    return (
        MISSION_MODEL_SCHEMA_VERSION,
        context_schema_sha256,
        candidate_schema_sha256,
        exact_bytes,
    )


def _mission_validation_cache_hit(
    key: tuple[int, str, str, bytes],
    cached: tuple[str, Mapping[str, Any]],
) -> OperationResult[MissionBundle] | None:
    """Rebuild one fresh immutable value from success-proven exact bytes."""

    digest_sha256, metrics = cached
    try:
        if (
            key[0] != MISSION_MODEL_SCHEMA_VERSION
            or _mission_validation_schema_digests() != (key[1], key[2])
        ):
            return None
        document = loads_strict_json_object(key[3])
        value = MissionBundle(document, digest_sha256)
    except (OSError, TypeError, UnicodeError, ValueError):
        # A process-local optimization is never authority.  If its own retained
        # material cannot reconstruct, discard it and use the full validator.
        return None
    return OperationResult(value=value, metrics=deep_thaw(metrics))


def _clear_mission_validation_success_cache_for_tests() -> None:
    """Reset process-local validation reuse for isolated structural tests."""

    with _MISSION_VALIDATION_SUCCESS_CACHE_LOCK:
        _MISSION_VALIDATION_SUCCESS_CACHE.clear()


def validate_mission_bundle(
    document: Mapping[str, Any],
) -> OperationResult[MissionBundle]:
    """Validate Mission semantics with bounded success-only exact-byte reuse.

    Store rows, HMACs, CAS bindings, writer state, and canonical state remain
    outside this pure semantic reuse boundary and are checked by their owners on
    every read.  A cache hit is based on the complete canonical Mission bytes
    and both current subordinate schema-byte digests, never on a caller digest.
    """

    key = _mission_validation_cache_key(document)
    if key is not None:
        with _MISSION_VALIDATION_SUCCESS_CACHE_LOCK:
            cached = _MISSION_VALIDATION_SUCCESS_CACHE.get(key)
            if cached is not None:
                _MISSION_VALIDATION_SUCCESS_CACHE.move_to_end(key)
        if cached is not None:
            hit = _mission_validation_cache_hit(key, cached)
            if hit is not None:
                return hit
            with _MISSION_VALIDATION_SUCCESS_CACHE_LOCK:
                _MISSION_VALIDATION_SUCCESS_CACHE.pop(key, None)

    validated = _validate_mission_bundle_uncached(document)
    if key is None or not validated.ok or validated.value is None:
        return validated

    # Do not retain a success if schema bytes changed during the full traversal
    # or if the validated value differs from the exact bytes used as the key.
    try:
        stable_schema_digests = _mission_validation_schema_digests()
        exact_value_bytes = canonical_json_bytes(validated.value.document)
    except (OSError, OverflowError, TypeError, UnicodeError, ValueError):
        return validated
    if (
        stable_schema_digests != (key[1], key[2])
        or exact_value_bytes != key[3]
        or validated.value.digest_sha256
        != hashlib.sha256(key[3]).hexdigest()
    ):
        return validated

    cached_value = (
        validated.value.digest_sha256,
        deep_freeze(deep_thaw(validated.metrics)),
    )
    with _MISSION_VALIDATION_SUCCESS_CACHE_LOCK:
        _MISSION_VALIDATION_SUCCESS_CACHE[key] = cached_value
        _MISSION_VALIDATION_SUCCESS_CACHE.move_to_end(key)
        while (
            len(_MISSION_VALIDATION_SUCCESS_CACHE)
            > _MISSION_VALIDATION_SUCCESS_CACHE_MAX_ENTRIES
        ):
            _MISSION_VALIDATION_SUCCESS_CACHE.popitem(last=False)
    return validated


def activate_planned_session(
    bundle: MissionBundle,
    session_id: str,
    *,
    expected_session_revision: int,
) -> OperationResult[MissionBundle]:
    """Purely transition one exact planned Session to active.

    This creates no execution intent and performs no scheduling or provider
    action.  It exists so planned construction can never be mistaken for
    launch- or settlement-eligible state.
    """

    try:
        wanted = _string(session_id, "session_id")
        expected = _positive_int(expected_session_revision, "expected_session_revision")
        document = deep_thaw(bundle.document)
        matches = [item for item in document["sessions"] if item["session_id"] == wanted]
        if len(matches) != 1:
            raise _error("mission_topology_invalid", "session_id", "does not identify one Session")
        session = matches[0]
        if session["revision"] != expected:
            raise _error("mission_stale_control", "expected_session_revision", "does not match the frozen Session revision")
        if session["lifecycle"] != "planned" or session["attempt_refs"]:
            raise _error("mission_lifecycle_invalid", "session_id", "only an Attempt-free planned Session can activate")
        session["lifecycle"] = "active"
        validated = validate_mission_bundle(document)
        if not validated.ok:
            return validated
        return validated
    except _MissionContractError as exc:
        return _failure(exc)


def append_prepared_attempt_reference(
    bundle: MissionBundle,
    prepared: Any,
    receipt: object,
    intent: object,
    *,
    attempt_adapter: object,
) -> OperationResult[MissionBundle]:
    """Append one current immutable PREPARED identity and null disposition tail."""

    try:
        from .attempt_contract import (
            PreparedAttemptBinding,
            ResearchSessionExecutionIntent,
            validate_frozen_intent_binding,
            workstation_attempt_intent_binding,
        )
        from research_attempt_adapter import (
            PreparedAttemptReceipt,
            ResearchAttemptAdapter,
            ResearchAttemptAdapterError,
            canonical_json_bytes as workstation_canonical_json_bytes,
        )

        if (
            type(bundle) is not MissionBundle
            or type(prepared) is not PreparedAttemptBinding
            or type(receipt) is not PreparedAttemptReceipt
            or type(intent) is not ResearchSessionExecutionIntent
            or type(attempt_adapter) is not ResearchAttemptAdapter
        ):
            raise _error(
                "mission_attempt_reference_invalid",
                "attempt_reference",
                "requires exact Mission, prepared binding, issued intent, receipt, and Workstation verifier",
            )
        validated_source = validate_mission_bundle(deep_thaw(bundle.document))
        if (
            not validated_source.ok
            or validated_source.value is None
            or validated_source.value.digest_sha256 != bundle.digest_sha256
        ):
            return OperationResult(
                value=None,
                failure=validated_source.failure
                or OperationFailure(
                    "mission_attempt_reference_invalid",
                    "mission_bundle",
                    "input Mission bundle is not the exact semantically valid source",
                ),
            )
        prepared.__post_init__()
        try:
            intent.verify_issued()
        except (TypeError, ValueError) as exc:
            raise _error(
                "mission_attempt_reference_invalid",
                "attempt_reference.execution_intent",
                str(exc),
            ) from exc
        scoped = validate_frozen_intent_binding(intent, bundle)
        if not scoped.ok:
            return OperationResult(value=None, failure=scoped.failure)
        try:
            receipt.verify_issued()
            record = attempt_adapter.journal.get_attempt(receipt.attempt_id)
            fence, _active = attempt_adapter.journal.get_fence(receipt.fence_id)
        except ResearchAttemptAdapterError as exc:
            raise _error(
                "mission_attempt_reference_invalid",
                "attempt_reference.prepared_receipt",
                str(exc),
            ) from exc
        expected_workstation_intent = workstation_attempt_intent_binding(intent)
        if (
            record.intent != expected_workstation_intent
            or record.intent.binding_digest != receipt.intent_binding_digest
        ):
            raise _error(
                "mission_attempt_reference_invalid",
                "attempt_reference.execution_intent",
                "Workstation PREPARED identity differs from the exact issued MR intent",
            )
        receipt_bindings = {
            "attempt_id": prepared.attempt_id,
            "chain_id": prepared.attempt_chain_id,
            "attempt_sequence": prepared.attempt_sequence,
            "previous_attempt_id": prepared.previous_attempt_id,
            "fence_id": prepared.fence_id,
            "intent_id": prepared.intent_id,
            "intent_digest": prepared.intent_digest,
            "intent_binding_digest": prepared.intent_binding_digest,
            "journal_record_sha256": prepared.journal_record_sha256,
            "staged_inventory_sha256": prepared.staged_inventory_sha256,
            "journal_schema_version": prepared.journal_schema_version,
            "attempt_state": prepared.attempt_state,
        }
        receipt_document = receipt.as_dict()
        current_staged_inventory_sha256 = _sha256(
            workstation_canonical_json_bytes(
                {
                    "schema": "wc.research_attempt_staged_inventory.v1",
                    "input_staging_root": record.input_staging_root,
                    "staged_attachments": [
                        attachment.as_dict()
                        for attachment in record.staged_attachments
                    ],
                }
            )
        )
        current_journal_bindings = {
            "attempt_id": record.attempt_id,
            "chain_id": record.chain_id,
            "attempt_sequence": record.attempt_sequence,
            "previous_attempt_id": record.previous_attempt_id,
            "fence_id": record.fence_id,
            "intent_id": record.intent.intent_id,
            "intent_digest": record.intent.intent_digest,
            "intent_binding_digest": record.intent.binding_digest,
            "staged_inventory_sha256": current_staged_inventory_sha256,
        }
        if (
            any(
                receipt_document[key] != expected
                for key, expected in receipt_bindings.items()
            )
            or any(
                receipt_document[key] != current
                for key, current in current_journal_bindings.items()
            )
            or receipt.digest != prepared.prepared_receipt_sha256
        ):
            raise _error(
                "mission_attempt_reference_invalid",
                "attempt_reference.prepared_receipt",
                "does not bind every exact prepared identity and journal field",
            )
        if fence.binding_digest != prepared.fence_digest:
            raise _error(
                "mission_attempt_reference_invalid",
                "attempt_reference.fence_sha256",
                "does not bind the exact Workstation fence",
            )
        document = deep_thaw(bundle.document)
        sessions = [
            item
            for item in document["sessions"]
            if item["session_id"] == prepared.session_id
        ]
        if len(sessions) != 1:
            raise _error(
                "mission_topology_invalid",
                "attempt_reference.session_id",
                "does not resolve one exact Session",
            )
        session = sessions[0]
        if _session_contract_generation(session, "attempt_reference.session") != "current":
            raise _error(
                "mission_attempt_reference_invalid",
                "attempt_reference.session_id",
                "current PREPARED identity cannot be appended to a legacy Session",
            )
        if session["lifecycle"] != "active":
            raise _error(
                "mission_lifecycle_invalid",
                "attempt_reference.session_id",
                "only the exact active current Session may bind a PREPARED Attempt",
            )
        if (
            prepared.project_id != session["project_id"]
            or prepared.mission_id != session["mission_id"]
            or prepared.session_revision != session["revision"]
            or prepared.intent_id != intent.document["intent_id"]
            or prepared.intent_digest != intent.digest_sha256
            or prepared.session_id != intent.document["session_id"]
            or prepared.project_id != intent.document["project_id"]
            or prepared.mission_id != intent.document["mission_id"]
            or prepared.session_revision != intent.document["session_revision"]
            or prepared.coordination_id != intent.document["coordination_id"]
            or prepared.coordination_digest
            != intent.document["coordination_digest"]
            or prepared.authorization_id != intent.document["authorization_id"]
            or prepared.authorization_digest
            != intent.document["authorization_digest"]
        ):
            raise _error(
                "mission_attempt_reference_invalid",
                "attempt_reference",
                "crosses the exact Session project, Mission, or revision",
            )
        reference = {
            "contract_version": prepared.contract_version,
            "attempt_id": prepared.attempt_id,
            "session_id": prepared.session_id,
            "session_revision": prepared.session_revision,
            "execution_intent_id": prepared.intent_id,
            "intent_sha256": prepared.intent_digest,
            "allocation_id": prepared.allocation_id,
            "allocation_sha256": prepared.allocation_sha256,
            "attempt_chain_id": prepared.attempt_chain_id,
            "attempt_sequence": prepared.attempt_sequence,
            "previous_attempt_id": prepared.previous_attempt_id,
            "fence_id": prepared.fence_id,
            "fence_sha256": prepared.fence_digest,
            "intent_binding_digest": prepared.intent_binding_digest,
            "journal_record_sha256": prepared.journal_record_sha256,
            "staged_inventory_sha256": prepared.staged_inventory_sha256,
            "prepared_receipt_sha256": prepared.prepared_receipt_sha256,
            "journal_schema_version": prepared.journal_schema_version,
            "attempt_owner": "workstation_control",
        }
        existing = [
            item
            for item in document["attempt_references"]
            if item["attempt_id"] == prepared.attempt_id
        ]
        if existing:
            session_attempt_ids = tuple(session["attempt_refs"])
            matching_positions = tuple(
                index
                for index, attempt_id in enumerate(session_attempt_ids)
                if attempt_id == prepared.attempt_id
            )
            exact_chain_binding = (
                len(matching_positions) == 1
                and len(session["execution_chain"]) == len(session_attempt_ids)
                and matching_positions[0] < len(session["execution_chain"])
                and session["execution_chain"][matching_positions[0]]["attempt_id"]
                == prepared.attempt_id
            )
            if (
                len(existing) == 1
                and canonical_json_bytes(existing[0]) == canonical_json_bytes(reference)
                and exact_chain_binding
            ):
                return OperationResult(
                    value=bundle, metrics={"attempt_reference_replayed": True}
                )
            raise _error(
                "mission_attempt_reference_conflict",
                "attempt_reference.attempt_id",
                "already names different PREPARED identity material",
            )
        try:
            verified_receipt = attempt_adapter.verify_issued_prepared_attempt_receipt(
                receipt
            )
            live_fence, active = attempt_adapter.journal.get_fence(receipt.fence_id)
        except ResearchAttemptAdapterError as exc:
            raise _error(
                "mission_attempt_reference_invalid",
                "attempt_reference.prepared_receipt",
                str(exc),
            ) from exc
        if verified_receipt is not receipt:
            raise _error(
                "mission_attempt_reference_invalid",
                "attempt_reference.prepared_receipt",
                "Workstation did not return the exact verified receipt object",
            )
        if not active or live_fence.binding_digest != prepared.fence_digest:
            raise _error(
                "mission_attempt_reference_invalid",
                "attempt_reference.fence_sha256",
                "does not bind the exact active Workstation fence",
            )
        policy = _validate_attempt_policy(
            session["attempt_policy"], "attempt_reference.session.attempt_policy"
        )
        if len(session["attempt_refs"]) >= int(policy["max_attempts"]):
            raise _error(
                "mission_attempt_policy_invalid",
                "attempt_reference.attempt_sequence",
                "exceeds the frozen maximum Attempt count",
            )
        session["attempt_refs"].append(prepared.attempt_id)
        session["execution_chain"].append(
            {"attempt_id": prepared.attempt_id, "current_disposition": None}
        )
        session["execution_chain_sha256"] = session_execution_chain_digest(
            session["execution_chain"]
        )
        document["attempt_references"].append(reference)
        validated = validate_mission_bundle(document)
        if not validated.ok:
            return validated
        return OperationResult(
            value=validated.value, metrics={"attempt_reference_replayed": False}
        )
    except (TypeError, ValueError, _MissionContractError) as exc:
        if isinstance(exc, _MissionContractError):
            return _failure(exc)
        return OperationResult(
            value=None,
            failure=OperationFailure(
                "mission_attempt_reference_invalid",
                "attempt_reference",
                str(exc),
            ),
        )


def apply_current_attempt_disposition(
    bundle: MissionBundle,
    *,
    session_id: str,
    attempt_id: str,
    disposition: Mapping[str, Any],
) -> OperationResult[MissionBundle]:
    """Project one already-derived current disposition onto the exact chain tail.

    This transition records operational disposition only.  It does not close a
    Session, convert its Mission reservation records, or claim semantic effect.
    """

    try:
        if type(bundle) is not MissionBundle:
            raise _error(
                "mission_attempt_disposition_invalid",
                "attempt_disposition.mission",
                "requires an exact MissionBundle",
            )
        wanted_session = _string(session_id, "attempt_disposition.session_id")
        wanted_attempt = _string(attempt_id, "attempt_disposition.attempt_id")
        exact_disposition = _mapping(
            disposition, "attempt_disposition.current_disposition"
        )
        _exact(
            exact_disposition,
            _CURRENT_DISPOSITION_KEYS,
            "attempt_disposition.current_disposition",
        )
        _string(
            exact_disposition["disposition_id"],
            "attempt_disposition.current_disposition.disposition_id",
        )
        _sha(
            exact_disposition["disposition_sha256"],
            "attempt_disposition.current_disposition.disposition_sha256",
        )
        action = _string(
            exact_disposition["action"],
            "attempt_disposition.current_disposition.action",
        )
        if action not in CURRENT_ATTEMPT_DISPOSITION_ACTIONS:
            raise _error(
                "mission_attempt_disposition_invalid",
                "attempt_disposition.current_disposition.action",
                "is not a closed current disposition action",
            )
        _sha(
            exact_disposition["termination_observation_sha256"],
            "attempt_disposition.current_disposition.termination_observation_sha256",
        )
        document = deep_thaw(bundle.document)
        sessions = [
            item for item in document["sessions"]
            if item["session_id"] == wanted_session
        ]
        if len(sessions) != 1:
            raise _error(
                "mission_topology_invalid",
                "attempt_disposition.session_id",
                "does not resolve one exact Session",
            )
        session = sessions[0]
        if _session_contract_generation(session, "attempt_disposition.session") != "current":
            raise _error(
                "mission_attempt_disposition_invalid",
                "attempt_disposition.session_id",
                "current disposition cannot project onto a legacy Session",
            )
        if session["lifecycle"] != "active" or not session["execution_chain"]:
            raise _error(
                "mission_lifecycle_invalid",
                "attempt_disposition.session_id",
                "only an active current Session with a prepared chain may be dispositioned",
            )
        tail = session["execution_chain"][-1]
        if tail["attempt_id"] != wanted_attempt:
            raise _error(
                "mission_attempt_chain_invalid",
                "attempt_disposition.attempt_id",
                "does not identify the exact current execution-chain tail",
            )
        existing = tail["current_disposition"]
        if existing is not None:
            if canonical_json_bytes(existing) == canonical_json_bytes(exact_disposition):
                return OperationResult(
                    value=bundle,
                    metrics={"attempt_disposition_replayed": True},
                )
            raise _error(
                "mission_attempt_disposition_conflict",
                "attempt_disposition.current_disposition",
                "the current chain tail already has another disposition",
            )
        tail["current_disposition"] = deep_thaw(exact_disposition)
        session["execution_chain_sha256"] = session_execution_chain_digest(
            session["execution_chain"]
        )
        validated = validate_mission_bundle(document)
        if not validated.ok:
            return validated
        return OperationResult(
            value=validated.value,
            metrics={"attempt_disposition_replayed": False},
        )
    except _MissionContractError as exc:
        return _failure(exc)


def append_workstation_attempt_reference(
    bundle: MissionBundle,
    intent: Any,
    result_envelope: Any,
) -> OperationResult[MissionBundle]:
    """Append one digest-bound Workstation Attempt reference without owning it."""

    try:
        from .attempt_contract import (
            ResearchAttemptResultEnvelope,
            ResearchSessionExecutionIntent,
            validate_attempt_timing_against_mission,
            validate_frozen_intent_binding,
        )

        if not isinstance(intent, ResearchSessionExecutionIntent) or not isinstance(
            result_envelope, ResearchAttemptResultEnvelope
        ):
            raise _error(
                "mission_attempt_reference_invalid",
                "attempt_reference",
                "requires validated intent and Workstation result value objects",
            )
        scoped = validate_frozen_intent_binding(intent, bundle)
        if not scoped.ok:
            return OperationResult(value=None, failure=scoped.failure)
        timed = validate_attempt_timing_against_mission(intent, result_envelope, bundle)
        if not timed.ok:
            return OperationResult(value=None, failure=timed.failure)
        intent_document = intent.document
        result_document = result_envelope.document
        if (
            result_document.get("kind") != "research_attempt_result_envelope"
            or result_document.get("attempt_owner") != "workstation_control"
            or result_document.get("mathematical_effect") != "none"
            or result_document.get("strategy_effect") != "none"
        ):
            raise _error(
                "mission_attempt_reference_invalid",
                "attempt_reference.attempt_owner",
                "must be a proof-neutral Workstation-owned result envelope",
            )
        exact_bindings = {
            "execution_intent_id": intent_document["intent_id"],
            "session_id": intent_document["session_id"],
            "semantic_intent_sha256": intent_document["semantic_intent_sha256"],
            "input_artifact_sha256": intent_document["source_tree_sha256"],
        }
        for key, expected in exact_bindings.items():
            if result_document[key] != expected:
                raise _error(
                    "mission_attempt_reference_invalid",
                    f"attempt_reference.{key}",
                    "does not match the exact Session intent",
                )
        reference = {
            "attempt_id": result_document["attempt_id"],
            "session_id": intent_document["session_id"],
            "session_revision": intent_document["session_revision"],
            "execution_intent_id": intent_document["intent_id"],
            "intent_sha256": intent.digest_sha256,
            "result_envelope_sha256": result_envelope.digest_sha256,
            "semantic_intent_sha256": intent_document["semantic_intent_sha256"],
            "input_artifact_sha256": intent_document["source_tree_sha256"],
            "attempt_owner": "workstation_control",
            "observed_lifecycle": result_document["lifecycle"],
        }
        document = deep_thaw(bundle.document)
        matches = [
            item
            for item in document["attempt_references"]
            if item["attempt_id"] == reference["attempt_id"]
        ]
        if matches:
            if len(matches) == 1 and canonical_json_bytes(matches[0]) == canonical_json_bytes(reference):
                return OperationResult(value=bundle, metrics={"attempt_reference_replayed": True})
            raise _error(
                "mission_attempt_reference_conflict",
                "attempt_reference.attempt_id",
                "already names different Workstation result evidence",
            )
        sessions = [
            item
            for item in document["sessions"]
            if item["session_id"] == intent_document["session_id"]
        ]
        if len(sessions) != 1 or sessions[0]["lifecycle"] not in {"active", "held"}:
            raise _error(
                "mission_lifecycle_invalid",
                "attempt_reference.session_id",
                "only the exact active or terminal-held Session can record an Attempt reference",
            )
        if _session_contract_generation(
            sessions[0], "attempt_reference.session"
        ) != "legacy":
            raise _error(
                "mission_attempt_reference_invalid",
                "attempt_reference.session_id",
                "result-projection Attempt references are historical-only",
            )
        sessions[0]["attempt_refs"].append(reference["attempt_id"])
        document["attempt_references"].append(reference)
        validated = validate_mission_bundle(document)
        if not validated.ok:
            return validated
        return OperationResult(value=validated.value, metrics={"attempt_reference_replayed": False})
    except _MissionContractError as exc:
        return _failure(exc)


def settle_session_once(
    bundle: MissionBundle,
    intent: Any,
    result_envelope: Any,
    *,
    settlement_id: str,
    reservation_ids: Sequence[str],
) -> OperationResult[MissionBundle]:
    """Consume one eligible result and settle the complete reservation vector."""

    try:
        from .attempt_contract import validate_settlement_eligibility

        wanted_settlement = _string(settlement_id, "settlement_id")
        wanted_reservations = _unique_strings(reservation_ids, "reservation_ids")
        if not wanted_reservations:
            raise _error(
                "mission_accounting_invalid",
                "reservation_ids",
                "must enumerate the complete Session reservation vector",
            )
        document = deep_thaw(bundle.document)
        if any(item["settlement_id"] == wanted_settlement for item in document["settlements"]):
            raise _error("mission_settlement_conflict", "settlement.settlement_id", "already exists")
        previously_settled = {
            identity
            for item in document["settlements"]
            for identity in item["reservation_ids"]
        }
        if any(identity in previously_settled for identity in wanted_reservations):
            raise _error("mission_settlement_conflict", "settlement.reservation_ids", "a reservation is already settled")
        eligible = validate_settlement_eligibility(intent, result_envelope, bundle)
        if not eligible.ok:
            return OperationResult(value=None, failure=eligible.failure)
        intent_document = intent.document
        result_document = result_envelope.document
        sessions = [
            item
            for item in document["sessions"]
            if item["session_id"] == intent_document["session_id"]
        ]
        if (
            len(sessions) != 1
            or _session_contract_generation(
                sessions[0], "settlement.session"
            ) != "legacy"
        ):
            raise _error(
                "mission_settlement_invalid",
                "settlement.session_id",
                "legacy settlement transition cannot consume a current Session",
            )
        session_reservations = [
            item
            for item in document["reservations"]
            if item["session_id"] == intent_document["session_id"]
            and item["status"] != "released"
        ]
        if set(wanted_reservations) != {
            item["reservation_id"] for item in session_reservations
        }:
            raise _error(
                "mission_accounting_invalid",
                "settlement.reservation_ids",
                "must exactly enumerate every nonreleased Session reservation",
            )
        if any(item["status"] not in {"reserved", "held"} for item in session_reservations):
            raise _error(
                "mission_accounting_invalid",
                "settlement.reservation_ids",
                "contains a reservation that is not open",
            )
        record = {
            "settlement_id": wanted_settlement,
            "session_id": intent_document["session_id"],
            "reservation_ids": list(wanted_reservations),
            "attempt_id": result_document["attempt_id"],
            "execution_intent_id": intent_document["intent_id"],
            "coordination_epoch": (
                intent_document["coordination_id"]
                if intent_document.get("schema_version") in {3, 4}
                else intent_document["coordination_epoch"]
            ),
            "authorization_revision": intent_document["authorization_revision"],
            "control_revision": intent_document["control_revision"],
            "mission_revision": intent_document["mission_revision"],
            "strategy_revision": intent_document["strategy_revision"],
            "branch_revision": intent_document["branch_revision"],
            "session_revision": intent_document["session_revision"],
            "result_envelope_sha256": result_envelope.digest_sha256,
            "outcome": result_document["lifecycle"],
            "semantic_intent_sha256": intent_document["semantic_intent_sha256"],
        }
        for reservation in session_reservations:
            reservation["status"] = "settled"
            reservation["attempt_id"] = result_document["attempt_id"]
        for hold in document["holds"]:
            if (
                hold["session_id"] == intent_document["session_id"]
                and hold["status"] == "active"
            ):
                hold["status"] = "released"
        document["settlements"].append(deep_thaw(record))
        missions = [
            item
            for item in document["missions"]
            if item["mission_id"] == intent_document["mission_id"]
        ]
        if len(missions) != 1:
            raise _error(
                "mission_topology_invalid",
                "settlement.mission_id",
                "does not identify one Mission control head",
            )
        before_control = missions[0]["control_revision"]
        missions[0]["control_revision"] = before_control + 1
        result = validate_mission_bundle(document)
        if not result.ok:
            return result
        return OperationResult(
            value=result.value,
            metrics={
                "mission_control_revision_before": before_control,
                "mission_control_revision_after": before_control + 1,
                "settlement_recorded": True,
            },
        )
    except _MissionContractError as exc:
        return _failure(exc)


def _verified_semantic_output_binding(
    verified_output: object,
    *,
    outcome_class: str,
) -> Mapping[str, Any]:
    from .mission_semantic_output import (
        ResearchAdmissionCaseOutcome,
        ResearchAdmissionDecisionOutcome,
        ResearchAdmissionReviewOutcome,
        ResearchStrategyDecision,
        ResearchSynthesisOutcome,
        VerifiedSessionSemanticOutput,
    )

    if type(verified_output) is not VerifiedSessionSemanticOutput:
        raise _error(
            "mission_semantic_outcome_invalid",
            "verified_semantic_output",
            "requires an exact issuer-owned VerifiedSessionSemanticOutput",
        )
    try:
        verified_output.verify_issued()
    except (TypeError, ValueError) as exc:
        raise _error(
            "mission_semantic_outcome_invalid",
            "verified_semantic_output",
            str(exc),
        ) from exc
    value = verified_output.value
    if type(value) is ResearchSynthesisOutcome:
        output_id = value.document["output_id"]
        output_kind = "research_synthesis_outcome"
        if outcome_class not in {"candidate", "noncandidate"}:
            raise _error(
                "mission_semantic_outcome_invalid",
                "verified_semantic_output.value",
                "synthesis must be recorded as candidate or noncandidate",
            )
    elif type(value) is ResearchStrategyDecision:
        output_id = value.document["decision_id"]
        output_kind = "research_strategy_decision"
        if outcome_class != "strategy_proposal":
            raise _error(
                "mission_semantic_outcome_invalid",
                "verified_semantic_output.value",
                "worker Strategy output must use the proposal-only class",
            )
    elif type(value) is ResearchAdmissionCaseOutcome:
        output_id = value.document["case_id"]
        output_kind = "research_admission_case_outcome"
        if outcome_class != "admission_case":
            raise _error(
                "mission_semantic_outcome_invalid",
                "verified_semantic_output.value",
                "Admission Case output must use the admission-case class",
            )
    elif type(value) is ResearchAdmissionReviewOutcome:
        output_id = value.document["output_id"]
        output_kind = "research_admission_review_outcome"
        if outcome_class != "admission_review":
            raise _error(
                "mission_semantic_outcome_invalid",
                "verified_semantic_output.value",
                "Admission Review output must use the admission-review class",
            )
    elif type(value) is ResearchAdmissionDecisionOutcome:
        output_id = value.document["decision_id"]
        output_kind = "research_admission_decision_outcome"
        if outcome_class != "admission_decision":
            raise _error(
                "mission_semantic_outcome_invalid",
                "verified_semantic_output.value",
                "Admission Decision output must use the admission-decision class",
            )
    else:
        raise _error(
            "mission_semantic_outcome_invalid",
            "verified_semantic_output.value",
            "is not a supported Session semantic output",
        )
    return {
        "kind": "session_semantic_outcome_binding",
        "outcome_class": outcome_class,
        "semantic_output_kind": output_kind,
        "semantic_output_id": output_id,
        "semantic_output_digest": value.digest_sha256,
        "source_mission_bundle_digest": verified_output.mission_bundle_digest,
        "session_id": verified_output.session_id,
        "session_plan_digest": verified_output.session_plan_digest,
        "context_id": verified_output.context_id,
        "context_digest": verified_output.context_digest,
        "context_manifest_sha256": verified_output.context_manifest_sha256,
        "attempt_id": verified_output.attempt_id,
        "result_digest": verified_output.result_digest,
        "finished_at": verified_output.finished_at,
        "evidence_id": verified_output.evidence_id,
        "evidence_revision": verified_output.evidence_revision,
        "evidence_payload_digest": verified_output.evidence_payload_digest,
        "closure_id": verified_output.closure_id,
        "closure_digest": verified_output.closure_digest,
        "blob_sha256": verified_output.blob_sha256,
        "blob_byte_length": verified_output.blob_byte_length,
        "evidence_read_authorization_sha256": (
            verified_output.evidence_read_authorization_sha256
        ),
        "observed_project_commit": verified_output.observed_project_commit,
        "observed_root_digest": verified_output.observed_root_digest,
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }


def _semantic_source_session(
    bundle: MissionBundle,
    verified_output: object,
) -> Mapping[str, Any]:
    if type(bundle) is not MissionBundle:
        raise _error(
            "mission_semantic_outcome_invalid",
            "mission_bundle",
            "requires an exact MissionBundle",
        )
    source_digest = getattr(verified_output, "mission_bundle_digest", None)
    session_id = getattr(verified_output, "session_id", None)
    if source_digest != bundle.digest_sha256:
        raise _error(
            "mission_semantic_outcome_stale",
            "verified_semantic_output.mission_bundle_digest",
            "does not bind the exact pre-transition Mission bundle",
        )
    matches = [
        item for item in bundle.document["sessions"]
        if item["session_id"] == session_id
    ]
    if len(matches) != 1:
        raise _error(
            "mission_semantic_outcome_invalid",
            "verified_semantic_output.session_id",
            "does not identify one Mission Session",
        )
    session = matches[0]
    generation = _session_contract_generation(
        session, "verified_semantic_output.session"
    )
    if (
        session["lifecycle"] != "active"
        or session["semantic_outcome_binding"] is not None
        or session["planned_session_digest"]
        != getattr(verified_output, "session_plan_digest", None)
        or getattr(verified_output, "attempt_id", None)
        not in session["attempt_refs"]
    ):
        raise _error(
            "mission_semantic_outcome_stale",
            "verified_semantic_output",
            "Session is not the exact open settled semantic source",
        )
    if generation == "current":
        entries = [
            (index, item)
            for index, item in enumerate(session["execution_chain"])
            if item["attempt_id"] == getattr(verified_output, "attempt_id", None)
        ]
        if len(entries) != 1:
            raise _error(
                "mission_semantic_outcome_invalid",
                "verified_semantic_output.attempt_id",
                "does not identify one current Session-chain entry",
            )
        chain_index, entry = entries[0]
        disposition = entry["current_disposition"]
        expected_disposition = (
            None
            if disposition is None
            else {
                "schema_version": 1,
                "kind": "session_attempt_disposition",
                "disposition_id": disposition["disposition_id"],
                "attempt_id": entry["attempt_id"],
                "transition_sequence": chain_index + 1,
                "action": "semantic_pending",
                "normalized_reason": "provider_succeeded",
                "termination_observation_sha256": disposition[
                    "termination_observation_sha256"
                ],
            }
        )
        if (
            disposition is None
            or disposition["action"] != "semantic_pending"
            or disposition["disposition_sha256"]
            != _sha256(canonical_json_bytes(expected_disposition))
        ):
            raise _error(
                "mission_semantic_outcome_invalid",
                "verified_semantic_output.result_digest",
                "does not bind the exact current provider-succeeded semantic-pending disposition",
            )
    else:
        settlements = [
            item for item in bundle.document["settlements"]
            if item["session_id"] == session["session_id"]
            and item["attempt_id"] == getattr(verified_output, "attempt_id", None)
            and item["result_envelope_sha256"]
            == getattr(verified_output, "result_digest", None)
            and item["outcome"] == "succeeded"
        ]
        if len(settlements) != 1:
            raise _error(
                "mission_semantic_outcome_invalid",
                "verified_semantic_output.result_digest",
                "does not bind one successful Session settlement",
            )
    return session


def record_verified_session_semantic_outcome(
    bundle: MissionBundle,
    verified_output: object,
) -> OperationResult[MissionBundle]:
    """Record one proof-neutral worker outcome and close its Session once.

    A Strategy-shaped worker result is proposal Evidence.  It never revises
    Strategy or Branch state; only an ExecutiveStrategyDecision can do that.
    """

    try:
        from .mission_semantic_output import (
            ResearchAdmissionCaseOutcome,
            ResearchAdmissionDecisionOutcome,
            ResearchAdmissionReviewOutcome,
            ResearchStrategyDecision,
            ResearchSynthesisOutcome,
        )

        session = _semantic_source_session(bundle, verified_output)
        value = getattr(verified_output, "value", None)
        admission_outcomes = {
            ResearchAdmissionCaseOutcome: (
                SessionFunction.ADMISSION_CASE.value,
                "admission_case",
            ),
            ResearchAdmissionReviewOutcome: (
                SessionFunction.ADMISSION_REVIEW.value,
                "admission_review",
            ),
            ResearchAdmissionDecisionOutcome: (
                SessionFunction.ADMISSION_DECISION.value,
                "admission_decision",
            ),
        }
        if type(value) is ResearchStrategyDecision:
            if (
                session["topology"] != SessionTopology.MISSION_SUPPORT.value
                or session["session_function"]
                != SessionFunction.STRATEGY_WORK.value
            ):
                raise _error(
                    "mission_topology_invalid",
                    "verified_semantic_output.session_id",
                    "Strategy proposals require mission_support/strategy_work",
                )
            outcome_class = "strategy_proposal"
        elif type(value) is ResearchSynthesisOutcome:
            if SessionFunction(session["session_function"]) in (
                CONTROLLER_ONLY_SESSION_FUNCTIONS
            ):
                raise _error(
                    "mission_semantic_outcome_invalid",
                    "verified_semantic_output.value",
                    "synthesis output is incompatible with the Session function",
                )
            candidate = value.document["candidate"]
            outcome_class = (
                "candidate"
                if value.document["disposition"] == "candidate_update"
                and isinstance(candidate, Mapping)
                else "noncandidate"
            )
            if (outcome_class == "candidate") != isinstance(candidate, Mapping):
                raise _error(
                    "mission_semantic_outcome_invalid",
                    "verified_semantic_output.value.disposition",
                    "candidate classification does not match the synthesis payload",
                )
            if outcome_class == "candidate" and _session_contract_generation(
                session, "verified_semantic_output.session"
            ) == "current":
                registered = [
                    item
                    for item in bundle.document["candidates"]
                    if item["candidate_id"] == candidate["candidate_id"]
                    and item["revision"] == candidate["revision"]
                    and item["producing_session_id"] == session["session_id"]
                    and item["producing_attempt_id"]
                    == getattr(verified_output, "attempt_id", None)
                    and item["author"]["result_digest"]
                    == getattr(verified_output, "result_digest", None)
                ]
                if len(registered) != 1:
                    raise _error(
                        "mission_semantic_outcome_invalid",
                        "verified_semantic_output.value.candidate",
                        "current Candidate close requires its exact registered issuer-owned Candidate binding",
                    )
        elif type(value) in admission_outcomes:
            expected_function, outcome_class = admission_outcomes[type(value)]
            if session["session_function"] != expected_function:
                raise _error(
                    "mission_semantic_outcome_invalid",
                    "verified_semantic_output.value",
                    "Admission output is incompatible with the Session function",
                )
        else:
            raise _error(
                "mission_semantic_outcome_invalid",
                "verified_semantic_output.value",
                "Session closure requires a synthesis or exact Admission outcome",
            )
        binding = _verified_semantic_output_binding(
            verified_output,
            outcome_class=outcome_class,
        )
        document = deep_thaw(bundle.document)
        target = next(
            item for item in document["sessions"]
            if item["session_id"] == session["session_id"]
        )
        target["lifecycle"] = "closed"
        target["semantic_outcome_binding"] = deep_thaw(binding)
        validated = validate_mission_bundle(document)
        if not validated.ok:
            return validated
        return OperationResult(
            value=validated.value,
            metrics={
                "session_closed": True,
                "semantic_outcome_class": outcome_class,
            },
        )
    except _MissionContractError as exc:
        return _failure(exc)


def register_candidate_revision(
    bundle: MissionBundle,
    candidate_revision: object,
) -> OperationResult[MissionBundle]:
    """Register one exact issuer-owned Candidate revision in Mission state.

    The transition owns Candidate identity and lineage only.  WorkspaceStore
    independently reconstructs the producing Attempt, ordinary Evidence,
    physical closure, and any required A1 hold before these bytes become
    durable.
    """

    try:
        from .candidate_contract import (
            CandidateRevision,
            validate_candidate_revision,
        )

        if bundle.document["schema_version"] != MISSION_MODEL_SCHEMA_VERSION:
            raise _error(
                "mission_contract_invalid",
                "candidate_revision",
                "Candidate registration requires the current Mission schema",
            )
        if type(candidate_revision) is not CandidateRevision:
            raise _error(
                "candidate_revision_invalid",
                "candidate_revision",
                "requires an exact issuer-owned CandidateRevision",
            )
        if not candidate_revision.verify_issued():
            raise _error(
                "candidate_revision_invalid",
                "candidate_revision",
                "Candidate revision issuer binding is invalid",
            )
        candidate_validation = validate_candidate_revision(
            deep_thaw(candidate_revision.document)
        )
        if not candidate_validation.ok or candidate_validation.value is None:
            assert candidate_validation.failure is not None
            raise _error(
                candidate_validation.failure.code,
                candidate_validation.failure.location,
                candidate_validation.failure.message,
            )
        candidate = deep_thaw(candidate_validation.value)
        if _sha256(canonical_json_bytes(candidate)) != candidate_revision.digest_sha256:
            raise _error(
                "candidate_revision_invalid",
                "candidate_revision.digest_sha256",
                "does not bind the exact Candidate document",
            )
        author = candidate["author"]
        document = deep_thaw(bundle.document)
        branches = {
            item["branch_id"]: item for item in document["branches"]
        }
        if candidate["branch_id"] not in branches:
            raise _error(
                "candidate_cross_branch",
                "candidate_revision.branch_id",
                "does not identify a Mission Branch",
            )
        sessions = [
            item
            for item in document["sessions"]
            if item["session_id"] == candidate["producing_session_id"]
        ]
        if len(sessions) != 1:
            raise _error(
                "candidate_producer_invalid",
                "candidate_revision.producing_session_id",
                "does not identify one persisted Session",
            )
        session = sessions[0]
        if (
            session["lifecycle"] not in {"active", "held", "closed"}
            or session["branch_id"] != candidate["branch_id"]
            or session["mission_id"] != author["mission_id"]
            or session_plan_digest(session) != author["session_plan_digest"]
            or session["context_manifest_sha256"]
            != author["context_manifest_sha256"]
        ):
            raise _error(
                "candidate_producer_invalid",
                "candidate_revision.producing_session_id",
                "does not bind the exact settled-capable Session, Branch, and Context",
            )
        attempts = [
            item
            for item in document["attempt_references"]
            if item["attempt_id"] == candidate["producing_attempt_id"]
        ]
        if len(attempts) != 1:
            raise _error(
                "candidate_producer_invalid",
                "candidate_revision.producing_attempt_id",
                "does not identify one settled Attempt",
            )
        attempt = attempts[0]
        attempt_generation = _attempt_reference_generation(
            attempt,
            "candidate_revision.producing_attempt_id",
        )
        if (
            attempt["session_id"] != session["session_id"]
            or attempt["attempt_id"] not in session["attempt_refs"]
        ):
            raise _error(
                "candidate_producer_invalid",
                "candidate_revision.producing_attempt_id",
                "does not bind the exact Session Attempt",
            )
        if attempt_generation == "current":
            chain_entries = [
                (index, item)
                for index, item in enumerate(session["execution_chain"])
                if item["attempt_id"] == attempt["attempt_id"]
            ]
            if len(chain_entries) != 1:
                raise _error(
                    "candidate_producer_invalid",
                    "candidate_revision.producing_attempt_id",
                    "does not identify one exact current Session-chain entry",
                )
            chain_index, chain_entry = chain_entries[0]
            disposition = chain_entry["current_disposition"]
            expected_disposition = (
                None
                if disposition is None
                else {
                    "schema_version": 1,
                    "kind": "session_attempt_disposition",
                    "disposition_id": disposition["disposition_id"],
                    "attempt_id": attempt["attempt_id"],
                    "transition_sequence": chain_index + 1,
                    "action": "semantic_pending",
                    "normalized_reason": "provider_succeeded",
                    "termination_observation_sha256": disposition[
                        "termination_observation_sha256"
                    ],
                }
            )
            if (
                author["mission_bundle_digest"] != bundle.digest_sha256
                or disposition is None
                or disposition["action"] != "semantic_pending"
                or disposition["disposition_sha256"]
                != _sha256(canonical_json_bytes(expected_disposition))
            ):
                raise _error(
                    "candidate_producer_invalid",
                    "candidate_revision.producing_attempt_id",
                    "does not bind the exact current provider-succeeded semantic-pending disposition",
                )
        else:
            if (
                attempt["observed_lifecycle"] != "succeeded"
                or attempt["result_envelope_sha256"] != author["result_digest"]
            ):
                raise _error(
                    "candidate_producer_invalid",
                    "candidate_revision.producing_attempt_id",
                    "does not bind the exact successful historical Session Attempt",
                )
            settlements = [
                item
                for item in document["settlements"]
                if item["session_id"] == session["session_id"]
                and item["attempt_id"] == attempt["attempt_id"]
            ]
            if len(settlements) != 1 or settlements[0]["outcome"] != "succeeded":
                raise _error(
                    "candidate_producer_invalid",
                    "candidate_revision.producing_attempt_id",
                    "has no exact successful historical Session settlement",
                )

        candidates = document["candidates"]
        prior = [
            item
            for item in candidates
            if item["candidate_id"] == candidate["candidate_id"]
        ]
        if not prior:
            if candidate["revision"] != 1 or candidate["previous_revision"] is not None:
                raise _error(
                    "candidate_revision_lineage_invalid",
                    "candidate_revision.revision",
                    "initial Candidate registration must be revision one",
                )
            candidates.append(candidate)
        else:
            if len(prior) != 1:
                raise _error(
                    "candidate_revision_lineage_invalid",
                    "candidate_revision.candidate_id",
                    "does not identify one current Candidate head",
                )
            previous = prior[0]
            previous_digest = _sha256(canonical_json_bytes(previous))
            previous_reference = {
                "candidate_id": previous["candidate_id"],
                "revision": previous["revision"],
                "digest_sha256": previous_digest,
            }
            if (
                candidate["branch_id"] != previous["branch_id"]
                or candidate["revision"] != previous["revision"] + 1
                or candidate["previous_revision"] != previous["revision"]
                or previous_reference not in candidate["genealogy"]
                or {
                    "candidate_id": previous["candidate_id"],
                    "revision": previous["revision"],
                }
                not in session["candidate_revisions"]
            ):
                raise _error(
                    "candidate_revision_lineage_invalid",
                    "candidate_revision",
                    "must advance the exact same-Branch Candidate head, cite it "
                    "in genealogy, and be produced by a Session that froze it",
                )
            candidates[candidates.index(previous)] = candidate
        validated = validate_mission_bundle(document)
        if not validated.ok:
            return validated
        return OperationResult(
            value=validated.value,
            metrics={
                "candidate_id": candidate["candidate_id"],
                "candidate_revision": candidate["revision"],
                "candidate_digest_sha256": candidate_revision.digest_sha256,
                "canonical_effect": "none",
            },
        )
    except _MissionContractError as exc:
        return _failure(exc)


def _apply_strategy_revision_to_document(
    document: dict[str, Any],
    strategy_id: str,
    *,
    expected_strategy_revision: int,
    expected_branch_revision: int,
    attention_state: str,
    decision_capsule: Mapping[str, Any],
) -> dict[str, Any]:
    """Mutate one Strategy/Branch pair for a caller-owned atomic transition."""

    if document.get("schema_version") != MISSION_MODEL_SCHEMA_VERSION:
        raise _error(
            "mission_contract_invalid",
            "strategy_revision",
            "progressive Strategy revision requires the current Mission schema",
        )
    wanted = _string(strategy_id, "strategy_id")
    expected_strategy = _positive_int(
        expected_strategy_revision, "expected_strategy_revision"
    )
    expected_branch = _positive_int(
        expected_branch_revision, "expected_branch_revision"
    )
    strategies = [
        item for item in document["strategies"] if item["strategy_id"] == wanted
    ]
    if len(strategies) != 1:
        raise _error(
            "mission_topology_invalid",
            "strategy_id",
            "does not identify one Strategy",
        )
    strategy = strategies[0]
    branches = [
        item
        for item in document["branches"]
        if item["branch_id"] == strategy["branch_id"]
    ]
    if len(branches) != 1:
        raise _error(
            "mission_topology_invalid",
            "strategy.branch_id",
            "does not identify one Branch",
        )
    branch = branches[0]
    if (
        strategy["revision"] != expected_strategy
        or branch["revision"] != expected_branch
        or strategy["branch_revision"] != expected_branch
        or not strategy["is_current"]
        or branch["current_strategy_id"] != wanted
    ):
        raise _error(
            "mission_stale_control",
            "strategy_revision",
            "does not bind the exact current Strategy and Branch heads",
        )
    if attention_state not in {"active", "ready_unallocated", "dormant"}:
        raise _error(
            "mission_contract_invalid",
            "attention_state",
            "inactive revision supports continuation, ready-unallocated, or pause",
        )
    capsule = deep_thaw(_mapping(decision_capsule, "decision_capsule"))
    probe = deep_thaw(strategy)
    probe.update(
        {
            "revision": expected_strategy + 1,
            "branch_revision": expected_branch + 1,
            "attention_state": attention_state,
            "decision_capsule": capsule,
            "decision_capsule_sha256": _strategy_capsule_digest(capsule),
            "lifecycle": "dormant" if attention_state == "dormant" else "active",
        }
    )
    _validate_strategy_v3(probe, "strategy_revision")
    branch["revision"] = expected_branch + 1
    branch["current_disposition"] = (
        "pause" if attention_state == "dormant" else "continue"
    )
    branch["lifecycle"] = "dormant" if attention_state == "dormant" else "active"
    strategy.update(probe)
    return {
        "strategy_revision_before": expected_strategy,
        "strategy_revision_after": expected_strategy + 1,
        "branch_revision_before": expected_branch,
        "branch_revision_after": expected_branch + 1,
        "attention_state": attention_state,
    }


def apply_executive_strategy_decision(
    bundle: MissionBundle,
    executive_strategy_decision: object,
) -> OperationResult[MissionBundle]:
    """Apply one coordinating-Codex decision to Strategy and Branch state.

    The decision must be issued from one current Executive Epoch authority.
    Currentness is checked again by WorkspaceStore when the resulting Mission
    transition is committed, so a worker output or caller-authored parameter
    mapping cannot acquire Strategy authority through this pure model seam.
    """

    try:
        from .mission_executive import ExecutiveStrategyDecision

        if type(executive_strategy_decision) is not ExecutiveStrategyDecision:
            raise _error(
                "mission_strategy_authority_invalid",
                "executive_strategy_decision",
                "requires an exact issuer-owned ExecutiveStrategyDecision",
            )
        try:
            executive_strategy_decision.verify_issued()
        except (TypeError, ValueError) as exc:
            raise _error(
                "mission_strategy_authority_invalid",
                "executive_strategy_decision",
                str(exc),
            ) from exc
        decision = executive_strategy_decision.document
        if (
            decision["project_id"] != bundle.document["project_id"]
            or decision["mission_bundle_sha256"] != bundle.digest_sha256
        ):
            raise _error(
                "mission_stale_control",
                "executive_strategy_decision.mission_bundle_sha256",
                "does not bind the exact pre-transition Mission bundle",
            )
        missions = [
            item
            for item in bundle.document["missions"]
            if item["mission_id"] == decision["mission_id"]
            and item["revision"] == decision["mission_revision"]
            and item["lifecycle"] == "active"
            and item["effective"]
        ]
        if len(missions) != 1:
            raise _error(
                "mission_stale_control",
                "executive_strategy_decision.mission_id",
                "does not bind one current active Mission",
            )
        document = deep_thaw(bundle.document)
        metrics = _apply_strategy_revision_to_document(
            document,
            str(decision["target_strategy_id"]),
            expected_strategy_revision=int(decision["target_strategy_revision"]),
            expected_branch_revision=int(decision["target_branch_revision"]),
            attention_state=str(decision["attention_state"]),
            decision_capsule=deep_thaw(decision["decision_capsule"]),
        )
        branches = [
            item
            for item in bundle.document["branches"]
            if item["branch_id"] == decision["target_branch_id"]
            and item["revision"] == decision["target_branch_revision"]
            and item["current_strategy_id"] == decision["target_strategy_id"]
        ]
        if len(branches) != 1:
            raise _error(
                "mission_stale_control",
                "executive_strategy_decision.target_branch_id",
                "does not bind the exact target Branch head",
            )
        validated = validate_mission_bundle(document)
        if not validated.ok:
            return validated
        return OperationResult(
            value=validated.value,
            metrics=metrics,
        )
    except _MissionContractError as exc:
        return _failure(exc)


def executive_strategy_transition_parameters(
    executive_strategy_decision: object,
) -> Mapping[str, Any]:
    """Project the only accepted Mission-transition parameter envelope."""

    from .mission_executive import ExecutiveStrategyDecision

    if type(executive_strategy_decision) is not ExecutiveStrategyDecision:
        raise TypeError("exact ExecutiveStrategyDecision is required")
    executive_strategy_decision.verify_issued()
    return deep_freeze(
        {
            "executive_strategy_decision": deep_thaw(
                executive_strategy_decision.document
            ),
            "executive_strategy_decision_sha256": (
                executive_strategy_decision.digest_sha256
            ),
        }
    )


def direct_mission_fence_successor(
    mission: Mapping[str, Any],
    *,
    fenced_at: str,
) -> Mapping[str, Any]:
    """Derive the sole field-only revoked successor of one direct Mission owner."""

    record = _mapping(mission, "mission")
    keys = set(record)
    if keys not in (
        _MISSION_KEYS,
        _LEGACY_MISSION_KEYS,
        _SUCCESSOR_MISSION_KEYS,
        _LEGACY_SUCCESSOR_MISSION_KEYS,
    ):
        raise _error(
            "mission_contract_invalid",
            "mission",
            "direct Mission owner has the wrong closed shape",
        )
    if keys in (_SUCCESSOR_MISSION_KEYS, _LEGACY_SUCCESSOR_MISSION_KEYS):
        successor_mission_contract(
            {
                "purpose": record["purpose"],
                "execution_policy": record["execution_policy"],
            }
        )
    _string(record["mission_id"], "mission.mission_id")
    if (
        record["lifecycle"] != "active"
        or record["effective"] is not True
        or record["fence_reason"] is not None
        or record["fenced_at"] is not None
    ):
        raise _error(
            "mission_lifecycle_invalid",
            "mission",
            "only one current effective unfenced Mission may be directly fenced",
        )
    control_revision = _positive_int(
        record["control_revision"],
        "mission.control_revision",
    )
    if _iso(fenced_at, "fenced_at") is None:
        raise _error(
            "mission_fence_invalid",
            "fenced_at",
            "must not be null",
        )
    successor = deep_thaw(record)
    successor.update(
        {
            "lifecycle": "held",
            "effective": False,
            "fence_reason": MissionFenceReason.REVOKED.value,
            "fenced_at": fenced_at,
            "control_revision": control_revision + 1,
        }
    )
    return deep_freeze(successor)


def fence_mission(
    bundle: MissionBundle,
    mission_id: str,
    *,
    expected_mission_revision: int,
    reason: MissionFenceReason | str,
    effective_at: str,
) -> OperationResult[MissionBundle]:
    """Make one inactive Mission ineffective while preserving research identity.

    Fencing is the proof-neutral response to expiry, revocation, or
    supersession.  It blocks new action immediately, holds every nonterminal
    owned Session and open reservation, and leaves Branches and Candidates
    byte-for-byte unchanged so accounting and Evidence reconciliation can
    continue before ordinary closeout.
    """

    try:
        wanted = _string(mission_id, "mission_id")
        expected_revision = _positive_int(
            expected_mission_revision, "expected_mission_revision"
        )
        try:
            fence_reason = MissionFenceReason(reason)
        except (TypeError, ValueError):
            raise _error(
                "mission_fence_invalid",
                "reason",
                "is not an allowed Mission fence reason",
            ) from None
        transition_time = _iso(effective_at, "effective_at")
        if transition_time is None:
            raise _error(
                "mission_fence_invalid", "effective_at", "must not be null"
            )

        document = deep_thaw(bundle.document)
        current_time = _iso(document["evaluated_at"], "mission_bundle.evaluated_at")
        if current_time is None or transition_time < current_time:
            raise _error(
                "mission_fence_invalid",
                "effective_at",
                "cannot move Mission evaluation time backward",
            )
        matches = [item for item in document["missions"] if item["mission_id"] == wanted]
        if len(matches) != 1:
            raise _error(
                "mission_topology_invalid",
                "mission_id",
                "does not identify one Mission",
            )
        mission = matches[0]
        if mission["revision"] != expected_revision:
            raise _error(
                "mission_stale_control",
                "expected_mission_revision",
                "does not match the current Mission revision",
            )
        if mission["lifecycle"] != "active" or not mission["effective"]:
            raise _error(
                "mission_lifecycle_invalid",
                "mission_id",
                "only the current effective Mission may be fenced",
            )
        if fence_reason is MissionFenceReason.EXPIRED:
            authorizations = [
                item
                for item in document["authorizations"]
                if item["authorization_id"] == mission["authorization_id"]
            ]
            if len(authorizations) != 1:
                raise _error(
                    "mission_authorization_invalid",
                    "mission_id",
                    "Mission authorization is unresolved",
                )
            expiry = _iso(
                authorizations[0]["expires_at"],
                "mission_authorization.expires_at",
            )
            if expiry is None or transition_time < expiry:
                raise _error(
                    "mission_fence_invalid",
                    "effective_at",
                    "expiry fence requires time at or after authorization expiry",
                )

        branches_before = canonical_json_bytes(document["branches"])
        candidates_before = canonical_json_bytes(document["candidates"])
        before_control = mission["control_revision"]
        document["evaluated_at"] = effective_at
        mission["lifecycle"] = "held"
        mission["effective"] = False
        mission["fence_reason"] = fence_reason.value
        mission["fenced_at"] = effective_at
        mission["control_revision"] = before_control + 1

        owned_sessions = [
            item for item in document["sessions"] if item["mission_id"] == wanted
        ]
        owned_session_ids = {item["session_id"] for item in owned_sessions}
        for session in owned_sessions:
            if session["lifecycle"] != "closed":
                session["lifecycle"] = "held"
        for reservation in document["reservations"]:
            if (
                reservation["session_id"] in owned_session_ids
                and reservation["status"] == "reserved"
            ):
                reservation["status"] = "held"
        existing_hold_ids = {item["hold_id"] for item in document["holds"]}
        for session in owned_sessions:
            if session["lifecycle"] != "held" or not any(
                reservation["session_id"] == session["session_id"]
                and reservation["status"] == "held"
                for reservation in document["reservations"]
            ):
                continue
            hold_id = (
                f"hold.mission_fence.{wanted}.{fence_reason.value}."
                f"{session['session_id']}"
            )
            if hold_id not in existing_hold_ids:
                document["holds"].append(
                    {
                        "hold_id": hold_id,
                        "session_id": session["session_id"],
                        "reason": f"mission_{fence_reason.value}",
                        "status": "active",
                    }
                )
                existing_hold_ids.add(hold_id)

        if canonical_json_bytes(document["branches"]) != branches_before:
            raise _error(
                "mission_authority_violation",
                "mission_bundle.branches",
                "Mission fence cannot alter Branch state",
            )
        if canonical_json_bytes(document["candidates"]) != candidates_before:
            raise _error(
                "mission_authority_violation",
                "mission_bundle.candidates",
                "Mission fence cannot alter Candidate state",
            )
        validated = validate_mission_bundle(document)
        if not validated.ok:
            return validated
        return OperationResult(
            value=validated.value,
            metrics={
                "mission_fenced": True,
                "mission_control_revision_before": before_control,
                "mission_control_revision_after": before_control + 1,
                "held_sessions": sum(
                    item["lifecycle"] == "held" for item in owned_sessions
                ),
                "branches_preserved": len(bundle.document["branches"]),
                "candidates_preserved": len(bundle.document["candidates"]),
            },
        )
    except _MissionContractError as exc:
        return _failure(exc)


def close_mission(bundle: MissionBundle, mission_id: str) -> OperationResult[MissionBundle]:
    """Close one Mission without deleting its Branches, Candidates, or history."""

    try:
        wanted = _string(mission_id, "mission_id")
        document = deep_thaw(bundle.document)
        matches = [item for item in document["missions"] if item["mission_id"] == wanted]
        if len(matches) != 1:
            raise _error("mission_topology_invalid", "mission_id", "does not identify one Mission")
        matches[0]["lifecycle"] = "closed"
        matches[0]["effective"] = False
        owned_session_ids = {
            item["session_id"]
            for item in document["sessions"]
            if item["mission_id"] == wanted
        }
        sessions_by_id = {
            item["session_id"]: item
            for item in document["sessions"]
        }
        if any(
            item["session_id"] in owned_session_ids
            and item["status"] in {"reserved", "held"}
            and not (
                _session_contract_generation(
                    sessions_by_id[item["session_id"]],
                    "close_mission.session",
                )
                == "current"
                and sessions_by_id[item["session_id"]]["lifecycle"] == "closed"
            )
            for item in document["reservations"]
        ):
            raise _error("mission_accounting_invalid", "mission_id", "cannot close Mission with outstanding reservations")
        for strategy in document["strategies"]:
            if strategy["mission_id"] == wanted:
                strategy["lifecycle"] = "dormant"
                strategy["attention_state"] = "dormant"
                strategy["decision_capsule"]["attention_transition"] = "pause"
                strategy["decision_capsule_sha256"] = _strategy_capsule_digest(
                    strategy["decision_capsule"]
                )
        owned_strategy_ids = {
            item["strategy_id"]
            for item in document["strategies"]
            if item["mission_id"] == wanted
        }
        for branch in document["branches"]:
            if branch["current_strategy_id"] in owned_strategy_ids:
                branch["lifecycle"] = "dormant"
                branch["current_disposition"] = "pause"
        for session in document["sessions"]:
            if session["mission_id"] == wanted:
                session["lifecycle"] = "closed"
        for hold in document["holds"]:
            if hold["session_id"] in owned_session_ids and hold["status"] == "active":
                hold["status"] = "released"
        validated = validate_mission_bundle(document)
        if not validated.ok:
            return validated
        value = validated.value
    except _MissionContractError as exc:
        return _failure(exc)
    return OperationResult(
        value=value,
        metrics={
            "branches_preserved": len(bundle.document["branches"]),
            "candidates_preserved": len(bundle.document["candidates"]),
        },
    )


def issue_mission_state_transition(
    before_mission: MissionBundle,
    after_mission: MissionBundle,
    *,
    transition_kind: MissionTransitionKind | str,
    parameters: Mapping[str, Any],
    research_control_snapshot: object | None = None,
    candidate_revision: object | None = None,
    verified_semantic_output: object | None = None,
    executive_strategy_decision: object | None = None,
) -> OperationResult[MissionStateTransitionCertificate]:
    """Issue a sealed certificate for one exact incumbent Mission transition."""

    try:
        if type(before_mission) is not MissionBundle or type(
            after_mission
        ) is not MissionBundle:
            raise _error(
                "mission_transition_invalid",
                "mission_transition",
                "requires exact before and after MissionBundle values",
            )
        for label, bundle in (
            ("before_mission", before_mission),
            ("after_mission", after_mission),
        ):
            validated = validate_mission_bundle(deep_thaw(bundle.document))
            if (
                not validated.ok
                or validated.value is None
                or validated.value.digest_sha256 != bundle.digest_sha256
            ):
                raise _error(
                    "mission_transition_invalid",
                    f"mission_transition.{label}",
                    "is not an exact validated MissionBundle",
                )
        try:
            kind = MissionTransitionKind(transition_kind)
        except (TypeError, ValueError):
            raise _error(
                "mission_transition_invalid",
                "mission_transition.transition_kind",
                "is not an allowed incumbent Mission transition",
            ) from None
        values = _mapping(parameters, "mission_transition.parameters")
        if kind not in {
            MissionTransitionKind.CREATE_PLANNED_SESSION,
            MissionTransitionKind.ACTIVATE_PLANNED_SESSION,
        } and research_control_snapshot is not None:
            raise _error(
                "mission_transition_invalid",
                "mission_transition.research_control_snapshot",
                "is accepted only for planned-Session creation or activation",
            )
        if (
            kind is MissionTransitionKind.REGISTER_CANDIDATE_REVISION
        ) != (candidate_revision is not None):
            raise _error(
                "mission_transition_invalid",
                "mission_transition.candidate_revision",
                "is required only for Candidate registration",
            )
        if (
            kind is MissionTransitionKind.RECORD_SESSION_SEMANTIC_OUTCOME
        ) != (verified_semantic_output is not None):
            raise _error(
                "mission_transition_invalid",
                "mission_transition.verified_semantic_output",
                "is required only for semantic Session closure",
            )
        if (kind is MissionTransitionKind.REVISE_STRATEGY) != (
            executive_strategy_decision is not None
        ):
            raise _error(
                "mission_transition_invalid",
                "mission_transition.executive_strategy_decision",
                "is required only for coordinating-Codex Strategy revision",
            )
        if kind is MissionTransitionKind.REVISE_STRATEGY:
            try:
                expected_parameters = executive_strategy_transition_parameters(
                    executive_strategy_decision
                )
            except (TypeError, ValueError) as exc:
                raise _error(
                    "mission_strategy_authority_invalid",
                    "mission_transition.executive_strategy_decision",
                    str(exc),
                ) from exc
            if canonical_json_bytes(values) != canonical_json_bytes(
                expected_parameters
            ):
                raise _error(
                    "mission_transition_invalid",
                    "mission_transition.parameters",
                    "does not equal the issued Executive Strategy decision",
                )
            result = apply_executive_strategy_decision(
                before_mission, executive_strategy_decision
            )
        elif kind is MissionTransitionKind.REGISTER_CANDIDATE_REVISION:
            _exact(
                values,
                {
                    "candidate_id",
                    "candidate_revision",
                    "candidate_digest_sha256",
                },
                "mission_transition.parameters",
            )
            from .candidate_contract import CandidateRevision

            if type(candidate_revision) is not CandidateRevision:
                raise _error(
                    "mission_transition_invalid",
                    "mission_transition.candidate_revision",
                    "requires an exact issuer-owned CandidateRevision",
                )
            if not candidate_revision.verify_issued():
                raise _error(
                    "mission_transition_invalid",
                    "mission_transition.candidate_revision",
                    "Candidate issuer binding is invalid",
                )
            if (
                values["candidate_id"]
                != candidate_revision.document["candidate_id"]
                or values["candidate_revision"]
                != candidate_revision.document["revision"]
                or values["candidate_digest_sha256"]
                != candidate_revision.digest_sha256
            ):
                raise _error(
                    "mission_transition_invalid",
                    "mission_transition.parameters",
                    "does not bind the exact Candidate revision",
                )
            result = register_candidate_revision(
                before_mission, candidate_revision
            )
        elif kind is MissionTransitionKind.RECORD_SESSION_SEMANTIC_OUTCOME:
            _exact(
                values,
                {"session_id", "semantic_outcome_binding"},
                "mission_transition.parameters",
            )
            session_id = _string(
                values["session_id"],
                "mission_transition.parameters.session_id",
            )
            result = record_verified_session_semantic_outcome(
                before_mission,
                verified_semantic_output,
            )
            if result.ok and result.value is not None:
                sessions = [
                    item for item in result.value.document["sessions"]
                    if item["session_id"] == session_id
                ]
                if (
                    len(sessions) != 1
                    or sessions[0]["semantic_outcome_binding"] is None
                    or canonical_json_bytes(
                        sessions[0]["semantic_outcome_binding"]
                    )
                    != canonical_json_bytes(values["semantic_outcome_binding"])
                ):
                    raise _error(
                        "mission_transition_invalid",
                        "mission_transition.parameters.semantic_outcome_binding",
                        "does not equal the exact derived semantic binding",
                    )
        elif kind is MissionTransitionKind.CREATE_PLANNED_SESSION:
            if (
                before_mission.document["schema_version"]
                == MISSION_MODEL_SCHEMA_VERSION
            ):
                _exact(
                    values,
                    {
                        "creation",
                        "research_control_snapshot_sha256",
                        "research_control_projection_sha256",
                    },
                    "mission_transition.parameters",
                )
                snapshot_sha256 = _sha(
                    values["research_control_snapshot_sha256"],
                    "mission_transition.parameters.research_control_snapshot_sha256",
                )
                projection_sha256 = _sha(
                    values["research_control_projection_sha256"],
                    "mission_transition.parameters.research_control_projection_sha256",
                )
                from .workspace_store import (
                    validate_atomic_session_creation_against_research_control,
                )

                creation_result = (
                    validate_atomic_session_creation_against_research_control(
                        _mapping(
                            values["creation"],
                            "mission_transition.parameters.creation",
                        ),
                        existing=before_mission,
                        control_snapshot=research_control_snapshot,
                    )
                )
                if not creation_result.ok or creation_result.value is None:
                    return OperationResult(
                        value=None, failure=creation_result.failure
                    )
                admitted_creation = creation_result.value
                if (
                    admitted_creation.research_control_snapshot_sha256
                    != snapshot_sha256
                    or admitted_creation.research_control_projection_sha256
                    != projection_sha256
                ):
                    raise _error(
                        "mission_transition_invalid",
                        "mission_transition.parameters",
                        "does not bind the exact store-issued research-control snapshot",
                    )
                admitted_creation.verify_issued()
                creation = admitted_creation.creation
            else:
                _exact(
                    values,
                    {"creation"},
                    "mission_transition.parameters",
                )
                if research_control_snapshot is not None:
                    raise _error(
                        "mission_transition_invalid",
                        "mission_transition.research_control_snapshot",
                        "legacy schema-v2 creation does not consume research control",
                    )
                creation_result = validate_atomic_session_creation(
                    _mapping(
                        values["creation"],
                        "mission_transition.parameters.creation",
                    ),
                    existing=before_mission,
                )
                if not creation_result.ok or creation_result.value is None:
                    return OperationResult(
                        value=None, failure=creation_result.failure
                    )
                creation = creation_result.value
            result = apply_atomic_session_creation(
                before_mission, creation
            )
        elif kind is MissionTransitionKind.ACTIVATE_PLANNED_SESSION:
            _exact(
                values,
                {
                    "session_id",
                    "expected_session_revision",
                    "research_control_snapshot_sha256",
                    "research_control_projection_sha256",
                },
                "mission_transition.parameters",
            )
            session_id = _string(
                values["session_id"],
                "mission_transition.parameters.session_id",
            )
            snapshot_sha256 = _sha(
                values["research_control_snapshot_sha256"],
                "mission_transition.parameters.research_control_snapshot_sha256",
            )
            projection_sha256 = _sha(
                values["research_control_projection_sha256"],
                "mission_transition.parameters.research_control_projection_sha256",
            )
            from .workspace_store import (
                validate_session_activation_against_research_control,
            )

            activation_result = validate_session_activation_against_research_control(
                session_id,
                existing=before_mission,
                control_snapshot=research_control_snapshot,
            )
            if not activation_result.ok or activation_result.value is None:
                return OperationResult(value=None, failure=activation_result.failure)
            admitted_activation = activation_result.value
            if (
                admitted_activation.research_control_snapshot_sha256
                != snapshot_sha256
                or admitted_activation.research_control_projection_sha256
                != projection_sha256
            ):
                raise _error(
                    "mission_transition_invalid",
                    "mission_transition.parameters",
                    "does not bind the exact store-issued activation projection",
                )
            admitted_activation.verify_issued()
            result = activate_planned_session(
                before_mission,
                session_id,
                expected_session_revision=_positive_int(
                    values["expected_session_revision"],
                    "mission_transition.parameters.expected_session_revision",
                ),
            )
        elif kind is MissionTransitionKind.FENCE_MISSION:
            _exact(
                values,
                {
                    "mission_id",
                    "expected_mission_revision",
                    "reason",
                    "effective_at",
                },
                "mission_transition.parameters",
            )
            result = fence_mission(
                before_mission,
                _string(
                    values["mission_id"],
                    "mission_transition.parameters.mission_id",
                ),
                expected_mission_revision=_positive_int(
                    values["expected_mission_revision"],
                    "mission_transition.parameters.expected_mission_revision",
                ),
                reason=values["reason"],
                effective_at=_string(
                    values["effective_at"],
                    "mission_transition.parameters.effective_at",
                ),
            )
        else:
            _exact(values, {"mission_id"}, "mission_transition.parameters")
            result = close_mission(
                before_mission,
                _string(values["mission_id"], "mission_transition.parameters.mission_id"),
            )
        if not result.ok or result.value is None:
            return OperationResult(value=None, failure=result.failure)
        derived = result.value
        if (
            derived.digest_sha256 != after_mission.digest_sha256
            or canonical_json_bytes(derived.document)
            != canonical_json_bytes(after_mission.document)
        ):
            raise _error(
                "mission_transition_mismatch",
                "mission_transition.after_mission",
                "caller post-state is not the exact incumbent transition result",
            )
        frozen_parameters = deep_freeze(deep_thaw(values))
        mapping = _mission_transition_mapping(
            before_mission=before_mission,
            after_mission=after_mission,
            transition_kind=kind,
            parameters=frozen_parameters,
            mathematical_effect="none",
            adapter_state="inactive",
        )
        transition_sha256 = _sha256(canonical_json_bytes(mapping))
        certificate = MissionStateTransitionCertificate(
            before_mission=before_mission,
            after_mission=after_mission,
            transition_kind=kind,
            parameters=frozen_parameters,
            transition_sha256=transition_sha256,
            _issuer_token=_MISSION_TRANSITION_ISSUER_TOKEN,
            _issuer_seal=_mission_transition_seal(mapping, transition_sha256),
        )
    except _MissionContractError as exc:
        return _failure(exc)
    return OperationResult(
        value=certificate,
        metrics={
            "mission_transition_verified": True,
            "adapter_state": "inactive",
            "mathematical_effect": "none",
        },
    )


def validate_successor_session(
    previous: Mapping[str, Any],
    successor: Mapping[str, Any],
    *,
    successor_context: Mapping[str, Any],
    mission_bundle: MissionBundle,
) -> OperationResult[Mapping[str, Any]]:
    """Validate a full successor and reject identity-only Session churn."""

    try:
        previous_is_v3 = "topology" in previous
        previous_generation = _session_contract_generation(
            previous, "previous_session"
        )
        _validate_context_session(successor_context, successor, "successor")
        successor_generation = _session_contract_generation(
            successor, "successor_session"
        )
        if (
            previous_is_v3 != ("topology" in successor)
            or previous_generation != successor_generation
        ):
            raise _error(
                "mission_contract_invalid",
                "successor_session",
                "cannot change Mission schema generation through Session succession",
            )
        stored_previous = [
            item
            for item in mission_bundle.document["sessions"]
            if item["session_id"] == previous["session_id"]
        ]
        if (
            len(stored_previous) != 1
            or canonical_json_bytes(stored_previous[0])
            != canonical_json_bytes(previous)
        ):
            raise _error("mission_stale_control", "previous_session", "must be the exact persisted predecessor Session")
        if previous["session_id"] == successor["session_id"]:
            raise _error("mission_anti_loop", "successor_session.session_id", "must be a new Session identity")
        if successor["session_id"] in {
            item["session_id"] for item in mission_bundle.document["sessions"]
        } or successor_context["context_id"] in {
            item["context_id"] for item in mission_bundle.document["contexts"]
        }:
            raise _error("mission_identity_collision", "successor_session", "successor Context and Session identities must be new")
        discriminator_keys = (
            "project_id",
            "coordination_epoch",
            "canonical_baseline_sha256",
            "program_revision",
            "explicit_no_program",
            "branch_id",
            "branch_revision",
            "strategy_id",
            "strategy_revision",
            "mission_id",
            "mission_revision",
            "authorization_id",
            "authorization_revision",
            "control_revision",
            "requested_action",
            "role",
            "question",
            "output_contract_sha256",
            "context_packet_sha256",
            "context_packet_byte_length",
            "context_renderer_contract_version",
            "prompt_input_assessment_sha256",
            "candidate_revisions",
            "explicit_no_candidate",
        )
        if previous_is_v3:
            discriminator_keys += (
                "topology",
                "session_function",
                "ready_unit_digest",
                "support_function",
                "input_references",
                "resolution_requirement_ref",
            )
        if all(previous[key] == successor[key] for key in discriminator_keys):
            raise _error("mission_anti_loop", "successor_session", "does not change a mathematical or control discriminator; retry the Attempt instead")

        bundle = mission_bundle.document
        if successor["project_id"] != bundle["project_id"] or successor["coordination_epoch"] != bundle["coordination_epoch"]:
            raise _error("mission_topology_invalid", "successor_session", "crosses project or coordination epoch")
        missions = [item for item in bundle["missions"] if item["mission_id"] == successor["mission_id"]]
        strategies = [item for item in bundle["strategies"] if item["strategy_id"] == successor["strategy_id"]]
        branches = [item for item in bundle["branches"] if item["branch_id"] == successor["branch_id"]]
        if any(len(items) != 1 for items in (missions, strategies, branches)):
            raise _error("mission_topology_invalid", "successor_session", "contains unresolved Mission topology")
        mission, strategy, branch = missions[0], strategies[0], branches[0]
        if (
            not mission["effective"]
            or mission["lifecycle"] != "active"
            or not strategy["is_current"]
            or strategy["lifecycle"] != "active"
            or strategy["mission_id"] != mission["mission_id"]
            or strategy["branch_id"] != branch["branch_id"]
            or branch["current_strategy_id"] != strategy["strategy_id"]
        ):
            raise _error("mission_stale_control", "successor_session.strategy_id", "must bind the current active Strategy and effective Mission")
        if (
            successor["mission_revision"] != mission["revision"]
            or successor["strategy_revision"] != strategy["revision"]
            or successor["branch_revision"] != branch["revision"]
        ):
            raise _error("mission_stale_control", "successor_session", "contains stale topology revisions")
        authorizations = [
            item for item in bundle["authorizations"]
            if item["authorization_id"] == successor["authorization_id"]
        ]
        if (
            len(authorizations) != 1
            or successor["authorization_id"] != bundle["effective_authorization_id"]
            or successor["authorization_id"] != mission["authorization_id"]
        ):
            raise _error("mission_stale_control", "successor_session.authorization_id", "does not bind the effective restrictive authorization")
        authorization = authorizations[0]
        if (
            successor["authorization_revision"] != authorization["authorization_revision"]
            or successor["control_revision"] != mission["control_revision"]
            or successor["control_revision"] < authorization["control_revision"]
            or successor["requested_action"] not in authorization["allowed_actions"]
        ):
            raise _error(
                "mission_stale_control",
                "successor_session.authorization_revision",
                "does not bind the current Mission control under its authorization floor",
            )
        if successor["program_revision"] is None:
            if not authorization["allow_no_program"]:
                raise _error("mission_authority_violation", "successor_session.explicit_no_program", "no-program Session is not authorized")
        elif successor["program_revision"].split("@", 1)[0] not in authorization["allowed_program_ids"]:
            raise _error("mission_authority_violation", "successor_session.program_revision", "program is outside authorization")
        candidates = {item["candidate_id"]: item for item in bundle["candidates"]}
        for frozen in successor["candidate_revisions"]:
            candidate = candidates.get(frozen["candidate_id"])
            if candidate is None or candidate["revision"] != frozen["revision"] or candidate["branch_id"] != successor["branch_id"]:
                raise _error("mission_topology_invalid", "successor_session.candidate_revisions", "does not bind exact Candidate revisions on the active Branch")
        value = deep_freeze(successor)
    except _MissionContractError as exc:
        return _failure(exc)
    return OperationResult(value=value)
