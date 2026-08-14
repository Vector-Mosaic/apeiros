"""Pure, proof-neutral research-control projection for the inactive workspace.

The module consumes one already-pinned, digest-bound source snapshot and
derives the control facts shared later by dispatch, operator presentation, and
recovery.  It owns no writer, queue, scheduler, launch adapter, Strategy
decision, or mathematical verdict.  Decision bundles are derived by grouping
current unresolved requirements by their settled Session; no bundle identity
or mutable resolution state is persisted here.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .evidence_store import (
    ResolutionRequirementSatisfactionScope,
    ResolutionRequirementScope,
)
from .json_support import canonical_json_bytes
from .research_model import OperationFailure, OperationResult, deep_freeze, deep_thaw
from .research_semantics import (
    SessionFunction,
    SessionTopology,
    clears_requirement,
)


RESEARCH_CONTROL_SOURCE_SCHEMA_VERSION = 2
RESEARCH_CONTROL_PROJECTION_SCHEMA_VERSION = 2
CARD11_RESEARCH_CONTROL_SOURCE_SCHEMA_VERSION = 2
CARD11_RESEARCH_CONTROL_PROJECTION_SCHEMA_VERSION = 2

_SOURCE_KEYS = {
    "schema_version",
    "kind",
    "authority_class",
    "mathematical_effect",
    "project_id",
    "project_commit",
    "root_digest",
    "canonical_authority_digest",
    "mission",
    "strategies",
    "contexts",
    "sessions",
    "settlements",
    "resolution_requirements",
    "satisfaction_uses",
    "holds",
    "reservations",
    "a1_intakes",
    "launch_control",
}
_MISSION_SOURCE_KEYS = _SOURCE_KEYS | {"admission_a1_routes"}
_CARD11_SOURCE_KEYS = _SOURCE_KEYS | {
    "coordination_owner",
    "operating_mode",
    "workspace_lifecycle",
    "campaign_observation_sha256",
    "administrative_closure_sha256",
    "program_portfolio_source",
}
_PROGRAM_PORTFOLIO_SOURCE_KEYS = {
    "program_id",
    "program_kind",
    "first_dependency_gap_ref",
    "active_target_ref",
    "proof_status",
    "source_sha256",
}
_MISSION_KEYS = {
    "mission_id",
    "lifecycle",
    "effective",
    "unresolved_decision_bundle_ceiling",
}
_STRATEGY_KEYS = {
    "strategy_id",
    "mission_id",
    "branch_id",
    "lifecycle",
    "is_current",
    "attention_state",
    "selected_action",
    "rationale",
    "ready_unit",
    "no_unit_reason",
}
_READY_UNIT_KEYS = {
    "ready_unit_ref",
    "digest_sha256",
    "session_function",
    "bound_requirement_id",
}
_CONTEXT_KEYS = {
    "context_id",
    "session_id",
    "topology",
    "bound_heads",
    "current_heads",
    "invalidation_keys",
}
_SESSION_KEYS = {
    "session_id",
    "mission_id",
    "context_id",
    "topology",
    "session_function",
    "branch_id",
    "strategy_id",
    "ready_unit_digest",
    "bound_requirement_id",
    "input_references",
    "lifecycle",
}
_SETTLEMENT_KEYS = {"settlement_id", "session_id"}
_REQUIREMENT_KEYS = {
    "requirement_id",
    "session_id",
    "requirement_kind",
    "source_evidence_ref",
    "target_evidence_ref",
    "authored_trigger_basis",
    "subject_scope",
}
_SATISFACTION_KEYS = {
    "satisfaction_id",
    "requirement_id",
    "consumer_evidence_ref",
    "target_evidence_ref",
    "satisfaction_scope",
}
_HOLD_KEYS = {"hold_id", "mission_id", "session_id", "status", "reason"}
_RESERVATION_KEYS = {
    "reservation_id",
    "session_id",
    "resource_kind",
    "amount",
    "status",
}
_A1_INTAKE_KEYS = {"intake_id", "evidence_commit_sha256", "expected_hold_id"}
_LAUNCH_CONTROL_KEYS = {
    "adapter_state",
    "recovery_mode",
    "explicit_resume_authorized",
}
_ADMISSION_A1_ROUTE_KEYS = {
    "candidate_input",
    "candidate_digest",
    "hold_id",
    "a1_binding_sha256",
    "case_id",
    "case_input",
    "declared_review_roles",
    "review_inputs",
}
_ADMISSION_REVIEW_INPUT_KEYS = {"review_id", "review_role", "input_reference"}
_ORDINARY_INPUT_KEYS = {"kind", "identity", "revision"}
_EVIDENCE_INPUT_KEYS = {
    "kind",
    "identity",
    "revision",
    "digest_sha256",
    "closure_id",
    "closure_digest",
    "blob_sha256",
    "blob_byte_length",
}

_SESSION_LIFECYCLES = {"planned", "active", "held", "closed"}
_STRATEGY_LIFECYCLES = {"planned", "active", "dormant", "closed"}
_STRATEGY_ATTENTION_STATES = {
    "active",
    "ready_unallocated",
    "dormant",
    "superseded",
}
_MISSION_LIFECYCLES = {"planned", "active", "held", "closed"}
_HOLD_STATUSES = {"active", "released"}
_RESERVATION_STATUSES = {"reserved", "held", "settled", "released"}
_ADAPTER_STATES = {"inactive", "shadow", "active"}


def _validate_ordinary_input_reference(
    value: Any,
    location: str,
    *,
    required_kind: str | None = None,
) -> Mapping[str, Any]:
    reference = _mapping(value, location)
    _exact(reference, _ORDINARY_INPUT_KEYS, location)
    kind = _string(reference["kind"], f"{location}.kind")
    if kind not in {"program", "branch", "candidate"} or (
        required_kind is not None and kind != required_kind
    ):
        raise _error(
            "research_control_source_invalid",
            f"{location}.kind",
            "is not the required ordinary input kind",
        )
    _string(reference["identity"], f"{location}.identity")
    revision = reference["revision"]
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise _error(
            "research_control_source_invalid",
            f"{location}.revision",
            "must be a positive integer",
        )
    return reference


def _validate_evidence_input_reference(
    value: Any,
    location: str,
) -> Mapping[str, Any]:
    reference = _mapping(value, location)
    _exact(reference, _EVIDENCE_INPUT_KEYS, location)
    if reference["kind"] != "evidence":
        raise _error(
            "research_control_source_invalid",
            f"{location}.kind",
            "must be evidence",
        )
    _string(reference["identity"], f"{location}.identity")
    revision = reference["revision"]
    byte_length = reference["blob_byte_length"]
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise _error(
            "research_control_source_invalid",
            f"{location}.revision",
            "must be a positive integer",
        )
    if (
        isinstance(byte_length, bool)
        or not isinstance(byte_length, int)
        or byte_length < 0
    ):
        raise _error(
            "research_control_source_invalid",
            f"{location}.blob_byte_length",
            "must be a nonnegative integer",
        )
    for key in (
        "digest_sha256",
        "closure_digest",
        "blob_sha256",
    ):
        _sha(reference[key], f"{location}.{key}")
    _string(reference["closure_id"], f"{location}.closure_id")
    return reference


def _admission_a1_session_exempt_hold(
    session: Mapping[str, Any],
    routes: Sequence[Mapping[str, Any]],
) -> str | None:
    """Return the sole exact A1 hold this Admission Session may work under."""

    if session.get("topology") != SessionTopology.MISSION_SUPPORT.value:
        return None
    function = session.get("session_function")
    inputs = [deep_thaw(item) for item in session.get("input_references", ())]
    matches: list[str] = []
    for route in routes:
        expected: list[Mapping[str, Any]] | None = None
        if function == SessionFunction.ADMISSION_CASE.value:
            if route["case_id"] is None:
                expected = [deep_thaw(route["candidate_input"])]
        elif function == SessionFunction.ADMISSION_REVIEW.value:
            if route["case_input"] is not None:
                expected = [deep_thaw(route["case_input"])]
        elif function == SessionFunction.ADMISSION_DECISION.value:
            roles = tuple(route["declared_review_roles"])
            reviews = tuple(route["review_inputs"])
            if (
                route["case_input"] is not None
                and tuple(item["review_role"] for item in reviews) == roles
            ):
                expected = [deep_thaw(route["case_input"])] + [
                    deep_thaw(item["input_reference"]) for item in reviews
                ]
                expected.sort(
                    key=lambda item: (
                        str(item["kind"]),
                        str(item["identity"]),
                        int(item["revision"]),
                    )
                )
        if expected is not None and canonical_json_bytes(inputs) == canonical_json_bytes(
            expected
        ):
            matches.append(str(route["hold_id"]))
    return matches[0] if len(matches) == 1 else None


class _ResearchControlError(ValueError):
    def __init__(self, code: str, location: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.location = location
        self.message = message


@dataclass(frozen=True, slots=True)
class ResearchControlSourceSnapshot:
    """One immutable source capture issued from a single pinned read."""

    document: Mapping[str, Any]
    digest_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        expected = _sha256(canonical_json_bytes(self.document))
        if self.digest_sha256 != expected:
            raise ValueError("research-control source snapshot digest is stale")


@dataclass(frozen=True, slots=True)
class ResearchControlProjection:
    """Immutable control readback derived from one exact source snapshot."""

    source_snapshot_sha256: str
    project_id: str
    payload: Mapping[str, Any]
    digest_sha256: str
    mathematical_effect: str = "none"

    def __post_init__(self) -> None:
        object.__setattr__(self, "payload", deep_freeze(self.payload))
        if self.mathematical_effect != "none":
            raise ValueError("research-control projection is mathematically inert")
        expected = _sha256(canonical_json_bytes(self.to_mapping(include_digest=False)))
        if self.digest_sha256 != expected:
            raise ValueError("research-control projection digest is stale")

    def to_mapping(self, *, include_digest: bool = True) -> dict[str, Any]:
        schema_version = (
            CARD11_RESEARCH_CONTROL_PROJECTION_SCHEMA_VERSION
            if self.payload.get("coordination_owner") == "campaign_v4"
            else RESEARCH_CONTROL_PROJECTION_SCHEMA_VERSION
        )
        value = {
            "schema_version": schema_version,
            "kind": "research_control_projection",
            "source_snapshot_sha256": self.source_snapshot_sha256,
            "project_id": self.project_id,
            "payload": deep_thaw(self.payload),
            "mathematical_effect": self.mathematical_effect,
        }
        if include_digest:
            value["digest_sha256"] = self.digest_sha256
        return value


def bind_research_control_source_snapshot(
    document: Mapping[str, Any], *, expected_digest_sha256: str
) -> OperationResult[ResearchControlSourceSnapshot]:
    """Validate and bind a normalized pinned-source mapping to its digest."""

    try:
        source = _mapping(document, "research_control_source")
        _validate_source(source)
        _sha(expected_digest_sha256, "research_control_source.expected_digest_sha256")
        actual = _sha256(canonical_json_bytes(source))
        if actual != expected_digest_sha256:
            raise _error(
                "research_control_source_stale",
                "research_control_source.expected_digest_sha256",
                "does not match the exact source mapping",
            )
        snapshot = ResearchControlSourceSnapshot(source, actual)
    except _ResearchControlError as exc:
        return _failure(exc)
    return OperationResult(
        value=snapshot,
        metrics={"source_records": _source_record_count(snapshot.document)},
    )


def derive_research_control(
    snapshot: ResearchControlSourceSnapshot,
) -> OperationResult[ResearchControlProjection]:
    """Derive the one shared, side-effect-free research-control projection."""

    try:
        if type(snapshot) is not ResearchControlSourceSnapshot:
            raise _error(
                "research_control_source_invalid",
                "research_control_source",
                "requires an exact ResearchControlSourceSnapshot",
            )
        source = _mapping(snapshot.document, "research_control_source")
        _validate_source(source)
        if _sha256(canonical_json_bytes(source)) != snapshot.digest_sha256:
            raise _error(
                "research_control_source_stale",
                "research_control_source",
                "snapshot digest no longer matches its source",
            )
        payload = _derive_payload(source)
        projection_schema_version = (
            CARD11_RESEARCH_CONTROL_PROJECTION_SCHEMA_VERSION
            if source.get("coordination_owner") == "campaign_v4"
            else RESEARCH_CONTROL_PROJECTION_SCHEMA_VERSION
        )
        material = {
            "schema_version": projection_schema_version,
            "kind": "research_control_projection",
            "source_snapshot_sha256": snapshot.digest_sha256,
            "project_id": source["project_id"],
            "payload": payload,
            "mathematical_effect": "none",
        }
        projection = ResearchControlProjection(
            source_snapshot_sha256=snapshot.digest_sha256,
            project_id=source["project_id"],
            payload=payload,
            digest_sha256=_sha256(canonical_json_bytes(material)),
        )
    except _ResearchControlError as exc:
        return _failure(exc)
    metrics = {
        "unresolved_bundle_occupancy": (
            0
            if payload["mission"] is None
            else payload["mission"]["unresolved_decision_bundle_occupancy"]
        ),
        "selected_ready_units": len(payload["selected_ready_units"]),
        "launch_eligible_sessions": sum(
            item["launch_eligible"] for item in payload["session_eligibility"]
        ),
        "ambiguity": payload["ambiguity"]["present"],
    }
    if payload.get("coordination_owner") == "campaign_v4":
        metrics["strategy_record_count"] = payload["strategy_record_count"]
    return OperationResult(value=projection, metrics=metrics)


def _derive_payload(source: Mapping[str, Any]) -> dict[str, Any]:
    if source.get("coordination_owner") == "campaign_v4":
        return _derive_card11_campaign_payload(source)
    return _derive_mission_payload(source)


def _derive_card11_campaign_payload(source: Mapping[str, Any]) -> dict[str, Any]:
    program_source = source["program_portfolio_source"]
    portfolio_body = {
        "source_class": "canonical_read_only",
        "programs": [
            {
                "program_id": program_source["program_id"],
                "program_kind": program_source["program_kind"],
                "first_dependency_gap_ref": program_source[
                    "first_dependency_gap_ref"
                ],
                "active_target_ref": program_source["active_target_ref"],
                "proof_status": program_source["proof_status"],
                "source_sha256": program_source["source_sha256"],
            }
        ],
        "active_target_ref": program_source["active_target_ref"],
        "strategy_record_count": 0,
        "workspace_strategy_records_included": False,
    }
    program_portfolio = {
        **portfolio_body,
        "digest_sha256": _sha256(canonical_json_bytes(portfolio_body)),
    }
    zero_launch_reasons = sorted(
        {
            "adapter_not_active",
            "campaign_v4_coordination_only",
            "mission_absent_by_design",
            "no_launch_eligible_session",
            "pre_cutover_observer_mode",
            *(
                {"writer_quiesced"}
                if source["workspace_lifecycle"] == "quiesced"
                else set()
            ),
            *(
                {"recovery_resume_required", "workspace_blocked_read_only"}
                if source["workspace_lifecycle"] == "blocked_read_only"
                else set()
            ),
        }
    )
    return {
        "source_binding": {
            "project_commit": source["project_commit"],
            "root_digest": source["root_digest"],
            "canonical_authority_digest": source["canonical_authority_digest"],
            "campaign_observation_sha256": source[
                "campaign_observation_sha256"
            ],
            "administrative_closure_sha256": source[
                "administrative_closure_sha256"
            ],
            "operating_mode": source["operating_mode"],
            "workspace_lifecycle": source["workspace_lifecycle"],
        },
        "coordination_owner": "campaign_v4",
        "mission": None,
        "program_portfolio": program_portfolio,
        "collision_horizon": {
            "records": [],
            "record_count": 0,
            "stored": False,
        },
        "decision_bundle_view": {
            "records": [],
            "record_count": 0,
            "stored": False,
        },
        "strategy_record_count": 0,
        "strategies": [],
        "selected_ready_units": [],
        "context_freshness": [],
        "unresolved_decision_bundles": [],
        "debt_clearing_eligibility": [],
        "session_eligibility": [],
        "holds": [],
        "reservations": {"records": [], "open_totals": {}},
        "a1_intake_incomplete": {"present": False, "intake_ids": []},
        "ambiguity": {"present": False, "reasons": []},
        "zero_launch_reasons": zero_launch_reasons,
    }


def _derive_mission_payload(source: Mapping[str, Any]) -> dict[str, Any]:
    mission = source["mission"]
    mission_id = mission["mission_id"]
    sessions = sorted(source["sessions"], key=lambda item: item["session_id"])
    session_by_id = {item["session_id"]: item for item in sessions}
    settlements = sorted(source["settlements"], key=lambda item: item["settlement_id"])
    settled_session_ids = {
        item["session_id"]
        for item in settlements
        if item["session_id"] in session_by_id
    }
    settlement_counts: dict[str, int] = {}
    for settlement in settlements:
        settlement_counts[settlement["session_id"]] = (
            settlement_counts.get(settlement["session_id"], 0) + 1
        )

    requirements = sorted(
        source["resolution_requirements"], key=lambda item: item["requirement_id"]
    )
    requirement_by_id = {item["requirement_id"]: item for item in requirements}
    satisfied_ids = {
        item["requirement_id"] for item in source["satisfaction_uses"]
    }
    unresolved = [
        item
        for item in requirements
        if item["requirement_id"] not in satisfied_ids
        and item["session_id"] in settled_session_ids
    ]
    unresolved_by_session: dict[str, list[Mapping[str, Any]]] = {}
    for requirement in unresolved:
        unresolved_by_session.setdefault(requirement["session_id"], []).append(
            requirement
        )

    ambiguity_reasons: set[str] = set()
    for session_id, count in settlement_counts.items():
        if count > 1:
            ambiguity_reasons.add(f"multiple_settlements:{session_id}")
        if session_id not in session_by_id:
            ambiguity_reasons.add(f"settlement_session_missing:{session_id}")
    for requirement in requirements:
        if requirement["session_id"] not in settled_session_ids:
            ambiguity_reasons.add(
                f"requirement_without_settlement:{requirement['requirement_id']}"
            )
    for use in source["satisfaction_uses"]:
        if use["requirement_id"] not in requirement_by_id:
            ambiguity_reasons.add(
                f"satisfaction_requirement_missing:{use['satisfaction_id']}"
            )

    contexts, context_status_by_id = _derive_context_freshness(
        source["contexts"], session_by_id, ambiguity_reasons
    )
    bundles = _derive_bundles(unresolved_by_session)
    occupancy = len(bundles)
    ceiling = mission["unresolved_decision_bundle_ceiling"]
    saturated = occupancy >= ceiling

    strategies, selected_ready_units = _derive_strategy_state(
        source["strategies"],
        mission_id=mission_id,
        mission_actionable=mission["lifecycle"] == "active" and mission["effective"],
        saturated=saturated,
        requirement_by_id=requirement_by_id,
        satisfied_ids=satisfied_ids,
        ambiguity_reasons=ambiguity_reasons,
    )

    relevant_holds = _relevant_holds(source["holds"], mission_id, session_by_id)
    persisted_hold_ids = {item["hold_id"] for item in relevant_holds}
    active_hold_ids = {
        item["hold_id"] for item in relevant_holds if item["status"] == "active"
    }
    incomplete_a1 = sorted(
        item["intake_id"]
        for item in source["a1_intakes"]
        if item["expected_hold_id"] not in persisted_hold_ids
    )
    launch_control = source["launch_control"]
    mission_actionable = mission["lifecycle"] == "active" and mission["effective"]
    global_activation_reasons: list[str] = []
    if not mission_actionable:
        global_activation_reasons.append("mission_not_effective_active")
    if active_hold_ids:
        global_activation_reasons.append("active_hold")
    if incomplete_a1:
        global_activation_reasons.append("a1_intake_incomplete")
    global_launch_reasons = list(global_activation_reasons)
    if launch_control["adapter_state"] != "active":
        global_launch_reasons.append("adapter_not_active")
    if launch_control["recovery_mode"] and not launch_control["explicit_resume_authorized"]:
        global_launch_reasons.append("recovery_resume_required")

    session_eligibility = _derive_session_eligibility(
        sessions,
        strategies=source["strategies"],
        context_status_by_id=context_status_by_id,
        saturated=saturated,
        requirement_by_id=requirement_by_id,
        satisfied_ids=satisfied_ids,
        global_activation_reasons=global_activation_reasons,
        global_launch_reasons=global_launch_reasons,
        ambiguity_reasons=ambiguity_reasons,
        active_hold_ids=active_hold_ids,
        admission_a1_routes=source["admission_a1_routes"],
    )
    if ambiguity_reasons:
        global_launch_reasons.append("research_control_ambiguity")
        for item in session_eligibility:
            if item["activation_eligible"]:
                item["activation_eligible"] = False
                item["activation_ineligibility_reasons"] = sorted(
                    set(
                        item["activation_ineligibility_reasons"]
                        + ["research_control_ambiguity"]
                    )
                )
            if item["launch_eligible"]:
                item["launch_eligible"] = False
                item["launch_ineligibility_reasons"] = sorted(
                    set(
                        item["launch_ineligibility_reasons"]
                        + ["research_control_ambiguity"]
                    )
                )
                item["ineligibility_reasons"] = item[
                    "launch_ineligibility_reasons"
                ]

    launch_eligible = [item for item in session_eligibility if item["launch_eligible"]]
    zero_launch_reasons: list[str] = []
    if not launch_eligible:
        zero_launch_reasons = sorted(set(global_launch_reasons))
        if saturated and any(
            item["lifecycle"] == "planned" and item["bound_requirement_id"] is None
            for item in sessions
        ):
            zero_launch_reasons.append("broad_generation_backpressure")
        zero_launch_reasons.append("no_launch_eligible_session")
        zero_launch_reasons = sorted(set(zero_launch_reasons))

    reservations = _derive_reservations(source["reservations"], session_by_id, mission_id)
    payload = {
        "source_binding": {
            "project_commit": source["project_commit"],
            "root_digest": source["root_digest"],
            "canonical_authority_digest": source["canonical_authority_digest"],
        },
        "mission": {
            "mission_id": mission_id,
            "lifecycle": mission["lifecycle"],
            "effective": mission["effective"],
            "unresolved_decision_bundle_occupancy": occupancy,
            "unresolved_decision_bundle_ceiling": ceiling,
            "ceiling_saturated": saturated,
            "broad_generation_allowed": not saturated,
        },
        "strategies": strategies,
        "selected_ready_units": selected_ready_units,
        "context_freshness": contexts,
        "unresolved_decision_bundles": bundles,
        "debt_clearing_eligibility": [
            {
                "requirement_id": item["requirement_id"],
                "requirement_kind": item["requirement_kind"],
                "eligible_session_functions": sorted(
                    function.value
                    for function in SessionFunction
                    if clears_requirement(item["requirement_kind"], function)
                ),
            }
            for item in unresolved
        ],
        "session_eligibility": session_eligibility,
        "holds": relevant_holds,
        "reservations": reservations,
        "a1_intake_incomplete": {
            "present": bool(incomplete_a1),
            "intake_ids": incomplete_a1,
        },
        "ambiguity": {
            "present": bool(ambiguity_reasons),
            "reasons": sorted(ambiguity_reasons),
        },
        "zero_launch_reasons": zero_launch_reasons,
    }
    return payload


def _derive_bundles(
    unresolved_by_session: Mapping[str, Sequence[Mapping[str, Any]]],
) -> list[dict[str, Any]]:
    bundles: list[dict[str, Any]] = []
    for session_id in sorted(unresolved_by_session):
        requirements = sorted(
            unresolved_by_session[session_id], key=lambda item: item["requirement_id"]
        )
        bundles.append(
            {
                "settled_session_id": session_id,
                "requirement_ids": [item["requirement_id"] for item in requirements],
                "requirement_kinds": sorted(
                    {item["requirement_kind"] for item in requirements}
                ),
            }
        )
    return bundles


def _derive_context_freshness(
    contexts: Sequence[Mapping[str, Any]],
    session_by_id: Mapping[str, Mapping[str, Any]],
    ambiguity_reasons: set[str],
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    results: list[dict[str, Any]] = []
    status_by_id: dict[str, str] = {}
    for context in sorted(contexts, key=lambda item: item["context_id"]):
        reasons: list[str] = []
        missing = False
        stale = False
        for key in context["invalidation_keys"]:
            if key not in context["bound_heads"] or key not in context["current_heads"]:
                reasons.append(f"missing_head:{key}")
                missing = True
            elif context["bound_heads"][key] != context["current_heads"][key]:
                reasons.append(f"head_advanced:{key}")
                stale = True
        session = session_by_id.get(context["session_id"])
        if session is None:
            reasons.append("session_missing")
            missing = True
        elif session["context_id"] != context["context_id"]:
            reasons.append("session_context_mismatch")
            missing = True
        elif session["topology"] != context["topology"]:
            reasons.append("topology_mismatch")
            missing = True
        status = "ambiguous" if missing else "stale" if stale else "fresh"
        if status == "ambiguous":
            ambiguity_reasons.add(f"context_ambiguous:{context['context_id']}")
        status_by_id[context["context_id"]] = status
        results.append(
            {
                "context_id": context["context_id"],
                "session_id": context["session_id"],
                "topology": context["topology"],
                "status": status,
                "reasons": sorted(reasons),
            }
        )
    return results, status_by_id


def _derive_strategy_state(
    strategies: Sequence[Mapping[str, Any]],
    *,
    mission_id: str,
    mission_actionable: bool,
    saturated: bool,
    requirement_by_id: Mapping[str, Mapping[str, Any]],
    satisfied_ids: set[str],
    ambiguity_reasons: set[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    current_by_branch: dict[str, list[Mapping[str, Any]]] = {}
    for strategy in strategies:
        if strategy["mission_id"] != mission_id:
            continue
        if strategy["is_current"]:
            current_by_branch.setdefault(strategy["branch_id"], []).append(strategy)
    for branch_id, current in current_by_branch.items():
        if len(current) > 1:
            ambiguity_reasons.add(f"multiple_current_strategies:{branch_id}")

    results: list[dict[str, Any]] = []
    selected: list[dict[str, Any]] = []
    for strategy in sorted(strategies, key=lambda item: item["strategy_id"]):
        ready = strategy["ready_unit"]
        ready_payload = None
        if ready is not None:
            requirement_id = ready["bound_requirement_id"]
            requirement = requirement_by_id.get(requirement_id) if requirement_id else None
            debt_eligible = bool(
                requirement
                and requirement_id not in satisfied_ids
                and clears_requirement(
                    requirement["requirement_kind"], ready["session_function"]
                )
            )
            reasons: list[str] = []
            if not mission_actionable:
                reasons.append("mission_not_effective_active")
            if not strategy["is_current"] or strategy["lifecycle"] != "active":
                reasons.append("strategy_not_current_active")
            if strategy["attention_state"] != "active":
                reasons.append(
                    f"strategy_attention_{strategy['attention_state']}"
                )
            if requirement_id is not None and requirement is None:
                reasons.append("bound_requirement_missing")
            elif requirement_id in satisfied_ids:
                reasons.append("bound_requirement_satisfied")
            elif requirement is not None and not debt_eligible:
                reasons.append("requirement_function_mismatch")
            if saturated and not debt_eligible:
                reasons.append("decision_bundle_ceiling_saturated")
            ready_payload = {
                "ready_unit_ref": ready["ready_unit_ref"],
                "digest_sha256": ready["digest_sha256"],
                "session_function": ready["session_function"],
                "bound_requirement_id": requirement_id,
                "debt_clearing_eligible": debt_eligible,
                "selection_eligible": not reasons,
                "ineligibility_reasons": sorted(reasons),
            }
            if strategy["is_current"]:
                selected.append(
                    {
                        "strategy_id": strategy["strategy_id"],
                        "branch_id": strategy["branch_id"],
                        "selected_action": strategy["selected_action"],
                        "rationale": strategy["rationale"],
                        **ready_payload,
                    }
                )
        results.append(
            {
                "strategy_id": strategy["strategy_id"],
                "branch_id": strategy["branch_id"],
                "lifecycle": strategy["lifecycle"],
                "is_current": strategy["is_current"],
                "attention_state": strategy["attention_state"],
                "selected_action": strategy["selected_action"],
                "rationale": strategy["rationale"],
                "ready_unit": ready_payload,
                "no_unit_reason": strategy["no_unit_reason"],
            }
        )
    return results, selected


def _derive_session_eligibility(
    sessions: Sequence[Mapping[str, Any]],
    *,
    strategies: Sequence[Mapping[str, Any]],
    context_status_by_id: Mapping[str, str],
    saturated: bool,
    requirement_by_id: Mapping[str, Mapping[str, Any]],
    satisfied_ids: set[str],
    global_activation_reasons: Sequence[str],
    global_launch_reasons: Sequence[str],
    ambiguity_reasons: set[str],
    active_hold_ids: set[str],
    admission_a1_routes: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    strategy_by_id = {item["strategy_id"]: item for item in strategies}
    results: list[dict[str, Any]] = []
    for session in sessions:
        reasons: list[str] = []
        requirement_id = session["bound_requirement_id"]
        requirement = requirement_by_id.get(requirement_id) if requirement_id else None
        debt_eligible = bool(
            requirement
            and requirement_id not in satisfied_ids
            and clears_requirement(
                requirement["requirement_kind"], session["session_function"]
            )
        )
        context_status = context_status_by_id.get(session["context_id"])
        if context_status is None:
            reasons.append("context_missing")
            ambiguity_reasons.add(f"session_context_missing:{session['session_id']}")
        elif context_status != "fresh":
            reasons.append(f"context_{context_status}")
        if requirement_id is not None and requirement is None:
            reasons.append("bound_requirement_missing")
        elif requirement_id in satisfied_ids:
            reasons.append("bound_requirement_satisfied")
        elif requirement is not None and not debt_eligible:
            reasons.append("requirement_function_mismatch")
        if saturated and not debt_eligible:
            reasons.append("decision_bundle_ceiling_saturated")
        if session["topology"] == SessionTopology.BRANCH_WORK.value:
            strategy = strategy_by_id.get(session["strategy_id"])
            if strategy is None:
                reasons.append("strategy_missing")
                ambiguity_reasons.add(f"session_strategy_missing:{session['session_id']}")
            else:
                ready = strategy["ready_unit"]
                if (
                    not strategy["is_current"]
                    or strategy["lifecycle"] != "active"
                    or strategy["attention_state"] != "active"
                    or ready is None
                    or ready["digest_sha256"] != session["ready_unit_digest"]
                ):
                    reasons.append("strategy_ready_binding_stale")
        substantive_reasons = sorted(set(reasons))
        exempt_hold_id = _admission_a1_session_exempt_hold(
            session,
            admission_a1_routes,
        )
        effective_global_activation_reasons = list(global_activation_reasons)
        effective_global_launch_reasons = list(global_launch_reasons)
        if (
            exempt_hold_id is not None
            and active_hold_ids == {exempt_hold_id}
        ):
            effective_global_activation_reasons = [
                reason
                for reason in effective_global_activation_reasons
                if reason != "active_hold"
            ]
            effective_global_launch_reasons = [
                reason
                for reason in effective_global_launch_reasons
                if reason != "active_hold"
            ]
        activation_reasons = sorted(
            set(
                substantive_reasons
                + effective_global_activation_reasons
                + (
                    []
                    if session["lifecycle"] == "planned"
                    else ["session_not_planned"]
                )
            )
        )
        launch_reasons = sorted(
            set(
                substantive_reasons
                + effective_global_launch_reasons
                + (
                    []
                    if session["lifecycle"] == "active"
                    else ["session_not_active"]
                )
            )
        )
        results.append(
            {
                "session_id": session["session_id"],
                "topology": session["topology"],
                "session_function": session["session_function"],
                "lifecycle": session["lifecycle"],
                "bound_requirement_id": requirement_id,
                "debt_clearing_eligible": debt_eligible,
                "admission_a1_exception_eligible": (
                    exempt_hold_id is not None
                    and active_hold_ids == {exempt_hold_id}
                ),
                "selection_eligible": not substantive_reasons,
                "activation_eligible": not activation_reasons,
                "launch_eligible": not launch_reasons,
                "activation_ineligibility_reasons": activation_reasons,
                "launch_ineligibility_reasons": launch_reasons,
                "ineligibility_reasons": launch_reasons,
            }
        )
    return results


def _relevant_holds(
    holds: Sequence[Mapping[str, Any]],
    mission_id: str,
    session_by_id: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    relevant = []
    for hold in holds:
        session = session_by_id.get(hold["session_id"]) if hold["session_id"] else None
        if hold["mission_id"] == mission_id or (
            session is not None and session["mission_id"] == mission_id
        ):
            relevant.append(dict(hold))
    return sorted(relevant, key=lambda item: item["hold_id"])


def _derive_reservations(
    reservations: Sequence[Mapping[str, Any]],
    session_by_id: Mapping[str, Mapping[str, Any]],
    mission_id: str,
) -> dict[str, Any]:
    relevant = []
    totals: dict[str, float] = {}
    for reservation in reservations:
        session = session_by_id.get(reservation["session_id"])
        if session is None or session["mission_id"] != mission_id:
            continue
        item = dict(reservation)
        relevant.append(item)
        if reservation["status"] != "released":
            key = reservation["resource_kind"]
            totals[key] = totals.get(key, 0.0) + float(reservation["amount"])
    return {
        "records": sorted(relevant, key=lambda item: item["reservation_id"]),
        "open_totals": {
            key: totals[key] for key in sorted(totals)
        },
    }


def _validate_source(source: Mapping[str, Any]) -> None:
    if source.get("coordination_owner") == "campaign_v4":
        _validate_card11_campaign_source(source)
        return
    _validate_mission_source(source)


def _validate_mission_source(source: Mapping[str, Any]) -> None:
    _exact(source, _MISSION_SOURCE_KEYS, "research_control_source")
    if (
        source["schema_version"] != RESEARCH_CONTROL_SOURCE_SCHEMA_VERSION
        or source["kind"] != "research_control_source_snapshot"
        or source["authority_class"] != "non_authoritative"
        or source["mathematical_effect"] != "none"
    ):
        raise _error(
            "research_control_source_invalid",
            "research_control_source",
            "unsupported schema, kind, authority class, or mathematical effect",
        )
    _string(source["project_id"], "research_control_source.project_id")
    _nonnegative_int(source["project_commit"], "research_control_source.project_commit")
    _sha(source["root_digest"], "research_control_source.root_digest")
    _sha(
        source["canonical_authority_digest"],
        "research_control_source.canonical_authority_digest",
    )
    routes = _records(
        source["admission_a1_routes"],
        location="research_control_source.admission_a1_routes",
        keys=_ADMISSION_A1_ROUTE_KEYS,
        identity_key="candidate_digest",
    )
    for index, route in enumerate(routes):
        location = f"research_control_source.admission_a1_routes[{index}]"
        _validate_ordinary_input_reference(
            route["candidate_input"],
            f"{location}.candidate_input",
            required_kind="candidate",
        )
        _sha(route["candidate_digest"], f"{location}.candidate_digest")
        _string(route["hold_id"], f"{location}.hold_id")
        _sha(route["a1_binding_sha256"], f"{location}.a1_binding_sha256")
        _optional_string(route["case_id"], f"{location}.case_id")
        case_input = route["case_input"]
        if case_input is not None:
            _validate_evidence_input_reference(
                case_input,
                f"{location}.case_input",
            )
        roles = _string_sequence(
            route["declared_review_roles"],
            f"{location}.declared_review_roles",
        )
        review_inputs = _records(
            route["review_inputs"],
            location=f"{location}.review_inputs",
            keys=_ADMISSION_REVIEW_INPUT_KEYS,
            identity_key="review_id",
        )
        review_roles: list[str] = []
        for review_index, review in enumerate(review_inputs):
            review_location = f"{location}.review_inputs[{review_index}]"
            _string(review["review_id"], f"{review_location}.review_id")
            review_roles.append(
                _string(review["review_role"], f"{review_location}.review_role")
            )
            _validate_evidence_input_reference(
                review["input_reference"],
                f"{review_location}.input_reference",
            )
        if (
            (route["case_id"] is None) != (case_input is None)
            or (route["case_id"] is None and (roles or review_inputs))
            or len(review_roles) != len(set(review_roles))
            or any(role not in set(roles) for role in review_roles)
            or tuple(review_roles)
            != tuple(role for role in roles if role in set(review_roles))
        ):
            raise _error(
                "research_control_source_invalid",
                location,
                "Admission A1 route Case and Review state is not exact",
            )

    mission = _mapping(source["mission"], "research_control_source.mission")
    _exact(mission, _MISSION_KEYS, "research_control_source.mission")
    _string(mission["mission_id"], "research_control_source.mission.mission_id")
    if mission["lifecycle"] not in _MISSION_LIFECYCLES:
        raise _error("research_control_source_invalid", "research_control_source.mission.lifecycle", "unsupported lifecycle")
    _boolean(mission["effective"], "research_control_source.mission.effective")
    ceiling = _nonnegative_int(
        mission["unresolved_decision_bundle_ceiling"],
        "research_control_source.mission.unresolved_decision_bundle_ceiling",
    )
    if ceiling == 0:
        raise _error(
            "research_control_source_invalid",
            "research_control_source.mission.unresolved_decision_bundle_ceiling",
            "must be positive",
        )

    strategies = _records(
        source["strategies"],
        location="research_control_source.strategies",
        keys=_STRATEGY_KEYS,
        identity_key="strategy_id",
    )
    for index, strategy in enumerate(strategies):
        location = f"research_control_source.strategies[{index}]"
        for key in ("strategy_id", "mission_id", "branch_id", "selected_action", "rationale"):
            _string(strategy[key], f"{location}.{key}")
        if strategy["mission_id"] != mission["mission_id"]:
            raise _error(
                "research_control_source_invalid",
                f"{location}.mission_id",
                "must bind the projected Mission",
            )
        if strategy["lifecycle"] not in _STRATEGY_LIFECYCLES:
            raise _error("research_control_source_invalid", f"{location}.lifecycle", "unsupported lifecycle")
        _boolean(strategy["is_current"], f"{location}.is_current")
        if strategy["attention_state"] not in _STRATEGY_ATTENTION_STATES:
            raise _error(
                "research_control_source_invalid",
                f"{location}.attention_state",
                "unsupported attention state",
            )
        if strategy["attention_state"] in {"active", "ready_unallocated"}:
            attention_lifecycle_invalid = strategy["lifecycle"] != "active"
        elif strategy["attention_state"] == "dormant":
            attention_lifecycle_invalid = strategy["lifecycle"] != "dormant"
        else:
            attention_lifecycle_invalid = strategy["lifecycle"] != "closed"
        if attention_lifecycle_invalid:
            raise _error(
                "research_control_source_invalid",
                location,
                "Strategy attention state and lifecycle disagree",
            )
        ready = strategy["ready_unit"]
        no_unit = strategy["no_unit_reason"]
        if (ready is None) == (no_unit is None):
            raise _error(
                "research_control_source_invalid",
                location,
                "ready_unit and no_unit_reason must be exclusive",
            )
        if ready is not None:
            ready = _mapping(ready, f"{location}.ready_unit")
            _exact(ready, _READY_UNIT_KEYS, f"{location}.ready_unit")
            _string(ready["ready_unit_ref"], f"{location}.ready_unit.ready_unit_ref")
            _sha(ready["digest_sha256"], f"{location}.ready_unit.digest_sha256")
            _enum(SessionFunction, ready["session_function"], f"{location}.ready_unit.session_function")
            _optional_string(ready["bound_requirement_id"], f"{location}.ready_unit.bound_requirement_id")
        else:
            _string(no_unit, f"{location}.no_unit_reason")

    sessions = _records(
        source["sessions"],
        location="research_control_source.sessions",
        keys=_SESSION_KEYS,
        identity_key="session_id",
    )
    session_ids = set()
    for index, session in enumerate(sessions):
        location = f"research_control_source.sessions[{index}]"
        for key in ("session_id", "mission_id", "context_id"):
            _string(session[key], f"{location}.{key}")
        if session["mission_id"] != mission["mission_id"]:
            raise _error(
                "research_control_source_invalid",
                f"{location}.mission_id",
                "must bind the projected Mission",
            )
        session_ids.add(session["session_id"])
        topology = _enum(SessionTopology, session["topology"], f"{location}.topology")
        _enum(SessionFunction, session["session_function"], f"{location}.session_function")
        _optional_string(session["bound_requirement_id"], f"{location}.bound_requirement_id")
        input_references = _sequence(
            session["input_references"],
            f"{location}.input_references",
        )
        input_keys: list[tuple[str, str, int]] = []
        for input_index, reference in enumerate(input_references):
            input_location = f"{location}.input_references[{input_index}]"
            if isinstance(reference, Mapping) and reference.get("kind") == "evidence":
                validated_reference = _validate_evidence_input_reference(
                    reference,
                    input_location,
                )
            else:
                validated_reference = _validate_ordinary_input_reference(
                    reference,
                    input_location,
                )
            input_keys.append(
                (
                    str(validated_reference["kind"]),
                    str(validated_reference["identity"]),
                    int(validated_reference["revision"]),
                )
            )
        if input_keys != sorted(input_keys) or len(input_keys) != len(set(input_keys)):
            raise _error(
                "research_control_source_invalid",
                f"{location}.input_references",
                "must be exact, unique, and canonically sorted",
            )
        if session["lifecycle"] not in _SESSION_LIFECYCLES:
            raise _error("research_control_source_invalid", f"{location}.lifecycle", "unsupported lifecycle")
        if topology is SessionTopology.BRANCH_WORK:
            for key in ("branch_id", "strategy_id"):
                _string(session[key], f"{location}.{key}")
            _sha(session["ready_unit_digest"], f"{location}.ready_unit_digest")
        else:
            if any(session[key] is not None for key in ("branch_id", "strategy_id", "ready_unit_digest")):
                raise _error(
                    "research_control_source_invalid",
                    location,
                    "mission_support requires explicit absent Branch, Strategy, and ready-unit owners",
                )

    contexts = _records(
        source["contexts"],
        location="research_control_source.contexts",
        keys=_CONTEXT_KEYS,
        identity_key="context_id",
    )
    for index, context in enumerate(contexts):
        location = f"research_control_source.contexts[{index}]"
        for key in ("context_id", "session_id"):
            _string(context[key], f"{location}.{key}")
        _enum(SessionTopology, context["topology"], f"{location}.topology")
        _mapping(context["bound_heads"], f"{location}.bound_heads")
        _mapping(context["current_heads"], f"{location}.current_heads")
        keys = _string_sequence(context["invalidation_keys"], f"{location}.invalidation_keys")
        if not keys:
            raise _error("research_control_source_invalid", f"{location}.invalidation_keys", "must not be empty")

    _records(source["settlements"], location="research_control_source.settlements", keys=_SETTLEMENT_KEYS, identity_key="settlement_id", string_keys=("settlement_id", "session_id"))
    requirements = _records(source["resolution_requirements"], location="research_control_source.resolution_requirements", keys=_REQUIREMENT_KEYS, identity_key="requirement_id")
    requirement_by_id = {
        requirement["requirement_id"]: requirement for requirement in requirements
    }
    for index, requirement in enumerate(requirements):
        location = f"research_control_source.resolution_requirements[{index}]"
        for key in (
            "requirement_id",
            "session_id",
            "source_evidence_ref",
            "target_evidence_ref",
        ):
            _string(requirement[key], f"{location}.{key}")
        try:
            ResolutionRequirementScope.from_payload(
                {
                    "session_id": requirement["session_id"],
                    "requirement_kind": requirement["requirement_kind"],
                    "authored_trigger_basis": requirement["authored_trigger_basis"],
                    "subject_scope": requirement["subject_scope"],
                }
            )
        except ValueError as exc:
            raise _error(
                "research_control_source_invalid",
                location,
                str(exc),
            ) from None
    satisfactions = _records(
        source["satisfaction_uses"],
        location="research_control_source.satisfaction_uses",
        keys=_SATISFACTION_KEYS,
        identity_key="satisfaction_id",
    )
    for index, satisfaction in enumerate(satisfactions):
        location = f"research_control_source.satisfaction_uses[{index}]"
        for key in (
            "satisfaction_id",
            "requirement_id",
            "consumer_evidence_ref",
            "target_evidence_ref",
        ):
            _string(satisfaction[key], f"{location}.{key}")
        requirement = requirement_by_id.get(satisfaction["requirement_id"])
        if requirement is None:
            raise _error(
                "research_control_source_invalid",
                f"{location}.requirement_id",
                "does not identify a projected resolution requirement",
            )
        try:
            satisfaction_scope = ResolutionRequirementSatisfactionScope.from_payload(
                _mapping(
                    satisfaction["satisfaction_scope"],
                    f"{location}.satisfaction_scope",
                )
            )
        except ValueError as exc:
            raise _error(
                "research_control_source_invalid",
                f"{location}.satisfaction_scope",
                str(exc),
            ) from None
        if (
            satisfaction_scope.requirement_relation_id
            != satisfaction["requirement_id"]
            or satisfaction["target_evidence_ref"]
            != requirement["target_evidence_ref"]
        ):
            raise _error(
                "research_control_source_invalid",
                location,
                "does not exactly bind the requirement relation and target Evidence",
            )
        if satisfaction["consumer_evidence_ref"] in {
            requirement["source_evidence_ref"],
            requirement["target_evidence_ref"],
        }:
            raise _error(
                "research_control_source_invalid",
                f"{location}.consumer_evidence_ref",
                "must be distinct from the requirement source and target Evidence",
            )

    holds = _records(source["holds"], location="research_control_source.holds", keys=_HOLD_KEYS, identity_key="hold_id")
    for index, hold in enumerate(holds):
        location = f"research_control_source.holds[{index}]"
        _string(hold["hold_id"], f"{location}.hold_id")
        _optional_string(hold["mission_id"], f"{location}.mission_id")
        _optional_string(hold["session_id"], f"{location}.session_id")
        if hold["mission_id"] is None and hold["session_id"] is None:
            raise _error("research_control_source_invalid", location, "hold must bind a Mission or Session")
        if hold["status"] not in _HOLD_STATUSES:
            raise _error("research_control_source_invalid", f"{location}.status", "unsupported status")
        _string(hold["reason"], f"{location}.reason")

    reservations = _records(source["reservations"], location="research_control_source.reservations", keys=_RESERVATION_KEYS, identity_key="reservation_id")
    for index, reservation in enumerate(reservations):
        location = f"research_control_source.reservations[{index}]"
        for key in ("reservation_id", "session_id", "resource_kind"):
            _string(reservation[key], f"{location}.{key}")
        _positive_number(reservation["amount"], f"{location}.amount")
        if reservation["status"] not in _RESERVATION_STATUSES:
            raise _error("research_control_source_invalid", f"{location}.status", "unsupported status")

    intakes = _records(source["a1_intakes"], location="research_control_source.a1_intakes", keys=_A1_INTAKE_KEYS, identity_key="intake_id")
    for index, intake in enumerate(intakes):
        location = f"research_control_source.a1_intakes[{index}]"
        _string(intake["intake_id"], f"{location}.intake_id")
        _sha(intake["evidence_commit_sha256"], f"{location}.evidence_commit_sha256")
        _string(intake["expected_hold_id"], f"{location}.expected_hold_id")

    launch = _mapping(source["launch_control"], "research_control_source.launch_control")
    _exact(launch, _LAUNCH_CONTROL_KEYS, "research_control_source.launch_control")
    if launch["adapter_state"] not in _ADAPTER_STATES:
        raise _error("research_control_source_invalid", "research_control_source.launch_control.adapter_state", "unsupported adapter state")
    _boolean(launch["recovery_mode"], "research_control_source.launch_control.recovery_mode")
    _boolean(launch["explicit_resume_authorized"], "research_control_source.launch_control.explicit_resume_authorized")
    if not launch["recovery_mode"] and launch["explicit_resume_authorized"]:
        raise _error("research_control_source_invalid", "research_control_source.launch_control", "explicit resume is meaningful only in recovery mode")


def _validate_card11_campaign_source(source: Mapping[str, Any]) -> None:
    location = "research_control_source"
    _exact(source, _CARD11_SOURCE_KEYS, location)
    if (
        source["schema_version"] != CARD11_RESEARCH_CONTROL_SOURCE_SCHEMA_VERSION
        or source["kind"] != "research_control_source_snapshot"
        or source["authority_class"] != "non_authoritative"
        or source["mathematical_effect"] != "none"
        or source["coordination_owner"] != "campaign_v4"
        or source["operating_mode"] != "pre_cutover_observer"
    ):
        raise _error(
            "research_control_source_invalid",
            location,
            "unsupported Card-11 schema, authority, owner, mode, or effect",
        )
    if source["workspace_lifecycle"] not in {
        "active",
        "quiesced",
        "blocked_read_only",
    }:
        raise _error(
            "research_control_source_invalid",
            f"{location}.workspace_lifecycle",
            "unsupported Card-11 workspace lifecycle",
        )
    _string(source["project_id"], f"{location}.project_id")
    _nonnegative_int(source["project_commit"], f"{location}.project_commit")
    for key in (
        "root_digest",
        "canonical_authority_digest",
        "campaign_observation_sha256",
        "administrative_closure_sha256",
    ):
        _sha(source[key], f"{location}.{key}")
    if source["mission"] is not None:
        raise _error(
            "research_control_source_invalid",
            f"{location}.mission",
            "Card-11 Campaign coordination requires mission = null",
        )
    empty_collections = (
        "strategies",
        "contexts",
        "sessions",
        "settlements",
        "resolution_requirements",
        "satisfaction_uses",
        "holds",
        "reservations",
        "a1_intakes",
    )
    for key in empty_collections:
        if tuple(_sequence(source[key], f"{location}.{key}")):
            raise _error(
                "research_control_source_invalid",
                f"{location}.{key}",
                "Card-11 Campaign coordination requires an exact empty collection",
            )

    program = _mapping(
        source["program_portfolio_source"],
        f"{location}.program_portfolio_source",
    )
    _exact(
        program,
        _PROGRAM_PORTFOLIO_SOURCE_KEYS,
        f"{location}.program_portfolio_source",
    )
    for key in (
        "program_id",
        "first_dependency_gap_ref",
        "active_target_ref",
        "proof_status",
    ):
        _string(program[key], f"{location}.program_portfolio_source.{key}")
    if program["program_kind"] != "incumbent_compatibility_projection":
        raise _error(
            "research_control_source_invalid",
            f"{location}.program_portfolio_source.program_kind",
            "Card-11 accepts only the incumbent compatibility program projection",
        )
    _sha(
        program["source_sha256"],
        f"{location}.program_portfolio_source.source_sha256",
    )

    launch = _mapping(source["launch_control"], f"{location}.launch_control")
    _exact(launch, _LAUNCH_CONTROL_KEYS, f"{location}.launch_control")
    expected_recovery_mode = source["workspace_lifecycle"] == "blocked_read_only"
    if (
        launch["adapter_state"] != "inactive"
        or launch["recovery_mode"] is not expected_recovery_mode
        or launch["explicit_resume_authorized"] is not False
    ):
        raise _error(
            "research_control_source_invalid",
            f"{location}.launch_control",
            "Card-11 Campaign control must remain inactive, lifecycle-bound, and zero-resume",
        )


def _source_record_count(source: Mapping[str, Any]) -> int:
    return sum(
        len(source[key])
        for key in (
            "strategies",
            "contexts",
            "sessions",
            "settlements",
            "resolution_requirements",
            "satisfaction_uses",
            "holds",
            "reservations",
            "a1_intakes",
        )
    ) + len(source.get("admission_a1_routes", ()))


def _records(
    value: Any,
    *,
    location: str,
    keys: set[str],
    identity_key: str,
    string_keys: Sequence[str] = (),
) -> tuple[Mapping[str, Any], ...]:
    items = _sequence(value, location)
    records: list[Mapping[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        record = _mapping(item, f"{location}[{index}]")
        _exact(record, keys, f"{location}[{index}]")
        identity = _string(record[identity_key], f"{location}[{index}].{identity_key}")
        if identity in seen:
            raise _error("research_control_source_invalid", location, f"duplicate {identity_key} {identity!r}")
        seen.add(identity)
        for key in string_keys:
            _string(record[key], f"{location}[{index}].{key}")
        records.append(record)
    return tuple(records)


def _mapping(value: Any, location: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise _error("research_control_source_invalid", location, "must be an object")
    return value


def _sequence(value: Any, location: str) -> Sequence[Any]:
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        raise _error("research_control_source_invalid", location, "must be an array")
    return value


def _exact(value: Mapping[str, Any], keys: set[str], location: str) -> None:
    missing = sorted(keys - set(value))
    extra = sorted(set(value) - keys)
    if missing or extra:
        raise _error(
            "research_control_source_invalid",
            location,
            f"schema mismatch missing={missing!r} extra={extra!r}",
        )


def _string(value: Any, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _error("research_control_source_invalid", location, "must be a non-empty string")
    return value


def _optional_string(value: Any, location: str) -> str | None:
    if value is None:
        return None
    return _string(value, location)


def _string_sequence(value: Any, location: str) -> tuple[str, ...]:
    items = tuple(_string(item, f"{location}[{index}]") for index, item in enumerate(_sequence(value, location)))
    if len(items) != len(set(items)):
        raise _error("research_control_source_invalid", location, "must not contain duplicates")
    return items


def _boolean(value: Any, location: str) -> bool:
    if not isinstance(value, bool):
        raise _error("research_control_source_invalid", location, "must be boolean")
    return value


def _nonnegative_int(value: Any, location: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise _error("research_control_source_invalid", location, "must be a nonnegative integer")
    return value


def _positive_number(value: Any, location: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise _error("research_control_source_invalid", location, "must be a finite positive number")
    return float(value)


def _sha(value: Any, location: str) -> str:
    text = _string(value, location)
    if len(text) != 64 or any(character not in "0123456789abcdef" for character in text):
        raise _error("research_control_source_invalid", location, "must be a lowercase SHA-256 digest")
    return text


def _enum(enum_type: type[Any], value: Any, location: str) -> Any:
    try:
        return enum_type(value)
    except (TypeError, ValueError):
        raise _error("research_control_source_invalid", location, "unsupported closed value") from None


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _error(code: str, location: str, message: str) -> _ResearchControlError:
    return _ResearchControlError(code, location, message)


def _failure(exc: _ResearchControlError) -> OperationResult[Any]:
    return OperationResult(
        value=None,
        failure=OperationFailure(exc.code, exc.location, exc.message),
    )
