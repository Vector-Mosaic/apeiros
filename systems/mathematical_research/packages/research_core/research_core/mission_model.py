"""Closed, proof-neutral Mission topology and accounting control model.

This module deliberately has no repository writer, scheduler, provider adapter,
or canonical-state authority.  It validates synthetic Mission documents and
returns deeply immutable value objects for bounded autonomous research control.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Mapping, Sequence

from .json_support import canonical_json_bytes
from .research_model import OperationFailure, OperationResult, deep_freeze, deep_thaw
from .research_semantics import (
    AttentionTransition,
    ResolutionRequirementKind,
    SessionFunction,
    SessionTopology,
    StrategyDecisionClass,
    clears_requirement,
)


MISSION_MODEL_SCHEMA_VERSION = 4
_MISSION_TRANSITION_ISSUER_TOKEN = object()
_MISSION_TRANSITION_ISSUER_SECRET = os.urandom(32)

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
    "allowed_providers",
    "allowed_network_scopes",
    "resource_ceilings",
    "allow_no_program",
    "expires_at",
}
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
    "unresolved_decision_bundle_ceiling",
}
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
    "branch_fingerprint_sha256",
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
}
_SESSION_KEYS = {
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
    "topology",
    "session_function",
    "ready_unit_digest",
    "support_function",
    "input_references",
    "resolution_requirement_ref",
}
_INPUT_REFERENCE_KEYS = {"kind", "identity", "revision"}
_RESOLUTION_REQUIREMENT_REF_KEYS = {
    "relation_id",
    "requirement_evidence_id",
    "requirement_revision",
    "requirement_kind",
}
_CANDIDATE_KEYS = {"candidate_id", "branch_id", "revision", "lifecycle"}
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
_ATTEMPT_REFERENCE_KEYS = {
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
_ATOMIC_KEYS = {"context", "session", "reservation"}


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
    reservation: Mapping[str, Any]
    digest_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "context", deep_freeze(self.context))
        object.__setattr__(self, "session", deep_freeze(self.session))
        object.__setattr__(self, "reservation", deep_freeze(self.reservation))
        material = {
            "context": deep_thaw(self.context),
            "session": deep_thaw(self.session),
            "reservation": deep_thaw(self.reservation),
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
        "allowed_providers",
        "allowed_network_scopes",
    ):
        _unique_strings(record[key], f"{location}.{key}")
    ceilings = _mapping(record["resource_ceilings"], f"{location}.resource_ceilings")
    if not ceilings:
        raise _error("mission_authorization_invalid", f"{location}.resource_ceilings", "must not be empty")
    for key, amount in ceilings.items():
        _string(key, f"{location}.resource_ceilings")
        if isinstance(amount, bool) or not isinstance(amount, (int, float)) or amount < 0:
            raise _error("mission_authorization_invalid", f"{location}.resource_ceilings.{key}", "must be a non-negative number")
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
            "allowed_providers",
            "allowed_network_scopes",
        ):
            if not set(child[key]).issubset(set(parent[key])):
                raise _error("mission_authorization_expansion", f"child_authorization.{key}", "is not a subset of parent authority")
        parent_ceilings = parent["resource_ceilings"]
        child_ceilings = child["resource_ceilings"]
        if not set(child_ceilings).issubset(set(parent_ceilings)):
            raise _error("mission_authorization_expansion", "child_authorization.resource_ceilings", "introduces a new resource class")
        if any(child_ceilings[key] > parent_ceilings[key] for key in child_ceilings):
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
        SessionFunction(unit["unit_kind"])
    except (TypeError, ValueError):
        raise _error(
            "mission_contract_invalid",
            f"{location}.unit_kind",
            "is not a closed Session function",
        ) from None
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
    _sha(
        capsule["branch_fingerprint_sha256"],
        f"{location}.decision_capsule.branch_fingerprint_sha256",
    )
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
            SessionFunction(item["unit_kind"])
        except (TypeError, ValueError):
            raise _error(
                "mission_contract_invalid",
                f"{item_location}.unit_kind",
                "is not a closed Session function",
            ) from None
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
        _exact(item, _INPUT_REFERENCE_KEYS, item_location)
        if item["kind"] not in {"program", "branch", "candidate"}:
            raise _error(
                "mission_contract_invalid",
                f"{item_location}.kind",
                "is not a supported non-owning input kind",
            )
        identity = _string(item["identity"], f"{item_location}.identity")
        revision = _positive_int(item["revision"], f"{item_location}.revision")
        key = (item["kind"], identity, revision)
        if key in seen:
            raise _error("mission_contract_invalid", location, "contains duplicate inputs")
        seen.add(key)
        result.append(item)
    return tuple(result)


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
    material = {key: deep_thaw(session[key]) for key in keys}
    return _sha256(canonical_json_bytes(material))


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
    _exact(
        session,
        _SESSION_KEYS,
        f"{location}.session",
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
            ):
                raise _error(
                    "mission_topology_invalid",
                    f"{location}.session",
                    "mission_support requires explicit absent owning program, Branch, Strategy, and ready unit plus its exact support function",
                )
            if function not in {
                SessionFunction.NORMALIZATION,
                SessionFunction.COLLISION,
                SessionFunction.SOURCE_WORK,
                SessionFunction.REVIEW,
                SessionFunction.RECOMBINATION,
                SessionFunction.SYNTHESIS,
                SessionFunction.STRATEGY_WORK,
                SessionFunction.ADMISSION_PREPARATION,
                SessionFunction.VALIDATION,
                SessionFunction.CALIBRATION,
            }:
                raise _error(
                    "mission_topology_invalid",
                    f"{location}.session.session_function",
                    "is not a Mission-support function",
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
    if session["lifecycle"] not in {"planned", "active", "held", "closed"}:
        raise _error("mission_contract_invalid", f"{location}.session.lifecycle", "unsupported lifecycle")
    if session["lifecycle"] == "planned" and session["attempt_refs"]:
        raise _error(
            "mission_lifecycle_invalid",
            f"{location}.session.attempt_refs",
            "planned Session cannot already bind a Workstation Attempt",
        )
    expected_digest = session_plan_digest(session)
    if session["planned_session_digest"] != expected_digest:
        raise _error("mission_topology_invalid", f"{location}.session.planned_session_digest", "does not match the immutable Session plan")


def validate_atomic_session_creation(
    payload: Mapping[str, Any], *, existing: MissionBundle | None = None
) -> OperationResult[AtomicSessionCreation]:
    """Validate one inseparable Context + planned Session + reservation payload."""

    try:
        document = _mapping(payload, "atomic_session_creation")
        _exact(document, _ATOMIC_KEYS, "atomic_session_creation")
        context = _mapping(document["context"], "atomic_session_creation.context")
        session = _mapping(document["session"], "atomic_session_creation.session")
        reservation = _mapping(document["reservation"], "atomic_session_creation.reservation")
        _validate_context_session(context, session, "atomic_session_creation")
        if session["lifecycle"] != "planned" or session["attempt_refs"]:
            raise _error(
                "mission_topology_invalid",
                "atomic_session_creation.session",
                "initial Session must be planned with an empty Attempt-reference set",
            )
        _exact(reservation, _RESERVATION_KEYS, "atomic_session_creation.reservation")
        _string(reservation["reservation_id"], "atomic_session_creation.reservation.reservation_id")
        if reservation["session_id"] != session["session_id"]:
            raise _error("mission_accounting_invalid", "atomic_session_creation.reservation.session_id", "must bind the planned Session")
        _string(reservation["resource_kind"], "atomic_session_creation.reservation.resource_kind")
        if isinstance(reservation["amount"], bool) or not isinstance(reservation["amount"], (int, float)) or reservation["amount"] <= 0:
            raise _error("mission_accounting_invalid", "atomic_session_creation.reservation.amount", "must be positive")
        if reservation["status"] != "reserved" or reservation["attempt_id"] is not None:
            raise _error("mission_accounting_invalid", "atomic_session_creation.reservation", "new Session requires an unassigned reserved allocation")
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
            for key, record in (("context_id", context), ("session_id", session), ("reservation_id", reservation)):
                if record[key] in identities[key]:
                    raise _error("mission_identity_collision", f"atomic_session_creation.{key}", "already exists")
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
            ceiling = authorization["resource_ceilings"].get(reservation["resource_kind"])
            existing_total = sum(
                item["amount"]
                for item in source["reservations"]
                if item["status"] != "released"
                and next(
                    session_item for session_item in source["sessions"]
                    if session_item["session_id"] == item["session_id"]
                )["authorization_id"] == authorization["authorization_id"]
                and item["resource_kind"] == reservation["resource_kind"]
            )
            if ceiling is None or existing_total + reservation["amount"] > ceiling:
                raise _error("mission_accounting_invalid", "atomic_session_creation.reservation", "exceeds the effective authorization ceiling")
            active_sessions = sum(
                item["authorization_id"] == authorization["authorization_id"]
                and item["lifecycle"] != "closed"
                for item in source["sessions"]
            )
            session_ceiling = authorization["resource_ceilings"].get("session_count")
            if session_ceiling is None or active_sessions + 1 > session_ceiling:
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
        value = AtomicSessionCreation(context, session, reservation, digest)
    except _MissionContractError as exc:
        return _failure(exc)
    return OperationResult(value=value, metrics={"atomic_records": 3})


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
            "reservation": deep_thaw(creation.reservation),
        }
        validated_creation = validate_atomic_session_creation(
            material, existing=bundle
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
        document["reservations"].append(deep_thaw(creation.reservation))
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
                "atomic_records_appended": 3,
                "mission_control_revision_before": before_control,
                "mission_control_revision_after": before_control + 1,
            },
        )
    except _MissionContractError as exc:
        return _failure(exc)


def validate_mission_bundle(document: Mapping[str, Any]) -> OperationResult[MissionBundle]:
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
        missions = _unique_records(root["missions"], location="mission_bundle.missions", keys=_MISSION_KEYS, identity_key="mission_id")
        branches = _unique_records(root["branches"], location="mission_bundle.branches", keys=_BRANCH_KEYS, identity_key="branch_id")
        strategies = _unique_records(root["strategies"], location="mission_bundle.strategies", keys=_STRATEGY_KEYS, identity_key="strategy_id")
        contexts = _unique_records(root["contexts"], location="mission_bundle.contexts", keys=_CONTEXT_KEYS, identity_key="context_id")
        sessions = _unique_records(root["sessions"], location="mission_bundle.sessions", keys=_SESSION_KEYS, identity_key="session_id")
        candidates = _unique_records(root["candidates"], location="mission_bundle.candidates", keys=_CANDIDATE_KEYS, identity_key="candidate_id")
        reservations = _unique_records(root["reservations"], location="mission_bundle.reservations", keys=_RESERVATION_KEYS, identity_key="reservation_id")
        holds = _unique_records(root["holds"], location="mission_bundle.holds", keys=_HOLD_KEYS, identity_key="hold_id")
        attempt_references = _unique_records(
            root["attempt_references"],
            location="mission_bundle.attempt_references",
            keys=_ATTEMPT_REFERENCE_KEYS,
            identity_key="attempt_id",
        )
        settlements = _unique_records(root["settlements"], location="mission_bundle.settlements", keys=_SETTLEMENT_KEYS, identity_key="settlement_id")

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
            if schema_version == MISSION_MODEL_SCHEMA_VERSION:
                ceiling = mission["unresolved_decision_bundle_ceiling"]
                if isinstance(ceiling, bool) or not isinstance(ceiling, int) or ceiling < 1:
                    raise _error(
                        "mission_contract_invalid",
                        f"mission_bundle.missions[{index}].unresolved_decision_bundle_ceiling",
                        "must be a positive integer",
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
            _positive_int(candidate["revision"], f"mission_bundle.candidates[{index}].revision")
            if candidate["branch_id"] not in branch_by_id:
                raise _error("mission_topology_invalid", f"mission_bundle.candidates[{index}].branch_id", "is unresolved")
            if candidate["lifecycle"] not in {"active", "dormant", "superseded", "closed"}:
                raise _error("mission_contract_invalid", f"mission_bundle.candidates[{index}].lifecycle", "unsupported lifecycle")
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
                            or referenced_branch["revision"] != reference["revision"]
                        ):
                            raise _error(
                                "mission_topology_invalid",
                                f"mission_bundle.sessions[{index}].input_references",
                                "contains an unauthorized or stale Branch input",
                            )
                    else:
                        referenced_candidate = candidate_by_id.get(reference["identity"])
                        if (
                            referenced_candidate is None
                            or referenced_candidate["revision"] != reference["revision"]
                            or referenced_candidate["branch_id"]
                            not in authorization["allowed_branch_ids"]
                        ):
                            raise _error(
                                "mission_authority_violation",
                                f"mission_bundle.sessions[{index}].input_references",
                                "contains an unauthorized, stale, or unresolved Candidate input",
                            )
            for frozen in session["candidate_revisions"]:
                candidate = candidate_by_id.get(frozen["candidate_id"])
                revision_matches = (
                    candidate is not None
                    and (
                        candidate["revision"] == frozen["revision"]
                        if session["lifecycle"] != "closed"
                        else candidate["revision"] >= frozen["revision"]
                    )
                )
                if candidate is None or not revision_matches or candidate["branch_id"] != session["branch_id"]:
                    raise _error("mission_topology_invalid", f"mission_bundle.sessions[{index}].candidate_revisions", "does not bind an exact Candidate revision on the Session Branch")

        attempt_reference_by_id = {
            item["attempt_id"]: item for item in attempt_references
        }
        for index, reference in enumerate(attempt_references):
            for key in (
                "attempt_id",
                "session_id",
                "execution_intent_id",
            ):
                _string(
                    reference[key],
                    f"mission_bundle.attempt_references[{index}].{key}",
                )
            for key in (
                "intent_sha256",
                "result_envelope_sha256",
                "semantic_intent_sha256",
                "input_artifact_sha256",
            ):
                _sha(
                    reference[key],
                    f"mission_bundle.attempt_references[{index}].{key}",
                )
            _positive_int(
                reference["session_revision"],
                f"mission_bundle.attempt_references[{index}].session_revision",
            )
            if reference["attempt_owner"] != "workstation_control":
                raise _error(
                    "mission_authority_violation",
                    f"mission_bundle.attempt_references[{index}].attempt_owner",
                    "Attempt identity must remain Workstation-owned",
                )
            if reference["observed_lifecycle"] not in {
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
                    f"mission_bundle.attempt_references[{index}].observed_lifecycle",
                    "unsupported Workstation lifecycle",
                )
            session = session_by_id.get(reference["session_id"])
            if (
                session is None
                or reference["attempt_id"] not in session["attempt_refs"]
                or reference["session_revision"] != session["revision"]
            ):
                raise _error(
                    "mission_topology_invalid",
                    f"mission_bundle.attempt_references[{index}]",
                    "does not resolve the exact Session reference binding",
                )
        for index, session in enumerate(sessions):
            owned = {
                item["attempt_id"]
                for item in attempt_references
                if item["session_id"] == session["session_id"]
            }
            if set(session["attempt_refs"]) != owned:
                raise _error(
                    "mission_topology_invalid",
                    f"mission_bundle.sessions[{index}].attempt_refs",
                    "must exactly enumerate typed Workstation Attempt references",
                )

        reservation_by_id = {item["reservation_id"]: item for item in reservations}
        aggregate_reservations: dict[tuple[str, str], float] = {}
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
            if reservation["status"] != "released":
                session = session_by_id[reservation["session_id"]]
                key = (session["authorization_id"], reservation["resource_kind"])
                aggregate_reservations[key] = (
                    aggregate_reservations.get(key, 0.0) + reservation["amount"]
                )
        for (authorization_id, resource_kind), total in aggregate_reservations.items():
            ceiling = auth_by_id[authorization_id]["resource_ceilings"].get(resource_kind)
            if ceiling is None or total > ceiling:
                raise _error("mission_accounting_invalid", "mission_bundle.reservations", f"aggregate {resource_kind} reservation {total} exceeds authorization {authorization_id!r}")
        for authorization_id, authorization in auth_by_id.items():
            session_ceiling = authorization["resource_ceilings"].get("session_count")
            active_session_count = sum(
                session["authorization_id"] == authorization_id
                and session["lifecycle"] != "closed"
                for session in sessions
            )
            if session_ceiling is None or active_session_count > session_ceiling:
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
            if settlement["attempt_id"] not in session["attempt_refs"]:
                raise _error("mission_settlement_stale", f"mission_bundle.settlements[{index}].attempt_id", "is not bound by the settled Session")
            reference = attempt_reference_by_id[settlement["attempt_id"]]
            expected_attempt_bindings = {
                "session_id": reference["session_id"],
                "execution_intent_id": reference["execution_intent_id"],
                "result_envelope_sha256": reference["result_envelope_sha256"],
                "semantic_intent_sha256": reference["semantic_intent_sha256"],
                "outcome": reference["observed_lifecycle"],
            }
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
                if intent_document.get("schema_version") == 3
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


def revise_strategy(
    bundle: MissionBundle,
    strategy_id: str,
    *,
    expected_strategy_revision: int,
    expected_branch_revision: int,
    attention_state: str,
    decision_capsule: Mapping[str, Any],
) -> OperationResult[MissionBundle]:
    """Atomically revise one current Strategy and its Branch disposition.

    This inactive transition covers ordinary continuation, ready-unallocated,
    and pause.  Successor-Branch formation remains a separately composed
    transition rather than a stored ``redirect`` state.
    """

    try:
        if bundle.document["schema_version"] != MISSION_MODEL_SCHEMA_VERSION:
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
        document = deep_thaw(bundle.document)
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
        branch["lifecycle"] = (
            "dormant" if attention_state == "dormant" else "active"
        )
        strategy.update(probe)
        validated = validate_mission_bundle(document)
        if not validated.ok:
            return validated
        return OperationResult(
            value=validated.value,
            metrics={
                "strategy_revision_before": expected_strategy,
                "strategy_revision_after": expected_strategy + 1,
                "branch_revision_before": expected_branch,
                "branch_revision_after": expected_branch + 1,
                "attention_state": attention_state,
            },
        )
    except _MissionContractError as exc:
        return _failure(exc)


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
        if any(
            item["session_id"] in owned_session_ids
            and item["status"] in {"reserved", "held"}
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
        if (
            kind is not MissionTransitionKind.CREATE_PLANNED_SESSION
            and research_control_snapshot is not None
        ):
            raise _error(
                "mission_transition_invalid",
                "mission_transition.research_control_snapshot",
                "is accepted only for atomic planned-Session creation",
            )
        if kind is MissionTransitionKind.REVISE_STRATEGY:
            _exact(
                values,
                {
                    "strategy_id",
                    "expected_strategy_revision",
                    "expected_branch_revision",
                    "attention_state",
                    "decision_capsule",
                },
                "mission_transition.parameters",
            )
            result = revise_strategy(
                before_mission,
                _string(
                    values["strategy_id"],
                    "mission_transition.parameters.strategy_id",
                ),
                expected_strategy_revision=_positive_int(
                    values["expected_strategy_revision"],
                    "mission_transition.parameters.expected_strategy_revision",
                ),
                expected_branch_revision=_positive_int(
                    values["expected_branch_revision"],
                    "mission_transition.parameters.expected_branch_revision",
                ),
                attention_state=_string(
                    values["attention_state"],
                    "mission_transition.parameters.attention_state",
                ),
                decision_capsule=_mapping(
                    values["decision_capsule"],
                    "mission_transition.parameters.decision_capsule",
                ),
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
                {"session_id", "expected_session_revision"},
                "mission_transition.parameters",
            )
            result = activate_planned_session(
                before_mission,
                _string(values["session_id"], "mission_transition.parameters.session_id"),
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
        _exact(
            previous,
            _SESSION_KEYS,
            "previous_session",
        )
        _validate_context_session(successor_context, successor, "successor")
        if previous_is_v3 != ("topology" in successor):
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
