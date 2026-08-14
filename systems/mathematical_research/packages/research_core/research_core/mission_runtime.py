"""Proof-neutral Mission continuation from an already selected Strategy unit.

This compositor owns the permanent Context-manifest/packet and Session
plan/activation boundary.  It does not select mathematical work, revise a
Strategy, dispatch a provider, settle an Attempt, or write canonical state.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from .context_catalog import ComposedContext
from .context_projection import (
    SESSION_EXECUTION_RESPONSE_INSTRUCTION,
    _LIVE_SESSION_EXECUTION_CONTRACT_KEYS,
    _canonical_authority_vector_sha256,
    _live_selection_partition,
    ContextPacket,
    render_composed_context,
)
from .evidence_store import BlobRecord, EvidenceCAS, cas_relative_path
from .json_support import canonical_json_bytes, loads_strict_json_object
from .mission_model import (
    CURRENT_ATTEMPT_RESOURCE_KINDS,
    MissionTransitionKind,
    _validate_attempt_policy,
    activate_planned_session,
    apply_atomic_session_creation,
    issue_mission_state_transition,
    session_function_allowed_for_topology,
    session_execution_chain_digest,
    session_plan_digest,
)
from .mission_semantic_output import (
    MissionSemanticOutputError,
    semantic_output_contract,
)
from .research_model import (
    CONTEXT_RENDERER_CONTRACT_VERSION,
    CanonicalStateSnapshot,
    ProjectionBundle,
    deep_freeze,
    deep_thaw,
)
from .research_semantics import SessionFunction
from .workspace_store import (
    MissionRuntimeStoreSnapshot,
    WorkspaceIntegrityError,
    WorkspaceStore,
    WriterLease,
    validate_atomic_session_creation_against_research_control,
)


_SHA256_RE = re.compile(r"[0-9a-f]{64}")


class MissionRuntimeError(RuntimeError):
    """Stable typed failure at the Mission continuation boundary."""

    def __init__(self, code: str, location: str, message: str) -> None:
        super().__init__(f"{code}: {location}: {message}")
        self.code = code
        self.location = location
        self.message = message


@dataclass(frozen=True, slots=True)
class BranchWorkSessionRequest:
    """Operational policy for one issuer-assigned Branch-work Session."""

    composed_context: ComposedContext
    resource_reservations: tuple[tuple[str, str, int | float], ...]
    attempt_policy: Mapping[str, Any]
    requested_action: str = "execute_session"

    def __post_init__(self) -> None:
        if not isinstance(self.requested_action, str) or not self.requested_action.strip():
            raise ValueError("requested action must be a non-empty string")
        if type(self.composed_context) is not ComposedContext:
            raise TypeError("branch-work request requires an exact ComposedContext")
        self.composed_context.verify_issued()
        try:
            policy = _validate_attempt_policy(
                self.attempt_policy,
                "branch_work_session_request.attempt_policy",
            )
        except ValueError as exc:
            raise ValueError("branch-work Attempt policy is invalid") from exc
        object.__setattr__(self, "attempt_policy", deep_freeze(deep_thaw(policy)))
        assignment = self.composed_context.assignment.document
        if assignment["topology"] != "branch_work" or assignment["input_references"]:
            raise ValueError("branch-work request has another Context topology")
        if not self.resource_reservations:
            raise ValueError("resource reservations must be nonempty")
        reservation_order: list[tuple[str, str]] = []
        for item in self.resource_reservations:
            if not isinstance(item, tuple) or len(item) != 3:
                raise ValueError(
                    "resource reservations require kind, identity, and amount"
                )
            resource_kind, reservation_id, amount = item
            for value, label in (
                (resource_kind, "resource kind"),
                (reservation_id, "Reservation"),
            ):
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"{label} must be a non-empty string")
            if (
                isinstance(amount, bool)
                or not isinstance(amount, (int, float))
                or amount <= 0
            ):
                raise ValueError("resource amount must be positive")
            reservation_order.append((resource_kind, reservation_id))
        if (
            reservation_order != sorted(reservation_order)
            or len({item[0] for item in reservation_order})
            != len(reservation_order)
            or len({item[1] for item in reservation_order})
            != len(reservation_order)
        ):
            raise ValueError(
                "resource reservations must be sorted and unique by kind and identity"
            )
        if tuple(item[0] for item in self.resource_reservations) != (
            CURRENT_ATTEMPT_RESOURCE_KINDS
        ):
            raise ValueError(
                "branch-work reservations require the exact current Attempt resource vector"
            )

    @property
    def strategy_id(self) -> str:
        return str(self.composed_context.assignment.document["strategy_id"])

    @property
    def session_id(self) -> str:
        return str(self.composed_context.assignment.document["session_id"])

    @property
    def program_revision(self) -> str:
        return str(self.composed_context.assignment.document["program_revision"])


@dataclass(frozen=True, slots=True)
class MissionSupportSessionRequest:
    """Operational policy for one issuer-assigned Mission-support Session."""

    composed_context: ComposedContext
    resource_reservations: tuple[tuple[str, str, int | float], ...]
    attempt_policy: Mapping[str, Any]
    requested_action: str = "execute_session"

    def __post_init__(self) -> None:
        if not isinstance(self.requested_action, str) or not self.requested_action.strip():
            raise ValueError("requested action must be a non-empty string")
        if type(self.composed_context) is not ComposedContext:
            raise TypeError("mission-support request requires an exact ComposedContext")
        self.composed_context.verify_issued()
        try:
            policy = _validate_attempt_policy(
                self.attempt_policy,
                "mission_support_session_request.attempt_policy",
            )
        except ValueError as exc:
            raise ValueError("mission-support Attempt policy is invalid") from exc
        object.__setattr__(self, "attempt_policy", deep_freeze(deep_thaw(policy)))
        references = tuple(
            deep_freeze(deep_thaw(item))
            for item in self.composed_context.assignment.document["input_references"]
        )
        if not references:
            raise ValueError("mission-support input references must be nonempty")
        reference_keys: list[tuple[str, str, int]] = []
        for item in references:
            if not isinstance(item, Mapping):
                raise TypeError("mission-support input references must be mappings")
            try:
                key = (str(item["kind"]), str(item["identity"]), int(item["revision"]))
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError("mission-support input reference identity is invalid") from exc
            reference_keys.append(key)
        if reference_keys != sorted(reference_keys) or len(set(reference_keys)) != len(
            reference_keys
        ):
            raise ValueError("mission-support input references must be unique and sorted")
        assignment = self.composed_context.assignment.document
        if (
            assignment["topology"] != "mission_support"
        ):
            raise ValueError("mission-support request has another Context topology")
        if not self.resource_reservations:
            raise ValueError("resource reservations must be nonempty")
        reservation_order: list[tuple[str, str]] = []
        for item in self.resource_reservations:
            if not isinstance(item, tuple) or len(item) != 3:
                raise ValueError(
                    "resource reservations require kind, identity, and amount"
                )
            resource_kind, reservation_id, amount = item
            if (
                not isinstance(resource_kind, str)
                or not resource_kind.strip()
                or not isinstance(reservation_id, str)
                or not reservation_id.strip()
                or isinstance(amount, bool)
                or not isinstance(amount, (int, float))
                or amount <= 0
            ):
                raise ValueError("mission-support resource reservation is invalid")
            reservation_order.append((resource_kind, reservation_id))
        if (
            reservation_order != sorted(reservation_order)
            or len({item[0] for item in reservation_order}) != len(reservation_order)
            or len({item[1] for item in reservation_order}) != len(reservation_order)
        ):
            raise ValueError(
                "resource reservations must be sorted and unique by kind and identity"
            )
        if tuple(item[0] for item in self.resource_reservations) != (
            CURRENT_ATTEMPT_RESOURCE_KINDS
        ):
            raise ValueError(
                "mission-support reservations require the exact current Attempt resource vector"
            )

    @property
    def mission_id(self) -> str:
        return str(self.composed_context.assignment.document["mission_id"])

    @property
    def session_id(self) -> str:
        return str(self.composed_context.assignment.document["session_id"])

    @property
    def support_function(self) -> str:
        return str(self.composed_context.assignment.document["session_function"])

    @property
    def input_references(self) -> tuple[Mapping[str, Any], ...]:
        return tuple(self.composed_context.assignment.document["input_references"])

    @property
    def resolution_requirement_ref(self) -> Mapping[str, Any] | None:
        return self.composed_context.assignment.document[
            "resolution_requirement_ref"
        ]


SessionRequest = BranchWorkSessionRequest | MissionSupportSessionRequest


@dataclass(frozen=True, slots=True)
class MissionSessionRuntimeHandoff:
    """Frozen readback at the active-Session boundary; never a launch permit."""

    project_id: str
    mission_id: str
    branch_id: str | None
    strategy_id: str | None
    context_id: str
    session_id: str
    input_references: tuple[Mapping[str, Any], ...]
    reservation_ids: tuple[str, ...]
    mission_bundle_sha256: str
    research_control_snapshot_sha256: str
    research_control_projection_sha256: str
    context_manifest_sha256: str
    context_packet_sha256: str
    context_packet_byte_length: int
    prompt_input_assessment_sha256: str
    planned_session_digest: str
    project_commit: int
    root_digest: str
    context_packet_path: Path
    lifecycle: str
    launch_eligible: bool
    launch_ineligibility_reasons: tuple[str, ...]
    provider_effect: str = "none"
    canonical_effect: str = "none"
    strategy_effect: str = "none"
    mathematical_effect: str = "none"

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "context_packet_path",
            Path(self.context_packet_path).resolve(),
        )
        object.__setattr__(
            self,
            "input_references",
            tuple(deep_freeze(deep_thaw(item)) for item in self.input_references),
        )
        object.__setattr__(self, "reservation_ids", tuple(self.reservation_ids))
        object.__setattr__(
            self,
            "launch_ineligibility_reasons",
            tuple(self.launch_ineligibility_reasons),
        )
        if (
            not self.reservation_ids
            or len(set(self.reservation_ids)) != len(self.reservation_ids)
            or any(not isinstance(item, str) or not item for item in self.reservation_ids)
        ):
            raise ValueError("Mission handoff reservation identities are invalid")
        has_branch_owner = self.branch_id is not None or self.strategy_id is not None
        if (self.branch_id is None) != (self.strategy_id is None) or (
            has_branch_owner and self.input_references
        ) or (not has_branch_owner and not self.input_references):
            raise ValueError("Mission handoff topology/input cardinality is invalid")
        for value, label in (
            (self.mission_bundle_sha256, "Mission bundle"),
            (self.research_control_snapshot_sha256, "control snapshot"),
            (self.research_control_projection_sha256, "control projection"),
            (self.context_manifest_sha256, "Context manifest"),
            (self.context_packet_sha256, "Context packet"),
            (self.planned_session_digest, "planned Session"),
            (self.root_digest, "workspace root"),
        ):
            if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
                raise ValueError(f"{label} digest is invalid")
        if self.lifecycle != "active" or self.context_packet_byte_length < 1:
            raise ValueError("Mission handoff requires one active nonempty Session")
        if any(
            effect != "none"
            for effect in (
                self.provider_effect,
                self.canonical_effect,
                self.strategy_effect,
                self.mathematical_effect,
            )
        ):
            raise ValueError("Mission handoff cannot claim an external effect")


def _raise_operation_failure(result: object, location: str) -> None:
    failure = getattr(result, "failure", None)
    if failure is None:
        raise MissionRuntimeError(
            "mission_runtime_transition_failed",
            location,
            "operation returned no value or typed failure",
        )
    raise MissionRuntimeError(failure.code, failure.location, failure.message)


def _semantic_output_kind_for_session_function(session_function: str) -> str:
    return {
        SessionFunction.STRATEGY_WORK.value: "research_strategy_decision",
        SessionFunction.ADMISSION_CASE.value: "research_admission_case_outcome",
        SessionFunction.ADMISSION_REVIEW.value: (
            "research_admission_review_outcome"
        ),
        SessionFunction.ADMISSION_DECISION.value: (
            "research_admission_decision_outcome"
        ),
    }.get(session_function, "research_synthesis_outcome")


def _selected_topology(
    snapshot: MissionRuntimeStoreSnapshot,
    request: BranchWorkSessionRequest,
) -> tuple[Mapping[str, Any], Mapping[str, Any], Mapping[str, Any], Mapping[str, Any]]:
    document = snapshot.mission_bundle.document
    strategies = [
        item for item in document["strategies"] if item["strategy_id"] == request.strategy_id
    ]
    if len(strategies) != 1:
        raise MissionRuntimeError(
            "mission_runtime_strategy_unresolved",
            "request.strategy_id",
            "does not identify one persisted Strategy",
        )
    strategy = strategies[0]
    branches = [
        item for item in document["branches"] if item["branch_id"] == strategy["branch_id"]
    ]
    missions = [
        item for item in document["missions"] if item["mission_id"] == strategy["mission_id"]
    ]
    authorizations = [
        item
        for item in document["authorizations"]
        if missions and item["authorization_id"] == missions[0]["authorization_id"]
    ]
    if any(len(items) != 1 for items in (branches, missions, authorizations)):
        raise MissionRuntimeError(
            "mission_runtime_topology_unresolved",
            "request.strategy_id",
            "does not resolve one Branch, Mission, and authorization",
        )
    branch, mission, authorization = branches[0], missions[0], authorizations[0]
    capsule = strategy["decision_capsule"]
    ready_unit = capsule["selected_ready_unit"]
    if (
        not strategy["is_current"]
        or strategy["lifecycle"] != "active"
        or branch["current_strategy_id"] != strategy["strategy_id"]
        or branch["lifecycle"] != "active"
        or mission["lifecycle"] != "active"
        or not mission["effective"]
        or document["effective_authorization_id"] != authorization["authorization_id"]
        or ready_unit is None
    ):
        raise MissionRuntimeError(
            "mission_runtime_ready_unit_unavailable",
            "request.strategy_id",
            "Strategy has no current selected ready unit under the effective Mission",
        )
    try:
        function = SessionFunction(ready_unit["unit_kind"])
    except (TypeError, ValueError):
        raise MissionRuntimeError(
            "mission_runtime_ready_unit_invalid",
            "strategy.decision_capsule.selected_ready_unit.unit_kind",
            "is not a supported Session function",
        ) from None
    if not session_function_allowed_for_topology("branch_work", function):
        raise MissionRuntimeError(
            "mission_runtime_ready_unit_invalid",
            "strategy.decision_capsule.selected_ready_unit.unit_kind",
            f"{function.value} is Mission-support work and cannot use a Branch-owned Session",
        )
    manifest = request.composed_context.manifest.document
    if (
        manifest["exact_question"] != ready_unit["question"]
        or request.requested_action not in authorization["allowed_actions"]
        or request.program_revision.split("@", 1)[0]
        not in authorization["allowed_program_ids"]
    ):
        raise MissionRuntimeError(
            "mission_runtime_assignment_mismatch",
            "request",
            "does not bind the selected question or effective authorization",
        )
    return strategy, branch, mission, authorization


def _current_branch_candidate_revisions(
    snapshot: MissionRuntimeStoreSnapshot,
    branch_id: str,
) -> list[dict[str, Any]]:
    return [
        {"candidate_id": item["candidate_id"], "revision": item["revision"]}
        for item in sorted(
            (
                item
                for item in snapshot.mission_bundle.document["candidates"]
                if item["branch_id"] == branch_id
            ),
            key=lambda item: (item["candidate_id"], item["revision"]),
        )
    ]


def _selected_support_topology(
    snapshot: MissionRuntimeStoreSnapshot,
    request: MissionSupportSessionRequest,
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    document = snapshot.mission_bundle.document
    missions = [
        item for item in document["missions"] if item["mission_id"] == request.mission_id
    ]
    if len(missions) != 1:
        raise MissionRuntimeError(
            "mission_runtime_mission_unresolved",
            "request.mission_id",
            "does not identify one persisted Mission",
        )
    mission = missions[0]
    authorizations = [
        item
        for item in document["authorizations"]
        if item["authorization_id"] == mission["authorization_id"]
    ]
    if len(authorizations) != 1:
        raise MissionRuntimeError(
            "mission_runtime_topology_unresolved",
            "request.mission_id",
            "does not resolve one effective authorization",
        )
    authorization = authorizations[0]
    if (
        mission["lifecycle"] != "active"
        or not mission["effective"]
        or document["effective_authorization_id"] != authorization["authorization_id"]
        or request.requested_action not in authorization["allowed_actions"]
        or not authorization["allow_no_program"]
    ):
        raise MissionRuntimeError(
            "mission_runtime_assignment_mismatch",
            "request",
            "does not bind the current effective Mission or no-program authority",
        )
    branches = {item["branch_id"]: item for item in document["branches"]}
    candidates = {item["candidate_id"]: item for item in document["candidates"]}
    branch_inputs: list[Mapping[str, Any]] = []
    for reference in request.input_references:
        kind = reference["kind"]
        if kind == "branch":
            branch = branches.get(reference["identity"])
            if (
                branch is None
                or branch["revision"] != reference["revision"]
                or branch["branch_id"] not in authorization["allowed_branch_ids"]
            ):
                raise MissionRuntimeError(
                    "mission_runtime_support_input_stale",
                    "request.input_references",
                    "contains an unauthorized or stale Branch input",
                )
            branch_inputs.append(reference)
        elif kind == "candidate":
            candidate = candidates.get(reference["identity"])
            if (
                candidate is None
                or candidate["revision"] != reference["revision"]
                or candidate["branch_id"] not in authorization["allowed_branch_ids"]
            ):
                raise MissionRuntimeError(
                    "mission_runtime_support_input_stale",
                    "request.input_references",
                    "contains an unauthorized or stale Candidate input",
                )
        elif kind == "program":
            program_id = str(reference["identity"]).split("@", 1)[0]
            if program_id not in authorization["allowed_program_ids"]:
                raise MissionRuntimeError(
                    "mission_runtime_support_input_stale",
                    "request.input_references",
                    "contains an unauthorized Program input",
                )
        elif kind != "evidence":
            raise MissionRuntimeError(
                "mission_runtime_support_input_invalid",
                "request.input_references",
                "contains an unsupported input kind",
            )
    if request.support_function == SessionFunction.STRATEGY_WORK.value and len(
        branch_inputs
    ) != 1:
        raise MissionRuntimeError(
            "mission_runtime_support_input_invalid",
            "request.input_references",
            "strategy_work requires exactly one Branch input",
        )
    return mission, authorization


def _assess_exact_prompt(
    adapter: Any,
    *,
    execution_policy: Mapping[str, Any],
    prompt_digest: str,
    prompt_bytes: bytes,
) -> tuple[Any, Mapping[str, Any], str]:
    """Require exact provider truth for immutable prompt bytes before persistence."""

    try:
        from research_attempt_adapter import (
            PromptInputAssessment,
            ResearchAttemptAdapter,
            ResearchAttemptAdapterError,
        )
    except ImportError as exc:
        raise MissionRuntimeError(
            "mission_runtime_workstation_unavailable",
            "adapter",
            "the Workstation prompt-assessment owner is unavailable",
        ) from exc
    if type(adapter) is not ResearchAttemptAdapter:
        raise TypeError("Mission runtime requires an exact ResearchAttemptAdapter")
    try:
        capability = adapter.input_capability(
            str(execution_policy["provider_id"]),
            str(execution_policy["provider_profile"]),
            str(execution_policy["model_profile"]),
        )
    except (ResearchAttemptAdapterError, TypeError) as exc:
        raise MissionRuntimeError(
            "mission_runtime_prompt_capability_stale",
            "context_execution_policy",
            "current provider capability cannot satisfy the Context execution policy",
        ) from exc
    expected_capability = {
        "provider_id": execution_policy["provider_id"],
        "provider_profile": execution_policy["provider_profile"],
        "model_profile": execution_policy["model_profile"],
        "reasoning_effort": execution_policy["reasoning_effort"],
        "provider_input_capability_sha256": execution_policy[
            "provider_input_capability_sha256"
        ],
        "prompt_transport": execution_policy["prompt_transport"],
        "prompt_measurement_profile": execution_policy[
            "prompt_measurement_profile"
        ],
        "max_prompt_bytes": execution_policy["max_prompt_bytes"],
        "max_prompt_units": execution_policy["max_prompt_units"],
        "qualification_receipt_sha256": execution_policy[
            "qualification_receipt_sha256"
        ],
    }
    actual_capability = {
        "provider_id": capability.provider_id,
        "provider_profile": capability.provider_profile,
        "model_profile": capability.model_profile,
        "reasoning_effort": capability.reasoning_effort,
        "provider_input_capability_sha256": capability.digest,
        "prompt_transport": capability.prompt_transport.value,
        "prompt_measurement_profile": capability.prompt_measurement_profile.value,
        "max_prompt_bytes": capability.max_prompt_bytes,
        "max_prompt_units": capability.max_prompt_units,
        "qualification_receipt_sha256": capability.qualification_receipt_sha256,
    }
    if actual_capability != expected_capability:
        raise MissionRuntimeError(
            "mission_runtime_prompt_capability_stale",
            "context_execution_policy",
            "the Context execution policy differs from current provider capability truth",
        )
    try:
        assessment = adapter.assess_prompt_bytes(
            capability.provider_id,
            capability.provider_profile,
            capability.model_profile,
            prompt_digest,
            prompt_bytes,
        )
        if type(assessment) is not PromptInputAssessment:
            raise TypeError("Workstation returned a non-exact PromptInputAssessment")
        adapter.verify_issued_prompt_assessment(
            assessment,
            prompt_digest=prompt_digest,
            prompt_bytes=prompt_bytes,
        )
    except (ResearchAttemptAdapterError, TypeError) as exc:
        raise MissionRuntimeError(
            "mission_runtime_prompt_input_unfit",
            "context_packet",
            "Workstation rejected the exact Context packet assessment",
        ) from exc
    if (
        assessment.provider_input_capability_sha256 != capability.digest
        or assessment.reasoning_effort != capability.reasoning_effort
        or assessment.prompt_digest != prompt_digest
        or assessment.prompt_byte_length != len(prompt_bytes)
        or assessment.prompt_transport is not capability.prompt_transport
        or assessment.prompt_measurement_profile
        is not capability.prompt_measurement_profile
        or not assessment.fits
    ):
        raise MissionRuntimeError(
            "mission_runtime_prompt_input_unfit",
            "context_packet",
            "the exact Context packet lacks a fitting current provider assessment",
        )
    return assessment, deep_freeze(assessment.as_dict()), assessment.digest


def _render_and_install_packet(
    store: WorkspaceStore,
    adapter: Any,
    snapshot: MissionRuntimeStoreSnapshot,
    canonical_snapshot: CanonicalStateSnapshot,
    projections: ProjectionBundle,
    request: SessionRequest,
    *,
    mission: Mapping[str, Any],
    assignment: Mapping[str, Any],
) -> tuple[ContextPacket, BlobRecord, Path, Any, Mapping[str, Any], str]:
    try:
        snapshot.verify_issued()
        request.composed_context.verify_issued()
    except (TypeError, ValueError, WorkspaceIntegrityError) as exc:
        raise MissionRuntimeError(
            "mission_runtime_context_source_stale",
            "request.composed_context",
            str(exc),
        ) from exc
    if (
        canonical_snapshot.authority_vector.canonical_state_sha256
        != snapshot.canonical_state_sha256
    ):
        raise MissionRuntimeError(
            "mission_runtime_canonical_stale",
            "canonical_snapshot",
            "does not bind the store snapshot's canonical state",
        )
    source = request.composed_context.catalog.document["source_bindings"]
    composed_assignment = request.composed_context.assignment.document
    if (
        source["mission_runtime_snapshot_sha256"] != snapshot.digest_sha256
        or source["mission_bundle_sha256"]
        != snapshot.mission_bundle.digest_sha256
        or composed_assignment["mission_bundle_sha256"]
        != snapshot.mission_bundle.digest_sha256
        or source["canonical_baseline_sha256"]
        != canonical_snapshot.authority_vector.canonical_state_sha256
        or source["projection_bundle_sha256"] != projections.digest_sha256
    ):
        raise MissionRuntimeError(
            "mission_runtime_context_source_stale",
            "request.composed_context.catalog.source_bindings",
            "does not bind the exact current Store, Mission, canonical, and projection owners",
        )
    function = str(assignment["session_function"])
    expected_output_kind = _semantic_output_kind_for_session_function(function)
    output_kind = str(composed_assignment["semantic_output_kind"])
    if output_kind != expected_output_kind:
        raise MissionRuntimeError(
            "mission_runtime_output_kind_mismatch",
            "request.composed_context.assignment.semantic_output_kind",
            "does not equal the one Session-function semantic-output contract",
        )
    if canonical_snapshot.repo_root is None:
        raise MissionRuntimeError(
            "mission_runtime_source_root_missing",
            "canonical_snapshot.repo_root",
            "is required to bind the exact semantic-output schema bytes",
        )
    try:
        semantic_contract = semantic_output_contract(
            canonical_snapshot.repo_root,
            output_kind,
        )
    except MissionSemanticOutputError as exc:
        raise MissionRuntimeError(exc.code, exc.location, exc.message) from exc
    if (
        assignment["output_contract_sha256"] != semantic_contract.schema_sha256
        or composed_assignment["semantic_contract_sha256"]
        != semantic_contract.schema_sha256
    ):
        raise MissionRuntimeError(
            "mission_runtime_output_contract_mismatch",
            "session_assignment.output_contract_sha256",
            "does not match the exact registered semantic-output schema bytes",
        )
    execution_contract = {
        "project_id": snapshot.project_id,
        "mission_id": mission["mission_id"],
        "mission_revision": mission["revision"],
        "session_id": request.session_id,
        "session_revision": 1,
        "context_id": request.composed_context.manifest.document["context_id"],
        "context_revision": request.composed_context.manifest.document["revision"],
        "session_function": assignment["session_function"],
        "input_references": (
            [deep_thaw(item) for item in request.input_references]
            if isinstance(request, MissionSupportSessionRequest)
            else []
        ),
        "output_contract_sha256": assignment["output_contract_sha256"],
        **deep_thaw(semantic_contract.to_mapping()),
        "response_instruction": SESSION_EXECUTION_RESPONSE_INSTRUCTION,
    }
    rendered = render_composed_context(
        canonical_snapshot,
        projections,
        request.composed_context,
        session_execution_contract=execution_contract,
    )
    if not rendered.ok or rendered.value is None:
        _raise_operation_failure(rendered, "context_manifest")
    packet = rendered.value
    assessment, assessment_document, assessment_digest = _assess_exact_prompt(
        adapter,
        execution_policy=request.composed_context.assignment.execution_policy.document,
        prompt_digest=packet.digest_sha256,
        prompt_bytes=packet.utf8_bytes,
    )
    cas = EvidenceCAS(store.paths)
    installed = cas.ingest_bytes(
        packet.utf8_bytes,
        original_name=(
            f"{request.composed_context.manifest.document['context_id']}.json"
        ),
        media_type="application/json",
        encoding="utf-8",
    )
    if (
        installed.record.sha256 != packet.digest_sha256
        or installed.record.length != len(packet.utf8_bytes)
    ):
        raise MissionRuntimeError(
            "mission_runtime_packet_binding_changed",
            "context_packet",
            "CAS installation does not match the rendered packet",
        )
    cas.verify_record(installed.record)
    return (
        packet,
        installed.record,
        installed.path,
        assessment,
        assessment_document,
        assessment_digest,
    )


def _creation_payload(
    snapshot: MissionRuntimeStoreSnapshot,
    request: BranchWorkSessionRequest,
    packet: ContextPacket,
    *,
    strategy: Mapping[str, Any],
    branch: Mapping[str, Any],
    mission: Mapping[str, Any],
    authorization: Mapping[str, Any],
    prompt_input_assessment: Mapping[str, Any],
    prompt_input_assessment_sha256: str,
) -> Mapping[str, Any]:
    manifest = request.composed_context.manifest.document
    ready_unit = strategy["decision_capsule"]["selected_ready_unit"]
    assert ready_unit is not None
    candidate_revisions = _current_branch_candidate_revisions(
        snapshot,
        str(branch["branch_id"]),
    )
    session: dict[str, Any] = {
        "session_id": request.session_id,
        "revision": 1,
        "context_id": manifest["context_id"],
        "project_id": snapshot.project_id,
        "coordination_epoch": snapshot.mission_bundle.document["coordination_epoch"],
        "canonical_baseline_sha256": snapshot.canonical_state_sha256,
        "program_revision": request.program_revision,
        "explicit_no_program": False,
        "branch_id": branch["branch_id"],
        "branch_revision": branch["revision"],
        "strategy_id": strategy["strategy_id"],
        "strategy_revision": strategy["revision"],
        "mission_id": mission["mission_id"],
        "mission_revision": mission["revision"],
        "authorization_id": authorization["authorization_id"],
        "authorization_revision": authorization["authorization_revision"],
        "control_revision": mission["control_revision"],
        "requested_action": request.requested_action,
        "role": manifest["role"],
        "question": ready_unit["question"],
        "output_contract_sha256": ready_unit["output_contract_sha256"],
        "context_revision": manifest["revision"],
        "context_manifest_sha256": request.composed_context.manifest.digest_sha256,
        "context_packet_sha256": packet.digest_sha256,
        "context_packet_byte_length": len(packet.utf8_bytes),
        "context_renderer_contract_version": CONTEXT_RENDERER_CONTRACT_VERSION,
        "prompt_input_assessment_sha256": prompt_input_assessment_sha256,
        "planned_session_digest": "0" * 64,
        "candidate_revisions": candidate_revisions,
        "explicit_no_candidate": not candidate_revisions,
        "lifecycle": "planned",
        "attempt_refs": [],
        "semantic_outcome_binding": None,
        "attempt_policy": deep_thaw(request.attempt_policy),
        "execution_chain": [],
        "execution_chain_sha256": session_execution_chain_digest(()),
        "topology": "branch_work",
        "session_function": ready_unit["unit_kind"],
        "ready_unit_digest": strategy["decision_capsule_sha256"],
        "support_function": None,
        "input_references": [],
        "resolution_requirement_ref": deep_thaw(
            ready_unit["resolution_requirement_ref"]
        ),
    }
    session["planned_session_digest"] = session_plan_digest(session)
    context = {
        "context_id": manifest["context_id"],
        "revision": manifest["revision"],
        "project_id": session["project_id"],
        "coordination_epoch": session["coordination_epoch"],
        "canonical_baseline_sha256": session["canonical_baseline_sha256"],
        "program_revision": session["program_revision"],
        "explicit_no_program": False,
        "branch_id": session["branch_id"],
        "branch_revision": session["branch_revision"],
        "strategy_id": session["strategy_id"],
        "strategy_revision": session["strategy_revision"],
        "mission_id": session["mission_id"],
        "mission_revision": session["mission_revision"],
        "planned_session_digest": session["planned_session_digest"],
        "topology": "branch_work",
        "session_function": session["session_function"],
        "ready_unit_digest": session["ready_unit_digest"],
        "support_function": None,
        "input_references": [],
        "resolution_requirement_ref": deep_thaw(
            session["resolution_requirement_ref"]
        ),
        "context_manifest": deep_thaw(manifest),
        "context_manifest_sha256": request.composed_context.manifest.digest_sha256,
        "context_packet": {
            "profile": packet.profile,
            "renderer_contract_version": packet.renderer_contract_version,
            "sha256": packet.digest_sha256,
            "byte_length": len(packet.utf8_bytes),
            "media_type": "application/json",
            "encoding": "utf-8",
        },
        "prompt_input_assessment": deep_thaw(prompt_input_assessment),
        "prompt_input_assessment_sha256": prompt_input_assessment_sha256,
    }
    return {
        "context": context,
        "session": session,
        "reservations": [
            {
                "reservation_id": reservation_id,
                "session_id": request.session_id,
                "resource_kind": resource_kind,
                "amount": amount,
                "status": "reserved",
                "attempt_id": None,
            }
            for resource_kind, reservation_id, amount in request.resource_reservations
        ],
    }


def _support_creation_payload(
    snapshot: MissionRuntimeStoreSnapshot,
    request: MissionSupportSessionRequest,
    packet: ContextPacket,
    *,
    mission: Mapping[str, Any],
    authorization: Mapping[str, Any],
    output_contract_sha256: str,
    prompt_input_assessment: Mapping[str, Any],
    prompt_input_assessment_sha256: str,
) -> Mapping[str, Any]:
    manifest = request.composed_context.manifest.document
    session: dict[str, Any] = {
        "session_id": request.session_id,
        "revision": 1,
        "context_id": manifest["context_id"],
        "project_id": snapshot.project_id,
        "coordination_epoch": snapshot.mission_bundle.document["coordination_epoch"],
        "canonical_baseline_sha256": snapshot.canonical_state_sha256,
        "program_revision": None,
        "explicit_no_program": True,
        "branch_id": None,
        "branch_revision": None,
        "strategy_id": None,
        "strategy_revision": None,
        "mission_id": mission["mission_id"],
        "mission_revision": mission["revision"],
        "authorization_id": authorization["authorization_id"],
        "authorization_revision": authorization["authorization_revision"],
        "control_revision": mission["control_revision"],
        "requested_action": request.requested_action,
        "role": manifest["role"],
        "question": manifest["exact_question"],
        "output_contract_sha256": output_contract_sha256,
        "context_revision": manifest["revision"],
        "context_manifest_sha256": request.composed_context.manifest.digest_sha256,
        "context_packet_sha256": packet.digest_sha256,
        "context_packet_byte_length": len(packet.utf8_bytes),
        "context_renderer_contract_version": CONTEXT_RENDERER_CONTRACT_VERSION,
        "prompt_input_assessment_sha256": prompt_input_assessment_sha256,
        "planned_session_digest": "0" * 64,
        "candidate_revisions": [],
        "explicit_no_candidate": True,
        "lifecycle": "planned",
        "attempt_refs": [],
        "semantic_outcome_binding": None,
        "attempt_policy": deep_thaw(request.attempt_policy),
        "execution_chain": [],
        "execution_chain_sha256": session_execution_chain_digest(()),
        "topology": "mission_support",
        "session_function": request.support_function,
        "ready_unit_digest": None,
        "support_function": request.support_function,
        "input_references": [deep_thaw(item) for item in request.input_references],
        "resolution_requirement_ref": deep_thaw(
            request.resolution_requirement_ref
        ),
    }
    session["planned_session_digest"] = session_plan_digest(session)
    context = {
        "context_id": manifest["context_id"],
        "revision": manifest["revision"],
        "project_id": session["project_id"],
        "coordination_epoch": session["coordination_epoch"],
        "canonical_baseline_sha256": session["canonical_baseline_sha256"],
        "program_revision": None,
        "explicit_no_program": True,
        "branch_id": None,
        "branch_revision": None,
        "strategy_id": None,
        "strategy_revision": None,
        "mission_id": session["mission_id"],
        "mission_revision": session["mission_revision"],
        "planned_session_digest": session["planned_session_digest"],
        "topology": "mission_support",
        "session_function": request.support_function,
        "ready_unit_digest": None,
        "support_function": request.support_function,
        "input_references": [deep_thaw(item) for item in request.input_references],
        "resolution_requirement_ref": deep_thaw(
            request.resolution_requirement_ref
        ),
        "context_manifest": deep_thaw(manifest),
        "context_manifest_sha256": request.composed_context.manifest.digest_sha256,
        "context_packet": {
            "profile": packet.profile,
            "renderer_contract_version": packet.renderer_contract_version,
            "sha256": packet.digest_sha256,
            "byte_length": len(packet.utf8_bytes),
            "media_type": "application/json",
            "encoding": "utf-8",
        },
        "prompt_input_assessment": deep_thaw(prompt_input_assessment),
        "prompt_input_assessment_sha256": prompt_input_assessment_sha256,
    }
    return {
        "context": context,
        "session": session,
        "reservations": [
            {
                "reservation_id": reservation_id,
                "session_id": request.session_id,
                "resource_kind": resource_kind,
                "amount": amount,
                "status": "reserved",
                "attempt_id": None,
            }
            for resource_kind, reservation_id, amount in request.resource_reservations
        ],
    }


def _require_existing_matches(
    snapshot: MissionRuntimeStoreSnapshot,
    request: BranchWorkSessionRequest,
    packet: ContextPacket,
    *,
    strategy: Mapping[str, Any],
    branch: Mapping[str, Any],
    mission: Mapping[str, Any],
    prompt_input_assessment: Mapping[str, Any],
    prompt_input_assessment_sha256: str,
) -> Mapping[str, Any] | None:
    document = snapshot.mission_bundle.document
    sessions = [
        item for item in document["sessions"] if item["session_id"] == request.session_id
    ]
    contexts = [
        item
        for item in document["contexts"]
        if item["context_id"]
        == request.composed_context.manifest.document["context_id"]
    ]
    wanted_reservation_ids = {
        reservation_id
        for _resource_kind, reservation_id, _amount in request.resource_reservations
    }
    reservations = [
        item
        for item in document["reservations"]
        if item["reservation_id"] in wanted_reservation_ids
    ]
    if not sessions and not contexts and not reservations:
        return None
    if (
        len(sessions) != 1
        or len(contexts) != 1
        or len(reservations) != len(request.resource_reservations)
    ):
        raise MissionRuntimeError(
            "mission_runtime_identity_collision",
            "request",
            "Context, Session, and reservations do not exist as one complete unit",
        )
    session, context = sessions[0], contexts[0]
    expected_reservations = [
        {
            "reservation_id": reservation_id,
            "session_id": request.session_id,
            "resource_kind": resource_kind,
            "amount": amount,
            "status": "reserved",
            "attempt_id": None,
        }
        for resource_kind, reservation_id, amount in request.resource_reservations
    ]
    reservations = sorted(
        reservations,
        key=lambda item: (item["resource_kind"], item["reservation_id"]),
    )
    expected_candidates = _current_branch_candidate_revisions(
        snapshot,
        str(branch["branch_id"]),
    )
    ready_unit = strategy["decision_capsule"]["selected_ready_unit"]
    assert ready_unit is not None
    exact = (
        canonical_json_bytes(context["context_manifest"])
        == canonical_json_bytes(request.composed_context.manifest.document)
        and context["context_manifest_sha256"]
        == request.composed_context.manifest.digest_sha256
        and context["context_packet"]["sha256"] == packet.digest_sha256
        and context["context_packet"]["byte_length"] == len(packet.utf8_bytes)
        and session["context_manifest_sha256"]
        == request.composed_context.manifest.digest_sha256
        and session["context_packet_sha256"] == packet.digest_sha256
        and session["context_packet_byte_length"] == len(packet.utf8_bytes)
        and session["context_renderer_contract_version"]
        == CONTEXT_RENDERER_CONTRACT_VERSION
        and canonical_json_bytes(context["prompt_input_assessment"])
        == canonical_json_bytes(prompt_input_assessment)
        and context["prompt_input_assessment_sha256"]
        == prompt_input_assessment_sha256
        and session["prompt_input_assessment_sha256"]
        == prompt_input_assessment_sha256
        and session["program_revision"] == request.program_revision
        and session["strategy_id"] == strategy["strategy_id"]
        and session["strategy_revision"] == strategy["revision"]
        and session["branch_id"] == branch["branch_id"]
        and session["branch_revision"] == branch["revision"]
        and session["mission_id"] == mission["mission_id"]
        and session["mission_revision"] == mission["revision"]
        and session["ready_unit_digest"] == strategy["decision_capsule_sha256"]
        and session["question"] == ready_unit["question"]
        and session["output_contract_sha256"]
        == ready_unit["output_contract_sha256"]
        and session["session_function"] == ready_unit["unit_kind"]
        and canonical_json_bytes(session["resolution_requirement_ref"])
        == canonical_json_bytes(ready_unit["resolution_requirement_ref"])
        and deep_thaw(session["candidate_revisions"]) == expected_candidates
        and session["explicit_no_candidate"] == (not expected_candidates)
        and session["requested_action"] == request.requested_action
        and canonical_json_bytes(session["attempt_policy"])
        == canonical_json_bytes(request.attempt_policy)
        and deep_thaw(session["execution_chain"]) == []
        and session["execution_chain_sha256"] == session_execution_chain_digest(())
        and canonical_json_bytes(reservations)
        == canonical_json_bytes(expected_reservations)
        and session["lifecycle"] in {"planned", "active"}
    )
    if not exact:
        raise MissionRuntimeError(
            "mission_runtime_identity_collision",
            "request",
            "existing Context/Session/reservation bytes differ from the request",
        )
    return session


def _require_existing_support_matches(
    snapshot: MissionRuntimeStoreSnapshot,
    request: MissionSupportSessionRequest,
    packet: ContextPacket,
    *,
    mission: Mapping[str, Any],
    authorization: Mapping[str, Any],
    output_contract_sha256: str,
    prompt_input_assessment: Mapping[str, Any],
    prompt_input_assessment_sha256: str,
) -> Mapping[str, Any] | None:
    document = snapshot.mission_bundle.document
    sessions = [
        item for item in document["sessions"] if item["session_id"] == request.session_id
    ]
    contexts = [
        item
        for item in document["contexts"]
        if item["context_id"]
        == request.composed_context.manifest.document["context_id"]
    ]
    wanted_reservation_ids = {
        reservation_id
        for _resource_kind, reservation_id, _amount in request.resource_reservations
    }
    reservations = [
        item
        for item in document["reservations"]
        if item["reservation_id"] in wanted_reservation_ids
    ]
    if not sessions and not contexts and not reservations:
        return None
    if (
        len(sessions) != 1
        or len(contexts) != 1
        or len(reservations) != len(request.resource_reservations)
    ):
        raise MissionRuntimeError(
            "mission_runtime_identity_collision",
            "request",
            "Context, Session, and reservations do not exist as one complete unit",
        )
    session, context = sessions[0], contexts[0]
    expected = _support_creation_payload(
        snapshot,
        request,
        packet,
        mission=mission,
        authorization=authorization,
        output_contract_sha256=output_contract_sha256,
        prompt_input_assessment=prompt_input_assessment,
        prompt_input_assessment_sha256=prompt_input_assessment_sha256,
    )
    expected_reservations = sorted(
        expected["reservations"],
        key=lambda item: (item["resource_kind"], item["reservation_id"]),
    )
    reservations = sorted(
        reservations,
        key=lambda item: (item["resource_kind"], item["reservation_id"]),
    )
    session_keys = tuple(
        key
        for key in expected["session"]
        if key
        not in {"revision", "lifecycle", "control_revision", "planned_session_digest"}
    )
    context_keys = tuple(
        key for key in expected["context"] if key != "planned_session_digest"
    )
    exact = (
        canonical_json_bytes(
            {key: deep_thaw(context[key]) for key in context_keys}
        )
        == canonical_json_bytes(
            {key: deep_thaw(expected["context"][key]) for key in context_keys}
        )
        and canonical_json_bytes(
            {key: deep_thaw(session[key]) for key in session_keys}
        )
        == canonical_json_bytes(
            {key: deep_thaw(expected["session"][key]) for key in session_keys}
        )
        and canonical_json_bytes(reservations)
        == canonical_json_bytes(expected_reservations)
        and session["lifecycle"] in {"planned", "active"}
    )
    if not exact:
        raise MissionRuntimeError(
            "mission_runtime_identity_collision",
            "request",
            "existing support Context/Session/reservation bytes differ from the request",
        )
    return session


def _activate_existing(
    store: WorkspaceStore,
    snapshot: MissionRuntimeStoreSnapshot,
    session: Mapping[str, Any],
    *,
    lease: WriterLease,
    actor: str,
) -> MissionRuntimeStoreSnapshot:
    if session["lifecycle"] == "active":
        return snapshot
    activated = activate_planned_session(
        snapshot.mission_bundle,
        str(session["session_id"]),
        expected_session_revision=int(session["revision"]),
    )
    if not activated.ok or activated.value is None:
        _raise_operation_failure(activated, "session_activation")
    parameters = {
        "session_id": session["session_id"],
        "expected_session_revision": session["revision"],
        "research_control_snapshot_sha256": snapshot.research_control.digest_sha256,
        "research_control_projection_sha256": (
            snapshot.research_control.projection.digest_sha256
        ),
    }
    issued = issue_mission_state_transition(
        snapshot.mission_bundle,
        activated.value,
        transition_kind=MissionTransitionKind.ACTIVATE_PLANNED_SESSION,
        parameters=parameters,
        research_control_snapshot=snapshot.research_control,
    )
    if not issued.ok or issued.value is None:
        _raise_operation_failure(issued, "session_activation")
    store.apply_mission_state_transition(
        issued.value,
        snapshot=snapshot,
        lease=lease,
        command_id=(
            f"mission-runtime.activate.{session['session_id']}."
            f"{session['planned_session_digest'][:16]}"
        ),
        actor=actor,
    )
    return store.read_mission_runtime_snapshot()


def _handoff(
    store: WorkspaceStore,
    adapter: Any,
    snapshot: MissionRuntimeStoreSnapshot,
    session_id: str,
) -> MissionSessionRuntimeHandoff:
    document = snapshot.mission_bundle.document
    sessions = [
        item for item in document["sessions"] if item["session_id"] == session_id
    ]
    if len(sessions) != 1:
        raise MissionRuntimeError(
            "mission_runtime_handoff_incomplete",
            "session_id",
            "does not identify one persisted Session",
        )
    session = sessions[0]
    contexts = [
        item
        for item in document["contexts"]
        if item["context_id"] == session["context_id"]
    ]
    if len(contexts) != 1:
        raise MissionRuntimeError(
            "mission_runtime_handoff_incomplete",
            "session.context_id",
            "does not identify one persisted Context",
        )
    context = contexts[0]
    reservations = sorted(
        (
            item
            for item in document["reservations"]
            if item["session_id"] == session_id
        ),
        key=lambda item: (item["resource_kind"], item["reservation_id"]),
    )
    if not reservations or len({item["reservation_id"] for item in reservations}) != len(
        reservations
    ):
        raise MissionRuntimeError(
            "mission_runtime_handoff_incomplete",
            "session.reservations",
            "does not bind one nonempty unique reservation vector",
        )
    if session_plan_digest(session) != session["planned_session_digest"]:
        raise MissionRuntimeError(
            "mission_runtime_handoff_incomplete",
            "session.planned_session_digest",
            "does not match the exact persisted Session plan",
        )
    if session["lifecycle"] != "active":
        raise MissionRuntimeError(
            "mission_runtime_handoff_incomplete",
            "session.lifecycle",
            "Session is not active",
        )
    record = BlobRecord(
        sha256=str(session["context_packet_sha256"]),
        length=int(session["context_packet_byte_length"]),
        media_type=str(context["context_packet"]["media_type"]),
        encoding=str(context["context_packet"]["encoding"]),
        logical_path=cas_relative_path(str(session["context_packet_sha256"])),
    )
    cas = EvidenceCAS(store.paths)
    cas.verify_record(record)
    packet_path = cas.path_for_digest(str(session["context_packet_sha256"]))
    try:
        packet_bytes = packet_path.read_bytes()
        packet = loads_strict_json_object(packet_bytes)
    except (OSError, UnicodeDecodeError, TypeError, ValueError) as exc:
        raise MissionRuntimeError(
            "mission_runtime_handoff_incomplete",
            "context_packet",
            f"persisted Context packet cannot be reconstructed: {exc}",
        ) from exc
    manifest = context["context_manifest"]
    authority = packet.get("authority_vector")
    sections = packet.get("sections")
    execution_contract = (
        sections.get("session_execution_contract")
        if isinstance(sections, Mapping)
        else None
    )
    selected_records = (
        sections.get("selected_records") if isinstance(sections, Mapping) else None
    )
    expected_partition = _live_selection_partition(
        manifest["inclusions"],
        manifest["omissions"],
        manifest["catalog_universe"],
        complete_applicable_attestation=str(
            manifest["catalog_partition_attestation"]
        ),
    )
    selection_partition_sha256 = hashlib.sha256(
        canonical_json_bytes(expected_partition)
    ).hexdigest()
    selected_inclusions = None
    semantic_records = []
    policy_records = []
    if isinstance(selected_records, list):
        try:
            selected_inclusions = [
                {
                    "reference": deep_thaw(item["reference"]),
                    "reason": item["reason"],
                }
                for item in selected_records
            ]
            semantic_records = [
                item
                for item in selected_records
                if item["reference"]["kind"] == "semantic_output_contract"
                and item["reference"]["identity"]
                == (
                    execution_contract.get("output_kind")
                    if isinstance(execution_contract, Mapping)
                    else None
                )
            ]
            policy_records = [
                item
                for item in selected_records
                if item["reference"]["kind"] == "context_execution_policy"
            ]
        except (KeyError, TypeError):
            selected_inclusions = None
    if (
        canonical_json_bytes(packet) != packet_bytes
        or hashlib.sha256(packet_bytes).hexdigest()
        != session["context_packet_sha256"]
        or len(packet_bytes) != session["context_packet_byte_length"]
        or packet.get("manifest_id") != context["context_id"]
        or packet.get("manifest_revision") != context["revision"]
        or packet.get("profile") != manifest["profile"]
        or packet.get("renderer_contract_version")
        != session["context_renderer_contract_version"]
        or not isinstance(authority, Mapping)
        or authority.get("context_source_sha256") != manifest["source_sha256"]
        or authority.get("context_catalog_sha256") != manifest["catalog_sha256"]
        or authority.get("context_assignment_sha256")
        != manifest["assignment_sha256"]
        or authority.get("context_selection_policy_sha256")
        != manifest["selection_policy_sha256"]
        or authority.get("semantic_contract_sha256")
        != manifest["semantic_contract_sha256"]
        or authority.get("context_manifest_sha256")
        != context["context_manifest_sha256"]
        or packet.get("included_references") != []
        or packet.get("omitted_references") != []
        or not isinstance(execution_contract, Mapping)
        or set(execution_contract) != _LIVE_SESSION_EXECUTION_CONTRACT_KEYS
        or selected_inclusions != deep_thaw(manifest["inclusions"])
        or sections.get("base_views") != []
        or sections.get("authored_selection_partition")
        != deep_thaw(expected_partition)
        or sections.get("intentional_omissions")
        != {
            "count": len(manifest["omissions"]),
            "selection_partition_sha256": selection_partition_sha256,
        }
        or sections.get("proof_guards", {}).get("required_control_references")
        != deep_thaw(manifest["required_control_references"])
        or sections.get("authority")
        != {
            "authority_class": "derived_read_only",
            "canonical_authority_vector_sha256": (
                _canonical_authority_vector_sha256(authority)
            ),
            "context_authority_vector_sha256": hashlib.sha256(
                canonical_json_bytes(authority)
            ).hexdigest(),
            "write_authority": "none",
            "mathematical_effect": "none",
        }
        or len(semantic_records) != 1
        or len(policy_records) != 1
        or not isinstance(policy_records[0].get("record"), Mapping)
        or execution_contract.get("output_schema_catalog_reference")
        != semantic_records[0]["reference"]
        or execution_contract.get("output_schema_sha256")
        != semantic_records[0]["record"].get("output_schema_sha256")
        or execution_contract.get("output_schema_repo_path")
        != semantic_records[0]["record"].get("output_schema_repo_path")
        or execution_contract.get("output_kind")
        != semantic_records[0]["record"].get("output_kind")
    ):
        raise MissionRuntimeError(
            "mission_runtime_handoff_incomplete",
            "context_packet",
            "persisted Context packet differs from its exact manifest or CAS binding",
        )
    (
        _prompt_assessment_authority,
        prompt_assessment,
        prompt_assessment_sha256,
    ) = _assess_exact_prompt(
        adapter,
        execution_policy=policy_records[0]["record"],
        prompt_digest=str(session["context_packet_sha256"]),
        prompt_bytes=packet_bytes,
    )
    if (
        canonical_json_bytes(prompt_assessment)
        != canonical_json_bytes(context["prompt_input_assessment"])
        or prompt_assessment_sha256
        != context["prompt_input_assessment_sha256"]
        or prompt_assessment_sha256
        != session["prompt_input_assessment_sha256"]
    ):
        raise MissionRuntimeError(
            "mission_runtime_prompt_assessment_stale",
            "context.prompt_input_assessment",
            "the persisted Session assessment differs from current exact provider truth",
        )
    expected_execution = {
        "project_id": snapshot.project_id,
        "mission_id": session["mission_id"],
        "mission_revision": session["mission_revision"],
        "session_id": session["session_id"],
        "session_revision": session["revision"],
        "context_id": session["context_id"],
        "context_revision": session["context_revision"],
        "session_function": session["session_function"],
        "input_references": deep_thaw(session["input_references"]),
        "output_contract_sha256": session["output_contract_sha256"],
        "output_kind": execution_contract["output_kind"],
        "output_schema_repo_path": semantic_records[0]["record"][
            "output_schema_repo_path"
        ],
        "output_schema_sha256": session["output_contract_sha256"],
        "output_schema_catalog_reference": semantic_records[0]["reference"],
        "response_instruction": SESSION_EXECUTION_RESPONSE_INSTRUCTION,
    }
    if any(
        execution_contract.get(key) != value
        for key, value in expected_execution.items()
    ):
        raise MissionRuntimeError(
            "mission_runtime_handoff_incomplete",
            "context_packet.session_execution_contract",
            "persisted Context packet differs from the exact Session plan",
        )
    eligibility = [
        item
        for item in snapshot.research_control.projection.payload[
            "session_eligibility"
        ]
        if item["session_id"] == session_id
    ]
    if len(eligibility) != 1:
        raise MissionRuntimeError(
            "mission_runtime_handoff_incomplete",
            "research_control.session_eligibility",
            "does not contain the exact active Session",
        )
    projected = eligibility[0]
    return MissionSessionRuntimeHandoff(
        project_id=snapshot.project_id,
        mission_id=str(session["mission_id"]),
        branch_id=(
            str(session["branch_id"]) if session["branch_id"] is not None else None
        ),
        strategy_id=(
            str(session["strategy_id"])
            if session["strategy_id"] is not None
            else None
        ),
        context_id=str(session["context_id"]),
        session_id=str(session["session_id"]),
        input_references=tuple(session["input_references"]),
        reservation_ids=tuple(str(item["reservation_id"]) for item in reservations),
        mission_bundle_sha256=snapshot.mission_bundle.digest_sha256,
        research_control_snapshot_sha256=snapshot.research_control.digest_sha256,
        research_control_projection_sha256=(
            snapshot.research_control.projection.digest_sha256
        ),
        context_manifest_sha256=str(session["context_manifest_sha256"]),
        context_packet_sha256=str(session["context_packet_sha256"]),
        context_packet_byte_length=int(session["context_packet_byte_length"]),
        prompt_input_assessment_sha256=str(
            session["prompt_input_assessment_sha256"]
        ),
        planned_session_digest=str(session["planned_session_digest"]),
        project_commit=snapshot.project_commit,
        root_digest=snapshot.root_digest,
        context_packet_path=packet_path,
        lifecycle=str(session["lifecycle"]),
        launch_eligible=bool(projected["launch_eligible"]),
        launch_ineligibility_reasons=tuple(
            projected["launch_ineligibility_reasons"]
        ),
    )


def reconcile_persisted_mission_session_handoff(
    store: WorkspaceStore,
    *,
    adapter: Any,
    lease: WriterLease,
    session_id: str,
    actor: str,
) -> MissionSessionRuntimeHandoff:
    """Recover one already-persisted Session without reacquiring Context authority."""

    if type(store) is not WorkspaceStore:
        raise TypeError("Mission recovery requires an exact WorkspaceStore")
    if not isinstance(session_id, str) or not session_id.strip():
        raise ValueError("Mission recovery Session identity must be non-empty")
    if not isinstance(actor, str) or not actor.strip():
        raise ValueError("Mission recovery actor must be non-empty")
    snapshot = store.read_mission_runtime_snapshot()
    sessions = [
        item
        for item in snapshot.mission_bundle.document["sessions"]
        if item["session_id"] == session_id
    ]
    if len(sessions) != 1:
        raise MissionRuntimeError(
            "mission_runtime_session_absent",
            "session_id",
            "does not identify one persisted Session",
        )
    session = sessions[0]
    if session["lifecycle"] not in {"planned", "active"}:
        raise MissionRuntimeError(
            "mission_runtime_handoff_incomplete",
            "session.lifecycle",
            "persisted recovery requires a planned or active Session",
        )
    snapshot = _activate_existing(
        store,
        snapshot,
        session,
        lease=lease,
        actor=actor,
    )
    return _handoff(store, adapter, snapshot, session_id)


def reconcile_branch_work_session_handoff(
    store: WorkspaceStore,
    *,
    adapter: Any,
    lease: WriterLease,
    canonical_snapshot: CanonicalStateSnapshot,
    projections: ProjectionBundle,
    request: BranchWorkSessionRequest,
    actor: str,
) -> MissionSessionRuntimeHandoff:
    """Create, resume, or read one exact Session without dispatching it."""

    if type(store) is not WorkspaceStore:
        raise TypeError("Mission continuation requires an exact WorkspaceStore")
    if type(request) is not BranchWorkSessionRequest:
        raise TypeError("Mission continuation requires BranchWorkSessionRequest")
    snapshot = store.read_mission_runtime_snapshot()
    if any(
        item["session_id"] == request.session_id
        for item in snapshot.mission_bundle.document["sessions"]
    ):
        return reconcile_persisted_mission_session_handoff(
            store,
            adapter=adapter,
            lease=lease,
            session_id=request.session_id,
            actor=actor,
        )
    strategy, branch, mission, authorization = _selected_topology(snapshot, request)
    (
        packet,
        _record,
        _path,
        prompt_assessment_authority,
        prompt_assessment,
        prompt_assessment_sha256,
    ) = _render_and_install_packet(
        store,
        adapter,
        snapshot,
        canonical_snapshot,
        projections,
        request,
        mission=mission,
        assignment={
            "session_function": strategy["decision_capsule"]["selected_ready_unit"][
                "unit_kind"
            ],
            "output_contract_sha256": strategy["decision_capsule"][
                "selected_ready_unit"
            ]["output_contract_sha256"],
        },
    )
    session = _require_existing_matches(
        snapshot,
        request,
        packet,
        strategy=strategy,
        branch=branch,
        mission=mission,
        prompt_input_assessment=prompt_assessment,
        prompt_input_assessment_sha256=prompt_assessment_sha256,
    )
    if session is None:
        payload = _creation_payload(
            snapshot,
            request,
            packet,
            strategy=strategy,
            branch=branch,
            mission=mission,
            authorization=authorization,
            prompt_input_assessment=prompt_assessment,
            prompt_input_assessment_sha256=prompt_assessment_sha256,
        )
        admitted_creation = validate_atomic_session_creation_against_research_control(
            payload,
            existing=snapshot.mission_bundle,
            control_snapshot=snapshot.research_control,
        )
        if not admitted_creation.ok or admitted_creation.value is None:
            _raise_operation_failure(admitted_creation, "session_creation")
        admitted_creation.value.verify_issued()
        creation = admitted_creation.value.creation
        after = apply_atomic_session_creation(
            snapshot.mission_bundle,
            creation,
        )
        if not after.ok or after.value is None:
            _raise_operation_failure(after, "session_creation")
        parameters = {
            "creation": deep_thaw(payload),
            "research_control_snapshot_sha256": snapshot.research_control.digest_sha256,
            "research_control_projection_sha256": (
                snapshot.research_control.projection.digest_sha256
            ),
        }
        issued = issue_mission_state_transition(
            snapshot.mission_bundle,
            after.value,
            transition_kind=MissionTransitionKind.CREATE_PLANNED_SESSION,
            parameters=parameters,
            research_control_snapshot=snapshot.research_control,
        )
        if not issued.ok or issued.value is None:
            _raise_operation_failure(issued, "session_creation")
        planned_digest = payload["session"]["planned_session_digest"]
        store.apply_mission_state_transition(
            issued.value,
            snapshot=snapshot,
            lease=lease,
            command_id=(
                f"mission-runtime.create.{request.session_id}."
                f"{planned_digest[:16]}"
            ),
            actor=actor,
            prompt_assessment_adapter=adapter,
            prompt_input_assessment=prompt_assessment_authority,
        )
        snapshot = store.read_mission_runtime_snapshot()
        session = next(
            item
            for item in snapshot.mission_bundle.document["sessions"]
            if item["session_id"] == request.session_id
        )
    snapshot = _activate_existing(
        store,
        snapshot,
        session,
        lease=lease,
        actor=actor,
    )
    return _handoff(store, adapter, snapshot, request.session_id)


def plan_and_activate_branch_work_session(
    store: WorkspaceStore,
    *,
    adapter: Any,
    lease: WriterLease,
    canonical_snapshot: CanonicalStateSnapshot,
    projections: ProjectionBundle,
    request: BranchWorkSessionRequest,
    actor: str,
) -> MissionSessionRuntimeHandoff:
    """Plan and activate one already-authored branch-work request idempotently."""

    return reconcile_branch_work_session_handoff(
        store,
        adapter=adapter,
        lease=lease,
        canonical_snapshot=canonical_snapshot,
        projections=projections,
        request=request,
        actor=actor,
    )


def reconcile_mission_support_session_handoff(
    store: WorkspaceStore,
    *,
    adapter: Any,
    lease: WriterLease,
    canonical_snapshot: CanonicalStateSnapshot,
    projections: ProjectionBundle,
    request: MissionSupportSessionRequest,
    actor: str,
) -> MissionSessionRuntimeHandoff:
    """Create, resume, or read one exact Mission-support Session without dispatch."""

    if type(store) is not WorkspaceStore:
        raise TypeError("Mission continuation requires an exact WorkspaceStore")
    if type(request) is not MissionSupportSessionRequest:
        raise TypeError("Mission continuation requires MissionSupportSessionRequest")
    snapshot = store.read_mission_runtime_snapshot()
    if any(
        item["session_id"] == request.session_id
        for item in snapshot.mission_bundle.document["sessions"]
    ):
        return reconcile_persisted_mission_session_handoff(
            store,
            adapter=adapter,
            lease=lease,
            session_id=request.session_id,
            actor=actor,
        )
    mission, authorization = _selected_support_topology(snapshot, request)
    if canonical_snapshot.repo_root is None:
        raise MissionRuntimeError(
            "mission_runtime_source_root_missing",
            "canonical_snapshot.repo_root",
            "is required to bind the exact semantic-output schema bytes",
        )
    expected_output_kind = _semantic_output_kind_for_session_function(
        request.support_function
    )
    output_kind = str(
        request.composed_context.assignment.document["semantic_output_kind"]
    )
    if output_kind != expected_output_kind:
        raise MissionRuntimeError(
            "mission_runtime_output_kind_mismatch",
            "request.composed_context.assignment.semantic_output_kind",
            "does not equal the one Session-function semantic-output contract",
        )
    try:
        contract = semantic_output_contract(canonical_snapshot.repo_root, output_kind)
    except MissionSemanticOutputError as exc:
        raise MissionRuntimeError(exc.code, exc.location, exc.message) from exc
    assignment = {
        "session_function": request.support_function,
        "output_contract_sha256": contract.schema_sha256,
    }
    (
        packet,
        _record,
        _path,
        prompt_assessment_authority,
        prompt_assessment,
        prompt_assessment_sha256,
    ) = _render_and_install_packet(
        store,
        adapter,
        snapshot,
        canonical_snapshot,
        projections,
        request,
        mission=mission,
        assignment=assignment,
    )
    session = _require_existing_support_matches(
        snapshot,
        request,
        packet,
        mission=mission,
        authorization=authorization,
        output_contract_sha256=contract.schema_sha256,
        prompt_input_assessment=prompt_assessment,
        prompt_input_assessment_sha256=prompt_assessment_sha256,
    )
    if session is None:
        payload = _support_creation_payload(
            snapshot,
            request,
            packet,
            mission=mission,
            authorization=authorization,
            output_contract_sha256=contract.schema_sha256,
            prompt_input_assessment=prompt_assessment,
            prompt_input_assessment_sha256=prompt_assessment_sha256,
        )
        admitted_creation = validate_atomic_session_creation_against_research_control(
            payload,
            existing=snapshot.mission_bundle,
            control_snapshot=snapshot.research_control,
        )
        if not admitted_creation.ok or admitted_creation.value is None:
            _raise_operation_failure(admitted_creation, "session_creation")
        admitted_creation.value.verify_issued()
        creation = admitted_creation.value.creation
        after = apply_atomic_session_creation(snapshot.mission_bundle, creation)
        if not after.ok or after.value is None:
            _raise_operation_failure(after, "session_creation")
        parameters = {
            "creation": deep_thaw(payload),
            "research_control_snapshot_sha256": snapshot.research_control.digest_sha256,
            "research_control_projection_sha256": (
                snapshot.research_control.projection.digest_sha256
            ),
        }
        issued = issue_mission_state_transition(
            snapshot.mission_bundle,
            after.value,
            transition_kind=MissionTransitionKind.CREATE_PLANNED_SESSION,
            parameters=parameters,
            research_control_snapshot=snapshot.research_control,
        )
        if not issued.ok or issued.value is None:
            _raise_operation_failure(issued, "session_creation")
        planned_digest = payload["session"]["planned_session_digest"]
        store.apply_mission_state_transition(
            issued.value,
            snapshot=snapshot,
            lease=lease,
            command_id=(
                f"mission-runtime.create.{request.session_id}."
                f"{planned_digest[:16]}"
            ),
            actor=actor,
            prompt_assessment_adapter=adapter,
            prompt_input_assessment=prompt_assessment_authority,
        )
        snapshot = store.read_mission_runtime_snapshot()
        session = next(
            item
            for item in snapshot.mission_bundle.document["sessions"]
            if item["session_id"] == request.session_id
        )
    snapshot = _activate_existing(
        store,
        snapshot,
        session,
        lease=lease,
        actor=actor,
    )
    return _handoff(store, adapter, snapshot, request.session_id)


def plan_and_activate_mission_support_session(
    store: WorkspaceStore,
    *,
    adapter: Any,
    lease: WriterLease,
    canonical_snapshot: CanonicalStateSnapshot,
    projections: ProjectionBundle,
    request: MissionSupportSessionRequest,
    actor: str,
) -> MissionSessionRuntimeHandoff:
    """Plan and activate one already-authored Mission-support request idempotently."""

    return reconcile_mission_support_session_handoff(
        store,
        adapter=adapter,
        lease=lease,
        canonical_snapshot=canonical_snapshot,
        projections=projections,
        request=request,
        actor=actor,
    )


__all__ = [
    "BranchWorkSessionRequest",
    "MissionSupportSessionRequest",
    "MissionRuntimeError",
    "MissionSessionRuntimeHandoff",
    "plan_and_activate_branch_work_session",
    "plan_and_activate_mission_support_session",
    "reconcile_branch_work_session_handoff",
    "reconcile_mission_support_session_handoff",
    "reconcile_persisted_mission_session_handoff",
]
