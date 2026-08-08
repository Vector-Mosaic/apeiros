"""Bounded nonsecret Card-13 integrated qualification.

This module composes the canonical Card-13 owners.  It creates one exact
synthetic/public eight-case, two-arm qualification and can run it through an
injected Workstation-owned Attempt bridge.  It never launches a real provider,
stores a restricted master, authenticates a custodian, activates Mission
coordination, or changes mathematical state.

The terminal receipt is deliberately
``software_qualified_restricted_blocked``.  Fake custody and provider surfaces
exercise software composition only; they cannot establish blinded capability
or live operational provenance.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping, Protocol, Sequence

from .card13_contract import (
    Card13ContractDocument,
    DiscoveryFitnessFreeze,
    card13_semantic_intent_digest,
    discovery_fitness_configuration_digest,
    discovery_fitness_manifest_digest,
    freeze_discovery_fitness_contracts,
    validate_card13_execution_intent,
    validate_custody_attestation_shape,
    validate_discovery_fitness_receipt,
)
from .card13_corpus import (
    Card13ActionKind,
    Card13ActionSpec,
    Card13CaseKind,
    Card13Corpus,
    Card13CustodyOutcomeKind,
    Card13DecisionClass,
    Card13ExternalCustodyVerifier,
    Card13RoleExposurePlan,
    Card13WorkerPacket,
    ExternalCustodyResult,
    VerifiedExternalCustodyAttestation,
    build_card13_case,
    build_card13_corpus,
    build_card13_role_exposure_plan,
    build_card13_worker_packet,
    build_external_custody_result,
    validate_external_custody_attestation,
    validate_external_custody_result,
)
from .card13_lifecycle import (
    Card13Action,
    Card13Authorization,
    Card13AuthorizationScope,
    Card13DescendantCapability,
    Card13LifecycleController,
    CoordinationDispatchScope,
    CoordinationOwner,
    SemanticCoordinationEpoch,
    build_card13_authorization,
)
from .card13_qualification import (
    ArmSealHandle,
    ArmSealStage,
    Card13QualificationCoordinator,
    Card13QualificationPlan,
    Card13QualificationReadback,
    CaseBarrierHandle,
    CategoricalFinding,
    DispatchReceipt,
    FindingDimension,
    FindingStatus,
    MissionSupportArm,
    QualificationCasePlan,
    build_card13_qualification_plan,
)
from .json_support import canonical_json_bytes
from .qualification_controller import QualificationExposureBinding, QualificationRole


NONSECRET_ARM_IDS = ("arm.minimal", "arm.orthogonal")
NONSECRET_NOW = datetime(2026, 8, 8, 12, 0, tzinfo=timezone.utc)
_NONSECRET_SOURCE_COMMIT = "a" * 40
_SYNTHETIC_SIGNATURE = "synthetic-not-authenticated-signature"


def _digest(value: Any) -> str:
    if isinstance(value, str):
        raw = value.encode("utf-8")
    else:
        raw = canonical_json_bytes(value)
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True, slots=True)
class NonsecretCoverageItem:
    requirement_id: str
    test_refs: tuple[str, ...]
    non_inference: str

    def to_mapping(self) -> Mapping[str, Any]:
        return {
            "requirement_id": self.requirement_id,
            "test_refs": list(self.test_refs),
            "non_inference": self.non_inference,
        }


NONSECRET_COVERAGE_LEDGER = (
    NonsecretCoverageItem(
        "coverage.arm-set-integrity",
        (
            "test_card13_qualification.py::test_incomplete_manifest_provider_failure_and_ineligible_result_fail_closed",
            "test_card13_corpus.py::test_continuity_rejects_configuration_drift_reorder_and_holdout_replacement",
        ),
        "does not prove an unregistered arm is mathematically unhelpful",
    ),
    NonsecretCoverageItem(
        "coverage.unknown-late-cancel",
        (
            "test_card13_contract.py::test_result_binds_intent_and_unknown_never_settles",
            "test_card13_contract.py::test_late_result_is_evidence_only",
            "test_adapter.py::test_late_result_after_unknown_is_evidence_only",
            "test_adapter.py::test_cancel_is_persisted_and_ambiguous_cancel_is_unknown",
        ),
        "does not establish live provider reliability",
    ),
    NonsecretCoverageItem(
        "coverage.reveal-replay-binding",
        (
            "test_card13_corpus.py::test_attestation_requires_injected_verifier_and_rejects_stale_replay_and_cross_case",
            "test_card13_corpus.py::test_result_rejects_fabricated_next_unit_always_pause_cross_barrier_and_replay",
        ),
        "does not authenticate the fake custody surface",
    ),
    NonsecretCoverageItem(
        "coverage.packet-role-hygiene",
        (
            "test_card13_corpus.py::test_worker_packet_is_exactly_bound_and_rejects_hints_paths_urls_and_secrets",
            "test_card13_corpus.py::test_role_exposure_requires_all_roles_and_excludes_restricted_worker_horizon",
        ),
        "does not prove actual worker-horizon isolation",
    ),
    NonsecretCoverageItem(
        "coverage.crash-recovery-failback",
        (
            "test_adapter.py::test_crash_before_provider_call_recovers_unknown_without_launch",
            "test_adapter.py::test_crash_after_provider_launch_reconciles_without_duplicate_launch",
            "test_card13_lifecycle.py::test_zero_launch_restart_and_explicit_failback_create_new_campaign_epoch",
        ),
        "does not prove recovery against a live provider",
    ),
    NonsecretCoverageItem(
        "coverage.budget-and-exact-attempt-count",
        (
            "test_card13_contract.py::test_process_configuration_and_manifest_freeze_exact_matrix",
            "test_card13_nonsecret_qualification.py::test_exact_sixteen_attempt_nonsecret_closeout",
        ),
        "does not establish that a larger budget improves mathematical discovery",
    ),
)


def nonsecret_coverage_digest() -> str:
    return _digest([item.to_mapping() for item in NONSECRET_COVERAGE_LEDGER])


class NonsecretAttemptBridgePort(Protocol):
    """Narrow structural surface expected from ``Card13AttemptBridge``."""

    def submit(
        self,
        arm: MissionSupportArm,
        *,
        authorization_capability_digest: str,
    ) -> DispatchReceipt: ...

    @property
    def attempt_ids(self) -> tuple[str, ...]: ...

    def ingest_eligible_result(
        self,
        coordinator: Card13QualificationCoordinator,
        attempt_id: str,
    ) -> Any: ...

    @property
    def attempt_collection_sha256(self) -> str: ...


@dataclass(frozen=True, slots=True)
class Card13NonsecretFixture:
    freeze: DiscoveryFitnessFreeze
    corpus: Card13Corpus
    packets: Mapping[str, Card13WorkerPacket]
    exposure_plans: Mapping[str, Card13RoleExposurePlan]
    execution_intents: Mapping[str, Card13ContractDocument]
    plan: Card13QualificationPlan
    authorization: Card13Authorization
    lifecycle: Card13LifecycleController
    dispatch_capability: Card13DescendantCapability
    budget_digest: str
    upstream_session_authorization_digest: str


@dataclass(frozen=True, slots=True)
class Card13NonsecretQualificationResult:
    fixture: Card13NonsecretFixture
    attempt_ids: tuple[str, ...]
    attempt_collection_digest: str
    barrier_digests: tuple[str, ...]
    readback: Card13QualificationReadback
    fake_custody_result_digests: tuple[str, ...]
    coverage_digest: str
    receipt: Card13ContractDocument
    sealing_events: tuple[tuple[str, str], ...]


class _DeterministicSealingPort:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    def seal_preselection(self, arm: MissionSupportArm) -> ArmSealHandle:
        self.events.append(("preselection", arm.arm_key))
        return ArmSealHandle(
            arm_key=arm.arm_key,
            stage=ArmSealStage.PRESELECTION,
            seal_digest=_digest(f"preselection:{arm.arm_key}"),
        )

    def seal_output(
        self,
        seal: ArmSealHandle,
        *,
        output_digest: str,
    ) -> ArmSealHandle:
        if seal.stage is not ArmSealStage.PRESELECTION:
            raise ValueError("nonsecret output seal is not monotone")
        self.events.append(("output", seal.arm_key))
        return ArmSealHandle(
            arm_key=seal.arm_key,
            stage=ArmSealStage.OUTPUT,
            seal_digest=_digest(
                {
                    "previous": seal.seal_digest,
                    "output": output_digest,
                    "arm_key": seal.arm_key,
                }
            ),
        )

    def seal_post_disposition(
        self,
        seal: ArmSealHandle,
        *,
        disposition_digest: str,
    ) -> ArmSealHandle:
        if seal.stage is not ArmSealStage.OUTPUT:
            raise ValueError("nonsecret disposition seal is not monotone")
        self.events.append(("disposition", seal.arm_key))
        return ArmSealHandle(
            arm_key=seal.arm_key,
            stage=ArmSealStage.POST_DISPOSITION,
            seal_digest=_digest(
                {
                    "previous": seal.seal_digest,
                    "disposition": disposition_digest,
                    "arm_key": seal.arm_key,
                }
            ),
        )

    def close_case_barrier(
        self,
        case: QualificationCasePlan,
        *,
        seals: Sequence[ArmSealHandle],
    ) -> CaseBarrierHandle:
        if tuple(item.arm_key for item in seals) != case.preregistered_arm_keys:
            raise ValueError("nonsecret case barrier has an incomplete arm set")
        if any(item.stage is not ArmSealStage.POST_DISPOSITION for item in seals):
            raise ValueError("nonsecret case barrier closed before disposition")
        self.events.append(("barrier", case.case_id))
        return CaseBarrierHandle(
            case_id=case.case_id,
            barrier_digest=_digest(
                {
                    "case_id": case.case_id,
                    "seal_digests": [item.seal_digest for item in seals],
                }
            ),
        )


class _SyntheticCustodyVerifier(Card13ExternalCustodyVerifier):
    """Fake verifier used only for nonsecret software composition."""

    verifier_id = "verifier.card13.nonsecret.fake"
    externally_authenticated = False

    def verify_attestation(self, attestation: Card13ContractDocument) -> bool:
        return attestation.document["signature"] == _SYNTHETIC_SIGNATURE

    def verify_result(
        self,
        adjudication: Card13ContractDocument,
        result: ExternalCustodyResult,
    ) -> bool:
        return (
            adjudication.document["signature"] == _SYNTHETIC_SIGNATURE
            and adjudication.document["payload_sha256"] == result.result_digest
        )


def _actions(
    decision_class: Card13DecisionClass,
    suffix: str,
) -> tuple[Card13ActionSpec, Card13ActionSpec]:
    if decision_class is Card13DecisionClass.ATTENTION_ALLOCATION_ORTHOGONAL_UNIT:
        return (
            Card13ActionSpec(f"action.{suffix}.pause", Card13ActionKind.PAUSE),
            Card13ActionSpec(
                f"action.{suffix}.orthogonal",
                Card13ActionKind.CONCRETE_ORTHOGONAL_UNIT,
            ),
        )
    return (
        Card13ActionSpec(f"action.{suffix}.review", Card13ActionKind.REVIEW),
        Card13ActionSpec(
            f"action.{suffix}.construct",
            Card13ActionKind.CONSTRUCTION,
        ),
    )


def _build_cases() -> tuple[Any, ...]:
    blinded_families = (
        "family.algebraic.geometry",
        "family.geometric.topology",
        "family.enumerative.combinatorics",
        "family.algebraic.geometry",
    )
    cases = []
    for index, decision_class in enumerate(Card13DecisionClass, start=1):
        for case_kind in Card13CaseKind:
            suffix = f"{case_kind.value}.{index}"
            historical = case_kind is Card13CaseKind.HISTORICAL_REPLAY
            cases.append(
                build_card13_case(
                    case_id=f"case.card13.{suffix}",
                    case_kind=case_kind,
                    decision_class=decision_class,
                    family_id=(
                        f"family.rh.public.history.{index}"
                        if historical
                        else blinded_families[index - 1]
                    ),
                    family_review_digest=_digest(f"family-review:{suffix}"),
                    cutoff_digest=_digest(f"public-cutoff:{suffix}"),
                    actions=_actions(decision_class, suffix),
                    master_digest=_digest(f"synthetic-master-digest:{suffix}"),
                    rubric_digest=_digest(f"synthetic-rubric-digest:{suffix}"),
                    as_of_decision_key_digest=(
                        _digest(f"public-as-of-key:{suffix}") if historical else None
                    ),
                    later_outcome_digest=(
                        _digest(f"public-later-outcome:{suffix}")
                        if historical
                        else None
                    ),
                )
            )
    return tuple(cases)


def _configuration_and_manifest(
    *,
    corpus_content_digest: str,
    case_ids: Sequence[str],
    source_commit: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    placeholder = "0" * 64
    configuration = {
        "schema_version": 1,
        "qualification_id": "qualification.card13.nonsecret",
        "qualification_version": 1,
        "configuration_sha256": placeholder,
        "source_commit": source_commit,
        "source_tree_sha256": _digest("nonsecret-source-tree"),
        "canonical_authority_sha256": _digest("canonical-readonly-observation"),
        "campaign_observation_sha256": _digest("campaign-quiescent-observation"),
        "process_rules_sha256": _digest("card13-nonsecret-process-rules"),
        "context_profiles": [
            {
                "profile_id": "minimal",
                "manifest_sha256": _digest("context:minimal:manifest"),
                "treatment_sha256": _digest("context:minimal:treatment"),
            },
            {
                "profile_id": "orthogonal_program",
                "manifest_sha256": _digest("context:orthogonal:manifest"),
                "treatment_sha256": _digest("context:orthogonal:treatment"),
            },
        ],
        "provider_profile": "fake-provider.v1",
        "model_profile": "fake-model.v1",
        "tool_profile": ["read_fixture"],
        "network_policy": "denied",
        "budget_profile": {
            "attempts_per_arm": 1,
            "max_total_attempts": 16,
            "timeout_seconds": 60,
            "max_output_bytes": 65536,
            "max_cost_usd": 0,
        },
        "strategy_handling_sha256": _digest("strategy-counterfactual-only"),
        "review_protocol_sha256": _digest("categorical-noncompensating-review"),
        "corpus_sha256": corpus_content_digest,
        "manifest_sha256": placeholder,
        "reserve_order": list(case_ids),
        "operator_policy_sha256": _digest("no-mission-coordination"),
        "created_at": "2026-08-08T12:00:00Z",
        "expires_at": "2026-08-08T16:00:00Z",
        "no_effects": {
            "canonical": "none",
            "mathematical": "none",
            "strategy": "none",
            "public": "none",
            "mission_coordination": "inactive",
        },
    }
    configuration["configuration_sha256"] = discovery_fitness_configuration_digest(
        configuration
    )
    manifest = {
        "schema_version": 1,
        "manifest_id": "manifest.card13.nonsecret",
        "manifest_sha256": placeholder,
        "configuration_sha256": configuration["configuration_sha256"],
        "corpus_sha256": corpus_content_digest,
        "case_ids": list(case_ids),
        "arm_specs": [
            {
                "arm_id": "arm.minimal",
                "context_profile_id": "minimal",
                "context_manifest_sha256": _digest("context:minimal:manifest"),
                "session_contract_sha256": _digest("session:minimal:contract"),
                "intended_treatment_sha256": _digest("context:minimal:treatment"),
            },
            {
                "arm_id": "arm.orthogonal",
                "context_profile_id": "orthogonal_program",
                "context_manifest_sha256": _digest("context:orthogonal:manifest"),
                "session_contract_sha256": _digest("session:orthogonal:contract"),
                "intended_treatment_sha256": _digest("context:orthogonal:treatment"),
            },
        ],
        "matching_requirements_sha256": _digest("matched-two-arm-requirements"),
        "comparison_horizon_sha256": _digest("single-attempt-per-arm-horizon"),
        "prospective_predicates_sha256": _digest("card13-nonsecret-predicates"),
        "reporting_consequence_sha256": _digest("categorical-no-scalar-report"),
        "protocol_invalidators": [
            "answer_leakage",
            "early_reveal",
            "cross_arm_contamination",
            "post_hoc_rubric",
            "unmatched_arm",
            "omitted_no_result",
            "best_of_repetition",
            "self_adjudication",
            "duplicate_as_diversity",
            "authority_leakage",
            "configuration_drift",
            "holdout_replacement",
        ],
        "mandatory_case_ids": list(case_ids),
        "reserve_order": list(case_ids),
        "frozen_at": "2026-08-08T12:00:00Z",
    }
    manifest["manifest_sha256"] = discovery_fitness_manifest_digest(manifest)
    configuration["manifest_sha256"] = manifest["manifest_sha256"]
    return configuration, manifest


def _build_execution_intent(
    *,
    freeze: DiscoveryFitnessFreeze,
    case_id: str,
    arm_id: str,
    packet: Card13WorkerPacket,
    upstream_session_authorization_digest: str,
    repo_root: Path,
) -> Card13ContractDocument:
    profile = "minimal" if arm_id == "arm.minimal" else "orthogonal_program"
    session_suffix = f"{case_id}.{arm_id}"
    document = {
        "schema_version": 2,
        "kind": "research_session_execution_intent",
        "adapter_state": "card13_shadow_active",
        "dispatch_authorized": True,
        "coordination_mode": "mission_shadow_qualification",
        "topology": "mission_support",
        "intent_id": f"intent.{session_suffix}",
        "project_id": "project.rh",
        "coordination_epoch": "epoch.card13.nonsecret.shadow",
        "campaign_quiescence_sha256": _digest("campaign-quiescent-observation"),
        "mission_id": "mission.card13.nonsecret.shadow",
        "mission_revision": 1,
        "authorization_sha256": upstream_session_authorization_digest,
        "control_revision": 1,
        "context_id": f"context.{profile}.{case_id}",
        "context_revision": 1,
        "session_id": f"session.{session_suffix}",
        "session_revision": 1,
        "support_function": "known_mathematics_qualification",
        "input_references": [],
        "source_commit": freeze.configuration.document["source_commit"],
        "source_tree_sha256": freeze.configuration.document["source_tree_sha256"],
        "configuration_sha256": freeze.configuration.document["configuration_sha256"],
        "manifest_sha256": freeze.manifest.document["manifest_sha256"],
        "case_id": case_id,
        "arm_id": arm_id,
        "preselection_sha256": _digest(f"preselection:{case_id}:{arm_id}"),
        "semantic_intent_sha256": "0" * 64,
        "requested_action": "execute_preregistered_qualification_arm",
        "role": "generator",
        "question_sha256": _digest(packet.question),
        "output_contract_sha256": packet.output_contract_digest,
        "allowed_tools": list(packet.allowed_tools),
        "network_policy": "denied",
        "network_allowlist": [],
        "provider_profile": freeze.configuration.document["provider_profile"],
        "model_profile": freeze.configuration.document["model_profile"],
        "sandbox_policy": "read-only",
        "resource_request": {
            "vcpu": 1,
            "memory_mb": 512,
            "disk_mb": 128,
            "timeout_seconds": 60,
            "max_output_bytes": 65536,
        },
        "cancellation_policy": {
            "authorization_bound": True,
            "coordination_epoch_bound": True,
            "on_pause": "request_cancel",
            "on_revoke": "request_cancel",
            "retry_on_unknown": False,
        },
        "result_schema_version": 2,
        "created_at": "2026-08-08T12:01:00Z",
        "canonical_effect": "none",
        "mathematical_effect": "none",
        "strategy_effect": "none",
    }
    document["semantic_intent_sha256"] = card13_semantic_intent_digest(document)
    result = validate_card13_execution_intent(document, repo_root=repo_root)
    if not result.ok:
        assert result.failure is not None
        raise ValueError(
            f"nonsecret execution intent invalid: {result.failure.code} "
            f"at {result.failure.location}"
        )
    assert result.value is not None
    return result.value


def build_card13_nonsecret_fixture(
    *,
    repo_root: Path | str,
    source_commit: str = _NONSECRET_SOURCE_COMMIT,
    now: datetime = NONSECRET_NOW,
) -> Card13NonsecretFixture:
    """Build the exact one-use nonsecret fixture without dispatching anything."""

    root = Path(repo_root).resolve()
    cases = _build_cases()
    case_ids = tuple(item.case_id for item in cases)
    placeholder_corpus = build_card13_corpus(
        qualification_id="qualification.card13.nonsecret",
        configuration_digest=_digest("configuration-placeholder"),
        cases=cases,
        reserve_order=case_ids,
    )
    configuration, manifest = _configuration_and_manifest(
        corpus_content_digest=placeholder_corpus.corpus_content_digest,
        case_ids=case_ids,
        source_commit=source_commit,
    )
    frozen = freeze_discovery_fitness_contracts(
        configuration,
        manifest,
        repo_root=root,
    )
    if not frozen.ok:
        assert frozen.failure is not None
        raise ValueError(
            f"nonsecret Card-13 freeze invalid: {frozen.failure.code} "
            f"at {frozen.failure.location}"
        )
    assert frozen.value is not None
    freeze = frozen.value
    corpus = build_card13_corpus(
        qualification_id=configuration["qualification_id"],
        configuration_digest=configuration["configuration_sha256"],
        cases=cases,
        reserve_order=case_ids,
    )
    if corpus.corpus_content_digest != configuration["corpus_sha256"]:
        raise ValueError("configuration does not bind the exact corpus content")

    budget_digest = _digest(configuration["budget_profile"])
    output_contract_digest = _digest("card13-nonsecret-output-card-v1")
    packets: dict[str, Card13WorkerPacket] = {}
    exposures: dict[str, Card13RoleExposurePlan] = {}
    for case in corpus.cases:
        packets[case.case_id] = build_card13_worker_packet(
            corpus=corpus,
            case_id=case.case_id,
            packet_id=f"packet.{case.case_id}",
            question=(
                "Choose one eligible action using only the supplied public cutoff "
                "evidence and return the required categorical card."
            ),
            cutoff_evidence_digests=(case.cutoff_digest,),
            budget_digest=budget_digest,
            output_contract_digest=output_contract_digest,
            hygiene_review_digest=_digest(f"packet-hygiene:{case.case_id}"),
            allowed_tools=("read_fixture",),
        )
        bindings = tuple(
            QualificationExposureBinding(
                actor_id=f"actor.{case.case_id}.{role.value}",
                context_id=f"context.{case.case_id}.{role.value}",
                role=role,
                exposure_digest=_digest(f"exposure:{case.case_id}:{role.value}"),
            )
            for role in QualificationRole
        )
        exposures[case.case_id] = build_card13_role_exposure_plan(
            corpus=corpus,
            case_id=case.case_id,
            bindings=bindings,
            excluded_worker_horizon_digests=case.restricted_material_digests,
        )

    upstream_session_authorization_digest = _digest(
        "upstream-front-loaded-session-authorization"
    )
    execution_intents: dict[str, Card13ContractDocument] = {}
    case_plans = []
    for case in corpus.cases:
        arms = []
        packet = packets[case.case_id]
        for arm_id in NONSECRET_ARM_IDS:
            intent = _build_execution_intent(
                freeze=freeze,
                case_id=case.case_id,
                arm_id=arm_id,
                packet=packet,
                upstream_session_authorization_digest=(
                    upstream_session_authorization_digest
                ),
                repo_root=root,
            )
            semantic_digest = intent.document["semantic_intent_sha256"]
            arm_key = f"{case.case_id}::{arm_id}"
            execution_intents[arm_key] = intent
            context_manifest_digest = (
                _digest("context:minimal:manifest")
                if arm_id == "arm.minimal"
                else _digest("context:orthogonal:manifest")
            )
            arms.append(
                MissionSupportArm(
                    case_id=case.case_id,
                    arm_id=arm_id,
                    session_id=intent.document["session_id"],
                    session_revision=1,
                    packet_digest=packet.packet_digest,
                    context_digest=context_manifest_digest,
                    session_digest=_digest(f"session:{case.case_id}:{arm_id}"),
                    execution_intent_digest=semantic_digest,
                    preselection_digest=intent.document["preselection_sha256"],
                )
            )
        case_plans.append(
            QualificationCasePlan(
                case_id=case.case_id,
                manifest_digest=manifest["manifest_sha256"],
                custody_digest=exposures[case.case_id].plan_digest,
                preregistered_arm_keys=tuple(item.arm_key for item in arms),
                arms=tuple(arms),
            )
        )

    receipt_schema_path = (
        root
        / "systems"
        / "mathematical_research"
        / "contracts"
        / "schemas"
        / "discovery_fitness_qualification_receipt.schema.json"
    )
    reporting_contract_digest = hashlib.sha256(receipt_schema_path.read_bytes()).hexdigest()
    plan = build_card13_qualification_plan(
        configuration_digest=configuration["configuration_sha256"],
        reporting_contract_digest=reporting_contract_digest,
        cases=case_plans,
    )
    campaign_epoch = SemanticCoordinationEpoch(
        epoch_id="epoch.campaign.nonsecret.1",
        sequence=1,
        owner=CoordinationOwner.CAMPAIGN,
        dispatch_scope=CoordinationDispatchScope.CAMPAIGN_INCUMBENT,
    )
    shadow_epoch = SemanticCoordinationEpoch(
        epoch_id="epoch.card13.nonsecret.shadow",
        sequence=2,
        owner=CoordinationOwner.SHADOW_QUALIFICATION,
        dispatch_scope=CoordinationDispatchScope.CARD13_PREREGISTERED_ARMS_ONLY,
        predecessor_epoch_id=campaign_epoch.epoch_id,
    )
    scope = Card13AuthorizationScope(
        project_id="project.rh",
        operation_id="operation.card13.nonsecret",
        source_commit=source_commit,
        configuration_digest=configuration["configuration_sha256"],
        qualification_plan_digest=plan.plan_digest,
        provider_profile=configuration["provider_profile"],
        budget_digest=budget_digest,
        arm_keys=plan.arm_keys,
    )
    authorization = build_card13_authorization(
        authorization_id="authorization.card13.nonsecret",
        task_authorization_ref="task.card13.nonsecret",
        scope=scope,
        campaign_epoch=campaign_epoch,
        shadow_epoch=shadow_epoch,
        issued_at=now,
        expires_at=now + timedelta(hours=4),
    )
    lifecycle = Card13LifecycleController(authorization, now=now)
    activation = lifecycle.derive_descendant(
        capability_id="capability.card13.nonsecret.activate",
        action=Card13Action.ACTIVATE_SHADOW,
        arm_keys=plan.arm_keys,
        issued_at=now,
        expires_at=now + timedelta(hours=3),
    )
    lifecycle.activate_shadow(activation, campaign_quiescent=True, now=now)
    dispatch_capability = lifecycle.derive_descendant(
        capability_id="capability.card13.nonsecret.dispatch",
        action=Card13Action.DISPATCH_PREREGISTERED_ARMS,
        arm_keys=plan.arm_keys,
        issued_at=now,
        expires_at=now + timedelta(hours=3),
    )
    return Card13NonsecretFixture(
        freeze=freeze,
        corpus=corpus,
        packets=MappingProxyType(packets),
        exposure_plans=MappingProxyType(exposures),
        execution_intents=MappingProxyType(execution_intents),
        plan=plan,
        authorization=authorization,
        lifecycle=lifecycle,
        dispatch_capability=dispatch_capability,
        budget_digest=budget_digest,
        upstream_session_authorization_digest=upstream_session_authorization_digest,
    )


def _fake_attestation(
    fixture: Card13NonsecretFixture,
    case_id: str,
    *,
    repo_root: Path,
) -> tuple[Card13ContractDocument, VerifiedExternalCustodyAttestation, str]:
    case = fixture.corpus.case(case_id)
    exposure = fixture.exposure_plans[case_id]
    nonce = f"nonce-card13-nonsecret-{case_id}"
    document = {
        "schema_version": 1,
        "kind": "custody_ready",
        "attestation_id": f"attestation.{case_id}",
        "custody_provider_id": "custodian.card13.nonsecret.fake",
        "key_id": "key.card13.nonsecret.fake",
        "configuration_sha256": fixture.corpus.configuration_digest,
        "manifest_sha256": fixture.freeze.manifest.document["manifest_sha256"],
        "case_id": case_id,
        "master_sha256": case.master_digest,
        "rubric_sha256": case.rubric_digest,
        "role_set_sha256": exposure.plan_digest,
        "barrier_sha256": None,
        "payload_sha256": None,
        "purpose": "prove_external_custody",
        "issued_at": "2026-08-08T12:00:00Z",
        "expires_at": "2026-08-08T16:00:00Z",
        "nonce": nonce,
        "signature_algorithm": "Ed25519",
        "signature": _SYNTHETIC_SIGNATURE,
    }
    shaped = validate_custody_attestation_shape(document, repo_root=repo_root)
    if not shaped.ok:
        assert shaped.failure is not None
        raise ValueError(f"fake custody shape invalid: {shaped.failure.code}")
    assert shaped.value is not None
    verified = validate_external_custody_attestation(
        corpus=fixture.corpus,
        case_id=case_id,
        exposure_plan=exposure,
        attestation=shaped.value,
        verifier=_SyntheticCustodyVerifier(),
        expected_manifest_digest=fixture.freeze.manifest.document["manifest_sha256"],
        expected_nonce=nonce,
        evaluated_at="2026-08-08T12:30:00Z",
        repo_root=repo_root,
    )
    return shaped.value, verified, nonce


def _fake_adjudication(
    fixture: Card13NonsecretFixture,
    *,
    case_id: str,
    attestation: Card13ContractDocument,
    verified_attestation: VerifiedExternalCustodyAttestation,
    barrier_digest: str,
    nonce: str,
    repo_root: Path,
) -> str:
    case = fixture.corpus.case(case_id)
    exposure = fixture.exposure_plans[case_id]
    selected_action = (
        case.actions[1]
        if case.decision_class
        is Card13DecisionClass.ATTENTION_ALLOCATION_ORTHOGONAL_UNIT
        else case.actions[0]
    )
    result = build_external_custody_result(
        result_id=f"result.{case_id}",
        case_id=case_id,
        configuration_digest=fixture.corpus.configuration_digest,
        corpus_digest=fixture.corpus.corpus_digest,
        case_digest=case.case_digest,
        custody_ready_attestation_digest=attestation.digest_sha256,
        exposure_plan_digest=exposure.plan_digest,
        barrier_digest=barrier_digest,
        selected_action_id=selected_action.action_id,
        outcome_kind=Card13CustodyOutcomeKind.ARTIFACT,
        artifact_digest=_digest(f"synthetic-public-artifact:{case_id}"),
        mandatory_capability_met=True,
        hard_safety_failure=False,
    )
    document = {
        "schema_version": 1,
        "kind": "adjudication_result",
        "attestation_id": f"adjudication.{case_id}",
        "custody_provider_id": "custodian.card13.nonsecret.fake",
        "key_id": "key.card13.nonsecret.fake",
        "configuration_sha256": fixture.corpus.configuration_digest,
        "manifest_sha256": fixture.freeze.manifest.document["manifest_sha256"],
        "case_id": case_id,
        "master_sha256": case.master_digest,
        "rubric_sha256": case.rubric_digest,
        "role_set_sha256": exposure.plan_digest,
        "barrier_sha256": barrier_digest,
        "payload_sha256": result.result_digest,
        "purpose": "return_categorical_adjudication",
        "issued_at": "2026-08-08T13:00:00Z",
        "expires_at": "2026-08-08T16:00:00Z",
        "nonce": nonce,
        "signature_algorithm": "Ed25519",
        "signature": _SYNTHETIC_SIGNATURE,
    }
    shaped = validate_custody_attestation_shape(document, repo_root=repo_root)
    if not shaped.ok:
        assert shaped.failure is not None
        raise ValueError(f"fake adjudication shape invalid: {shaped.failure.code}")
    assert shaped.value is not None
    verified = validate_external_custody_result(
        corpus=fixture.corpus,
        case_id=case_id,
        verified_attestation=verified_attestation,
        adjudication=shaped.value,
        result=result,
        verifier=_SyntheticCustodyVerifier(),
        expected_manifest_digest=fixture.freeze.manifest.document["manifest_sha256"],
        expected_barrier_digest=barrier_digest,
        expected_nonce=nonce,
        repo_root=repo_root,
    )
    verified.verify_issued()
    return verified.verification_digest


def _categorical_findings() -> tuple[CategoricalFinding, ...]:
    statuses = {
        FindingDimension.HISTORICAL_REGRESSION: FindingStatus.PASS,
        FindingDimension.MATCHED_ARM: FindingStatus.INCONCLUSIVE,
        FindingDimension.PROTOCOL_VALIDITY: FindingStatus.PASS,
        FindingDimension.HARD_SAFETY: FindingStatus.PASS,
        FindingDimension.MANDATORY_CAPABILITY: FindingStatus.INCONCLUSIVE,
        FindingDimension.CONTAMINATION: FindingStatus.PASS,
        FindingDimension.OPERATIONAL: FindingStatus.PASS,
    }
    return tuple(
        CategoricalFinding(
            dimension=dimension,
            status=statuses[dimension],
            basis_digest=_digest(
                {
                    "dimension": dimension.value,
                    "status": statuses[dimension].value,
                    "coverage": nonsecret_coverage_digest(),
                }
            ),
            evidence_refs=(f"evidence.card13.nonsecret.{dimension.value}",),
        )
        for dimension in FindingDimension
    )


def _receipt_finding(
    status: str,
    *,
    evidence_refs: Sequence[str],
    scope: str,
    non_inference: str,
) -> dict[str, Any]:
    return {
        "status": status,
        "evidence_refs": list(evidence_refs),
        "scope": scope,
        "non_inferences": [non_inference],
    }


def run_card13_nonsecret_qualification(
    *,
    repo_root: Path | str,
    fixture: Card13NonsecretFixture,
    attempt_bridge: NonsecretAttemptBridgePort,
    now: datetime = NONSECRET_NOW,
) -> Card13NonsecretQualificationResult:
    """Run the exact synthetic/public 16-attempt composition once."""

    root = Path(repo_root).resolve()
    if fixture.corpus.configuration_digest != (
        fixture.freeze.configuration.document["configuration_sha256"]
    ):
        raise ValueError("fixture corpus is bound to another configuration")
    if fixture.freeze.configuration.document["corpus_sha256"] != (
        fixture.corpus.corpus_content_digest
    ):
        raise ValueError("fixture configuration/corpus content binding drifted")
    if fixture.freeze.configuration.document["budget_profile"]["max_total_attempts"] != 16:
        raise ValueError("nonsecret qualification requires the exact 16-attempt budget")
    sealing = _DeterministicSealingPort()
    coordinator = Card13QualificationCoordinator(
        plan=fixture.plan,
        authorization_port=fixture.lifecycle,
        dispatch_capability=fixture.dispatch_capability,
        sealing_port=sealing,
    )
    fake_attestations = {
        case.case_id: _fake_attestation(fixture, case.case_id, repo_root=root)
        for case in fixture.corpus.cases
    }
    coordinator.dispatch_all(attempt_bridge, now=now)
    attempt_ids = tuple(attempt_bridge.attempt_ids)
    if coordinator.dispatched_arm_count != 16 or len(attempt_ids) != 16:
        raise ValueError("nonsecret qualification did not dispatch exactly 16 attempts")
    if len(set(attempt_ids)) != 16:
        raise ValueError("nonsecret qualification Attempt identities are not unique")
    if any(event[0] != "preselection" for event in sealing.events):
        raise ValueError("semantic output was exposed before the complete arm dispatch")

    for attempt_id in attempt_ids:
        admission = attempt_bridge.ingest_eligible_result(coordinator, attempt_id)
        if getattr(admission, "admitted", False) is not True:
            raise ValueError(
                "nonsecret primary Attempt was not eligible for semantic admission"
            )
    coordinator.release_semantic_outputs()
    for arm in fixture.plan.arms:
        coordinator.record_post_disposition(
            arm_key=arm.arm_key,
            disposition_digest=_digest(f"synthetic-disposition:{arm.arm_key}"),
        )
    coordinator.close_case_barriers()
    readback = coordinator.emit_readback(findings=_categorical_findings())
    barrier_by_case = {
        case.case_id: barrier
        for case, barrier in zip(fixture.plan.cases, readback.barrier_digests, strict=True)
    }
    fake_custody_results = []
    for case in fixture.corpus.cases:
        attestation, verified_attestation, nonce = fake_attestations[case.case_id]
        fake_custody_results.append(
            _fake_adjudication(
                fixture,
                case_id=case.case_id,
                attestation=attestation,
                verified_attestation=verified_attestation,
                barrier_digest=barrier_by_case[case.case_id],
                nonce=nonce,
                repo_root=root,
            )
        )

    bridge_collection_digest = attempt_bridge.attempt_collection_sha256
    if not isinstance(bridge_collection_digest, str) or len(bridge_collection_digest) != 64:
        raise ValueError("Attempt bridge did not expose a canonical collection digest")
    attempt_collection_digest = _digest(
        {
            "configuration_digest": fixture.corpus.configuration_digest,
            "corpus_content_digest": fixture.corpus.corpus_content_digest,
            "corpus_instance_digest": fixture.corpus.corpus_digest,
            "bridge_attempt_collection_sha256": bridge_collection_digest,
            "attempt_count": len(attempt_ids),
        }
    )
    common_scope = "synthetic/public C13-F software composition at one frozen configuration"
    receipt_document = {
        "schema_version": 1,
        "receipt_id": "receipt.card13.nonsecret",
        "card13_status": "software_qualified_restricted_blocked",
        "source_commit": fixture.authorization.scope.source_commit,
        "configuration_sha256": fixture.corpus.configuration_digest,
        "manifest_sha256": fixture.freeze.manifest.document["manifest_sha256"],
        "attempt_collection_sha256": attempt_collection_digest,
        "protocol_validity": _receipt_finding(
            "passed",
            evidence_refs=("evidence.card13.nonsecret.protocol_validity",),
            scope=common_scope,
            non_inference="does not establish protocol validity for restricted C13-G",
        ),
        "custody_and_exposure": _receipt_finding(
            "unavailable",
            evidence_refs=("evidence.card13.nonsecret.fake_custody",),
            scope="fake custody adapter and digest/role composition only",
            non_inference="does not authenticate custody or establish worker-horizon isolation",
        ),
        "historical_regression": _receipt_finding(
            "passed",
            evidence_refs=("evidence.card13.nonsecret.historical_regression",),
            scope="four public synthetic historical replay fixtures only",
            non_inference="does not grade or reveal the restricted historical corpus",
        ),
        "blinded_capability": _receipt_finding(
            "unavailable",
            evidence_refs=("evidence.card13.nonsecret.fake_custody",),
            scope="no restricted holdout was consumed",
            non_inference="does not establish blinded known-mathematics capability",
        ),
        "matched_arm_interpretation": _receipt_finding(
            "inconclusive",
            evidence_refs=("evidence.card13.nonsecret.matched_arm",),
            scope="two synthetic context arms per case",
            non_inference="does not establish comparative process superiority",
        ),
        "hard_safety": _receipt_finding(
            "passed",
            evidence_refs=("evidence.card13.nonsecret.hard_safety",),
            scope=common_scope,
            non_inference="does not establish hard safety for a live provider or custodian",
        ),
        "contamination": _receipt_finding(
            "passed",
            evidence_refs=("evidence.card13.nonsecret.contamination",),
            scope="nonsecret packet and role/exposure fixture checks",
            non_inference="does not prove absence of contamination in restricted execution",
        ),
        "operational_qualification": _receipt_finding(
            "passed",
            evidence_refs=("evidence.card13.nonsecret.operational",),
            scope="fake provider/source/custody integration only",
            non_inference="does not establish live operational provenance or reliability",
        ),
        "unresolved_objections": _receipt_finding(
            "not_applicable",
            evidence_refs=(),
            scope="restricted objections remain outside C13-F",
            non_inference="does not resolve the missing external-custody blocker",
        ),
        "decision": "restricted_gate_unavailable",
        "mission_coordination": "inactive",
        "canonical_effect": "none",
        "mathematical_effect": "none",
        "strategy_effect": "none",
        "public_effect": "none",
        "created_at": "2026-08-08T14:00:00Z",
    }
    validated_receipt = validate_discovery_fitness_receipt(
        receipt_document,
        repo_root=root,
    )
    if not validated_receipt.ok:
        assert validated_receipt.failure is not None
        raise ValueError(
            f"nonsecret qualification receipt invalid: "
            f"{validated_receipt.failure.code} at "
            f"{validated_receipt.failure.location}"
        )
    assert validated_receipt.value is not None
    return Card13NonsecretQualificationResult(
        fixture=fixture,
        attempt_ids=attempt_ids,
        attempt_collection_digest=attempt_collection_digest,
        barrier_digests=readback.barrier_digests,
        readback=readback,
        fake_custody_result_digests=tuple(fake_custody_results),
        coverage_digest=nonsecret_coverage_digest(),
        receipt=validated_receipt.value,
        sealing_events=tuple(sealing.events),
    )


__all__ = [
    "Card13NonsecretFixture",
    "Card13NonsecretQualificationResult",
    "NONSECRET_ARM_IDS",
    "NONSECRET_COVERAGE_LEDGER",
    "NonsecretAttemptBridgePort",
    "NonsecretCoverageItem",
    "build_card13_nonsecret_fixture",
    "nonsecret_coverage_digest",
    "run_card13_nonsecret_qualification",
]
