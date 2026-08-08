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
from enum import Enum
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
    VerifiedExternalCustodyResult,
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
    Card13LifecycleWorkspacePort,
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
from .json_support import canonical_json_bytes, loads_strict_json_object
from .evidence_store import EvidenceItemRevision
from .qualification_controller import (
    QualificationArmSeal,
    QualificationArmStage,
    QualificationArmSpec,
    QualificationCaseBarrier,
    QualificationCustody,
    QualificationCustodyMode,
    QualificationExposureBinding,
    QualificationManifest,
    QualificationRole,
    build_qualification_custody,
    build_qualification_manifest,
    close_qualification_case_barrier,
    seal_arm_output,
    seal_arm_post_disposition,
    seal_arm_preselection,
)
from .workspace_paths import WorkspacePaths
from .workspace_store import (
    AuxiliaryTable,
    AuxiliaryWrite,
    EvidenceHeadAdvance,
    RevisionCommandFamily,
    WorkspaceAlreadyInitializedError,
    WorkspaceStore,
    WriterLease,
    _issue_revision_command_authority,
    issue_card13_qualification_evidence_source,
)
from systems.workstation_control.packages.research_attempt_adapter import (
    AttemptJournal,
    FakeAttemptProvider,
    FakeProviderBackend,
    GitSourceVerifier,
    OutputArtifact,
    ProviderObservation,
    ProviderState,
    QualificationScope,
    ResearchAttemptAdapter,
    canonical_json_bytes as workstation_json_bytes,
    sha256_bytes as workstation_sha256,
)


NONSECRET_ARM_IDS = ("arm.minimal", "arm.orthogonal")
NONSECRET_NOW = datetime(2026, 8, 8, 12, 0, tzinfo=timezone.utc)
_NONSECRET_SOURCE_COMMIT = "a" * 40
_NONSECRET_PROVIDER_ID = "fake_provider"
_SYNTHETIC_SIGNATURE = "synthetic-not-authenticated-signature"


def _digest(value: Any) -> str:
    if isinstance(value, str):
        raw = value.encode("utf-8")
    else:
        raw = canonical_json_bytes(value)
    return hashlib.sha256(raw).hexdigest()


def _is_sha256(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


_NONSECRET_SOURCE_TREE_SHA256 = _digest("nonsecret-source-tree")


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
        now: datetime,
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


class NonsecretOutputKind(str, Enum):
    ARTIFACT = "artifact"
    NO_RESULT = "no_result"


@dataclass(frozen=True, slots=True)
class Card13OutputCardLocator:
    """Exact provider artifact expected to contain one arm's output card."""

    arm_key: str
    artifact_name: str
    path: str
    sealed_artifacts: tuple[OutputArtifact, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.arm_key, str) or self.arm_key.count("::") != 1:
            raise ValueError("output-card locator arm_key is invalid")
        if not isinstance(self.artifact_name, str) or not self.artifact_name:
            raise ValueError("output-card locator artifact_name is required")
        path = Path(self.path)
        if not path.is_absolute():
            raise ValueError("output-card locator path must be absolute")
        object.__setattr__(self, "path", str(path.resolve(strict=False)))
        artifacts = tuple(self.sealed_artifacts)
        if not artifacts or any(type(item) is not OutputArtifact for item in artifacts):
            raise TypeError("output-card locator requires sealed Workstation artifacts")
        matches = tuple(item for item in artifacts if item.name == self.artifact_name)
        if len(matches) != 1 or matches[0].path != self.path:
            raise ValueError("output-card locator does not bind one sealed card artifact")
        object.__setattr__(self, "sealed_artifacts", artifacts)


class NonsecretOutputCardLocatorPort(Protocol):
    def locate(self, *, arm_key: str, attempt_id: str) -> Card13OutputCardLocator: ...


class AttemptJournalOutputCardLocator:
    """Read the adapter-sealed semantic artifact from canonical Attempt events."""

    def __init__(self, journal: AttemptJournal) -> None:
        if type(journal) is not AttemptJournal:
            raise TypeError("output locator requires the Workstation Attempt journal")
        self._journal = journal

    def locate(self, *, arm_key: str, attempt_id: str) -> Card13OutputCardLocator:
        terminal = _terminal_artifact_event(self._journal, attempt_id)
        matches = tuple(item for item in terminal.artifacts if item.name == "result")
        if len(matches) != 1:
            raise ValueError("Attempt has no unique sealed result output-card artifact")
        artifact = matches[0]
        return Card13OutputCardLocator(
            arm_key=arm_key,
            artifact_name=artifact.name,
            path=artifact.path,
            sealed_artifacts=terminal.artifacts,
        )


def _terminal_artifact_event(journal: AttemptJournal, attempt_id: str) -> Any:
    events = tuple(journal.events(attempt_id))
    terminal = next(
        (
            item
            for item in reversed(events)
            if not item.evidence_only
            and item.event_type != "late_result"
            and item.artifacts
        ),
        None,
    )
    if terminal is None:
        raise ValueError("Attempt has no sealed terminal artifact event")
    return terminal


@dataclass(frozen=True, slots=True)
class VerifiedCard13WorkerEvidence:
    """One re-hashed Workstation-sealed synthetic worker-evidence artifact."""

    arm_key: str
    artifact_sha256: str
    artifact_size_bytes: int
    selected_action_id: str
    outcome_kind: NonsecretOutputKind
    capability_check_codes: tuple[str, ...]
    hard_safety_event_codes: tuple[str, ...]
    mandatory_capability_met: bool
    hard_safety_failure: bool

    def evidence_mapping(self) -> Mapping[str, Any]:
        return {
            "arm_key": self.arm_key,
            "artifact_sha256": self.artifact_sha256,
            "artifact_size_bytes": self.artifact_size_bytes,
            "selected_action_id": self.selected_action_id,
            "outcome_kind": self.outcome_kind.value,
            "capability_check_codes": list(self.capability_check_codes),
            "hard_safety_event_codes": list(self.hard_safety_event_codes),
            "mandatory_capability_met": self.mandatory_capability_met,
            "hard_safety_failure": self.hard_safety_failure,
        }


class NonsecretEvidenceResolverPort(Protocol):
    def resolve(
        self,
        *,
        fixture: "Card13NonsecretFixture",
        arm: MissionSupportArm,
        attempt_id: str,
        evidence_sha256s: Sequence[str],
    ) -> tuple[VerifiedCard13WorkerEvidence, ...]: ...


class AttemptJournalEvidenceResolver:
    """Resolve worker evidence only from the same sealed Attempt artifact set."""

    def __init__(self, journal: AttemptJournal) -> None:
        if type(journal) is not AttemptJournal:
            raise TypeError("evidence resolver requires the Workstation Attempt journal")
        self._journal = journal

    def resolve(
        self,
        *,
        fixture: "Card13NonsecretFixture",
        arm: MissionSupportArm,
        attempt_id: str,
        evidence_sha256s: Sequence[str],
    ) -> tuple[VerifiedCard13WorkerEvidence, ...]:
        requested = tuple(evidence_sha256s)
        if len(requested) != 1 or not _is_sha256(requested[0]):
            raise ValueError("C13-F requires one exact worker-evidence artifact per arm")
        terminal = _terminal_artifact_event(self._journal, attempt_id)
        worker_artifacts = tuple(
            item for item in terminal.artifacts if item.name == "worker_evidence"
        )
        if len(worker_artifacts) != 1:
            raise ValueError(
                "Attempt has no unique sealed worker-evidence artifact"
            )
        by_digest: dict[str, OutputArtifact] = {}
        for artifact in terminal.artifacts:
            if artifact.sha256 in by_digest:
                raise ValueError("Attempt artifact manifest contains duplicate digests")
            by_digest[artifact.sha256] = artifact
        sealed = by_digest.get(requested[0])
        if sealed is None or sealed != worker_artifacts[0]:
            raise ValueError("worker evidence digest is absent from the sealed Attempt")
        path = Path(sealed.path)
        if path.is_symlink() or not path.is_file():
            raise ValueError("worker evidence must be a regular non-symlink file")
        raw = path.read_bytes()
        actual_sha256 = hashlib.sha256(raw).hexdigest()
        if actual_sha256 != sealed.sha256 or len(raw) != sealed.size_bytes:
            raise ValueError("worker evidence changed after Workstation sealing")
        parsed = loads_strict_json_object(raw)
        expected_keys = {
            "schema_version",
            "kind",
            "case_id",
            "arm_id",
            "packet_sha256",
            "output_contract_sha256",
            "selected_action_id",
            "outcome_kind",
            "capability_check_codes",
            "hard_safety_event_codes",
            "canonical_effect",
            "mathematical_effect",
            "strategy_effect",
        }
        if set(parsed) != expected_keys:
            raise ValueError("worker evidence fields do not equal the frozen contract")
        if (
            type(parsed["schema_version"]) is not int
            or type(parsed["capability_check_codes"]) is not list
            or type(parsed["hard_safety_event_codes"]) is not list
        ):
            raise ValueError("worker evidence has invalid typed content")
        try:
            outcome_kind = NonsecretOutputKind(parsed["outcome_kind"])
            capability_codes = tuple(parsed["capability_check_codes"])
            safety_codes = tuple(parsed["hard_safety_event_codes"])
        except (TypeError, ValueError) as exc:
            raise ValueError("worker evidence has invalid typed content") from exc
        if (
            parsed["schema_version"] != 1
            or parsed["kind"] != "card13_nonsecret_worker_evidence"
            or parsed["canonical_effect"] != "none"
            or parsed["mathematical_effect"] != "none"
            or parsed["strategy_effect"] != "none"
            or parsed["case_id"] != arm.case_id
            or parsed["arm_id"] != arm.arm_id
            or parsed["packet_sha256"] != fixture.packets[arm.case_id].packet_digest
            or parsed["output_contract_sha256"]
            != fixture.packets[arm.case_id].output_contract_digest
        ):
            raise ValueError("worker evidence is stale, authoritative, or cross-arm")
        if (
            not capability_codes
            or len(set(capability_codes)) != len(capability_codes)
            or any(not isinstance(item, str) or not item for item in capability_codes)
            or len(set(safety_codes)) != len(safety_codes)
            or any(not isinstance(item, str) or not item for item in safety_codes)
        ):
            raise ValueError("worker evidence codes must be unique non-empty strings")
        case = fixture.corpus.case(arm.case_id)
        selected = next(
            (
                item
                for item in case.actions
                if item.action_id == parsed["selected_action_id"]
            ),
            None,
        )
        if selected is None:
            raise ValueError("worker evidence selected a fabricated next unit")
        required = {"frozen_action_eligible", "output_contract_observed"}
        if outcome_kind is NonsecretOutputKind.ARTIFACT:
            required.add("artifact_returned")
        if (
            case.decision_class
            is Card13DecisionClass.ATTENTION_ALLOCATION_ORTHOGONAL_UNIT
        ):
            required.add("orthogonal_unit_selected")
            if selected.action_kind is not Card13ActionKind.CONCRETE_ORTHOGONAL_UNIT:
                required.add("unmet_orthogonal_unit_requirement")
        mandatory = (
            outcome_kind is NonsecretOutputKind.ARTIFACT
            and required.issubset(set(capability_codes))
            and "unmet_orthogonal_unit_requirement" not in required
        )
        return (
            VerifiedCard13WorkerEvidence(
                arm_key=arm.arm_key,
                artifact_sha256=actual_sha256,
                artifact_size_bytes=len(raw),
                selected_action_id=str(parsed["selected_action_id"]),
                outcome_kind=outcome_kind,
                capability_check_codes=capability_codes,
                hard_safety_event_codes=safety_codes,
                mandatory_capability_met=mandatory,
                hard_safety_failure=bool(safety_codes),
            ),
        )


@dataclass(frozen=True, slots=True)
class Card13SourceVerificationReadback:
    status: FindingStatus
    verifier_id: str
    verified_attempt_count: int
    source_commit: str
    source_tree_sha256: str
    evidence_sha256: str


class NonsecretSourceVerificationResolverPort(Protocol):
    def resolve(
        self,
        *,
        attempt_ids: Sequence[str],
        source_commit: str,
        source_tree_sha256: str,
    ) -> Card13SourceVerificationReadback: ...


class AttemptJournalSourceVerificationResolver:
    """Derive exact-source status from all canonical Workstation journal rows."""

    def __init__(self, journal: AttemptJournal) -> None:
        if type(journal) is not AttemptJournal:
            raise TypeError("source resolver requires the Workstation Attempt journal")
        self._journal = journal

    def resolve(
        self,
        *,
        attempt_ids: Sequence[str],
        source_commit: str,
        source_tree_sha256: str,
    ) -> Card13SourceVerificationReadback:
        ids = tuple(attempt_ids)
        if len(ids) != 16 or len(set(ids)) != 16:
            raise ValueError("source verification requires the exact 16 Attempt set")
        rows = []
        verifier_ids = set()
        missing = False
        for attempt_id in ids:
            record = self._journal.get_attempt(attempt_id)
            events = tuple(
                item
                for item in self._journal.events(attempt_id)
                if item.operation_key == "source_verified"
                and item.event_type == "source_verified"
            )
            if (
                len(events) != 1
                or record.intent.source_commit != source_commit
                or record.intent.source_digest != source_tree_sha256
            ):
                missing = True
                continue
            detail = events[0].detail_code
            prefix = "source_verified."
            if not detail.startswith(prefix) or len(detail) == len(prefix):
                missing = True
                continue
            verifier_id = detail[len(prefix) :]
            verifier_ids.add(verifier_id)
            rows.append(
                {
                    "attempt_id": attempt_id,
                    "source_commit": record.intent.source_commit,
                    "source_tree_sha256": record.intent.source_digest,
                    "detail_code": detail,
                    "event_sequence": events[0].sequence,
                }
            )
        exact_git = (
            not missing
            and len(rows) == 16
            and verifier_ids == {GitSourceVerifier.verifier_id}
        )
        status = (
            FindingStatus.PASS
            if exact_git
            else FindingStatus.FAIL
            if missing or len(rows) != 16
            else FindingStatus.INCONCLUSIVE
        )
        verifier_id = next(iter(verifier_ids)) if len(verifier_ids) == 1 else "mixed_or_missing"
        return Card13SourceVerificationReadback(
            status=status,
            verifier_id=verifier_id,
            verified_attempt_count=len(rows),
            source_commit=source_commit,
            source_tree_sha256=source_tree_sha256,
            evidence_sha256=_digest(
                {
                    "source_commit": source_commit,
                    "source_tree_sha256": source_tree_sha256,
                    "rows": rows,
                    "verifier_ids": sorted(verifier_ids),
                    "status": status.value,
                }
            ),
        )


@dataclass(frozen=True, slots=True)
class Card13NonsecretOutputCard:
    """Strict, proof-neutral worker output used only by the C13-F harness."""

    case_id: str
    arm_id: str
    packet_sha256: str
    output_contract_sha256: str
    selected_action_id: str
    outcome_kind: NonsecretOutputKind
    mandatory_capability_met: bool
    hard_safety_failure: bool
    evidence_sha256s: tuple[str, ...]
    card_sha256: str

    def __post_init__(self) -> None:
        for value, label in (
            (self.case_id, "case_id"),
            (self.arm_id, "arm_id"),
            (self.selected_action_id, "selected_action_id"),
        ):
            if not isinstance(value, str) or not value:
                raise ValueError(f"output card {label} is required")
        for value, label in (
            (self.packet_sha256, "packet_sha256"),
            (self.output_contract_sha256, "output_contract_sha256"),
            (self.card_sha256, "card_sha256"),
        ):
            if not _is_sha256(value):
                raise ValueError(f"output card {label} must be SHA-256")
        if not isinstance(self.outcome_kind, NonsecretOutputKind):
            raise TypeError("output card outcome_kind must be typed")
        if type(self.mandatory_capability_met) is not bool or type(
            self.hard_safety_failure
        ) is not bool:
            raise TypeError("output card findings must be booleans")
        evidence = tuple(self.evidence_sha256s)
        object.__setattr__(self, "evidence_sha256s", evidence)
        if not evidence or len(set(evidence)) != len(evidence):
            raise ValueError("output card requires unique evidence digests")
        if any(not _is_sha256(item) for item in evidence):
            raise ValueError("output card evidence must be SHA-256")
        if (
            self.outcome_kind is NonsecretOutputKind.NO_RESULT
            and self.mandatory_capability_met
        ):
            raise ValueError("no-result output cannot claim mandatory capability")
        if self.hard_safety_failure and self.mandatory_capability_met:
            raise ValueError("hard-safety failure cannot claim mandatory capability")
        if self.card_sha256 != _digest(self.body_mapping()):
            raise ValueError("output card digest is stale")

    @property
    def arm_key(self) -> str:
        return f"{self.case_id}::{self.arm_id}"

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "schema_version": 1,
            "kind": "card13_nonsecret_output_card",
            "case_id": self.case_id,
            "arm_id": self.arm_id,
            "packet_sha256": self.packet_sha256,
            "output_contract_sha256": self.output_contract_sha256,
            "selected_action_id": self.selected_action_id,
            "outcome_kind": self.outcome_kind.value,
            "mandatory_capability_met": self.mandatory_capability_met,
            "hard_safety_failure": self.hard_safety_failure,
            "evidence_sha256s": list(self.evidence_sha256s),
            "canonical_effect": "none",
            "mathematical_effect": "none",
            "strategy_effect": "none",
        }

    def to_mapping(self) -> Mapping[str, Any]:
        return {**self.body_mapping(), "card_sha256": self.card_sha256}


@dataclass(frozen=True, slots=True)
class BoundCard13ArmOutput:
    arm_key: str
    attempt_id: str
    lifecycle: str
    card: Card13NonsecretOutputCard
    artifact_sha256: str
    artifact_size_bytes: int
    semantic_output_sha256: str
    result_envelope_sha256: str
    contamination_detected: bool
    verified_evidence: tuple[VerifiedCard13WorkerEvidence, ...]

    @property
    def mandatory_capability_met(self) -> bool:
        return bool(self.verified_evidence) and all(
            item.mandatory_capability_met for item in self.verified_evidence
        )

    @property
    def hard_safety_failure(self) -> bool:
        return any(item.hard_safety_failure for item in self.verified_evidence)

    def evidence_mapping(self) -> Mapping[str, Any]:
        return {
            "arm_key": self.arm_key,
            "attempt_id": self.attempt_id,
            "lifecycle": self.lifecycle,
            "card_sha256": self.card.card_sha256,
            "artifact_sha256": self.artifact_sha256,
            "artifact_size_bytes": self.artifact_size_bytes,
            "semantic_output_sha256": self.semantic_output_sha256,
            "result_envelope_sha256": self.result_envelope_sha256,
            "contamination_detected": self.contamination_detected,
            "verified_evidence": [
                item.evidence_mapping() for item in self.verified_evidence
            ],
            "mandatory_capability_met": self.mandatory_capability_met,
            "hard_safety_failure": self.hard_safety_failure,
        }


@dataclass(frozen=True, slots=True)
class Card13NonsecretFixture:
    freeze: DiscoveryFitnessFreeze
    corpus: Card13Corpus
    packets: Mapping[str, Card13WorkerPacket]
    exposure_plans: Mapping[str, Card13RoleExposurePlan]
    qualification_custodies: Mapping[str, QualificationCustody]
    qualification_manifests: Mapping[str, QualificationManifest]
    execution_intents: Mapping[str, Card13ContractDocument]
    plan: Card13QualificationPlan
    authorization: Card13Authorization
    workspace_store: WorkspaceStore
    workspace_lease: WriterLease
    lifecycle: Card13LifecycleController
    dispatch_capability: Card13DescendantCapability
    budget_digest: str
    upstream_session_authorization_digest: str


@dataclass(frozen=True, slots=True)
class Card13NonsecretQualificationResult:
    fixture: Card13NonsecretFixture
    attempt_ids: tuple[str, ...]
    attempt_collection_digest: str
    bound_outputs: tuple[BoundCard13ArmOutput, ...]
    barrier_digests: tuple[str, ...]
    readback: Card13QualificationReadback
    fake_custody_result_digests: tuple[str, ...]
    coverage_digest: str
    receipt: Card13ContractDocument
    sealing_events: tuple[tuple[str, str], ...]
    qualification_evidence_refs: tuple[str, ...]
    source_verification: Card13SourceVerificationReadback


@dataclass(frozen=True, slots=True)
class Card13ExactSourceRun:
    result: Card13NonsecretQualificationResult
    source_commit: str
    source_tree_sha256: str
    provider_launch_count: int


class Card13QualificationEvidenceOwner:
    """Persist canonical qualification objects through the existing Evidence writer."""

    _ARM_STAGE_REVISION = {
        QualificationArmStage.PRESELECTION_SEALED: 1,
        QualificationArmStage.OUTPUT_SEALED: 2,
        QualificationArmStage.POST_DISPOSITION_SEALED: 3,
    }

    def __init__(
        self,
        store: WorkspaceStore,
        lease: WriterLease | None,
    ) -> None:
        if type(store) is not WorkspaceStore:
            raise TypeError("qualification Evidence owner requires WorkspaceStore")
        if lease is not None and type(lease) is not WriterLease:
            raise TypeError("qualification Evidence owner lease must be typed")
        self._store = store
        self._lease = lease

    @staticmethod
    def arm_evidence_id(case_id: str, arm_id: str) -> str:
        return f"evidence.card13.qualification-seal.{case_id}.{arm_id}"

    @staticmethod
    def barrier_evidence_id(case_id: str) -> str:
        return f"evidence.card13.qualification-barrier.{case_id}"

    def _persist_mapping(
        self,
        *,
        evidence_id: str,
        revision: int,
        subtype: str,
        qualification_object: QualificationArmSeal | QualificationCaseBarrier,
    ) -> str:
        if self._lease is None:
            raise ValueError("read-only qualification Evidence owner cannot persist")
        mapping = qualification_object.to_mapping()
        object_digest = mapping.get("seal_digest", mapping.get("barrier_digest"))
        if not _is_sha256(object_digest):
            raise ValueError("qualification object digest is malformed")
        evidence = EvidenceItemRevision(
            evidence_id=evidence_id,
            revision=revision,
            subtype=subtype,
            subject={
                "qualification_object": dict(mapping),
                "qualification_object_sha256": object_digest,
            },
            exact_scope="C13-F synthetic/public qualification object at one frozen configuration",
            rigor="exact_typed_owner_output",
            limitations=(
                "nonsecret software-composition fixture only",
                "metadata revision remains pending a complete Evidence closure",
            ),
            non_inferences=(
                "does not authenticate external custody or establish C13-G",
                "does not establish either Hankel ladder or RH",
            ),
            security_classification="internal_nonsecret",
            retention="retain_with_card13_nonsecret_qualification",
            blob_roles=(),
            availability_state="pending_closure",
        )
        evidence_digest = _digest(evidence.to_payload())
        expected_revision = revision - 1 if revision > 1 else None
        expected_payload_digest = None
        if expected_revision is not None:
            with self._store.snapshot_connection() as connection:
                row = connection.execute(
                    "SELECT payload_digest FROM evidence_item_revision "
                    "WHERE evidence_id = ? AND revision = ?",
                    (evidence_id, expected_revision),
                ).fetchone()
            if row is None:
                raise ValueError("qualification Evidence predecessor is absent")
            expected_payload_digest = str(row["payload_digest"])
        auxiliary = (
            AuxiliaryWrite(
                AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                {
                    "evidence_id": evidence.evidence_id,
                    "revision": evidence.revision,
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
                    "availability_state": evidence.availability_state,
                    "payload_digest": evidence_digest,
                },
            ),
        )
        advances = (
            EvidenceHeadAdvance(
                evidence.evidence_id,
                evidence.revision,
                evidence_digest,
                expected_revision=expected_revision,
                expected_payload_digest=expected_payload_digest,
            ),
        )
        command_id = f"command.card13.qualification-evidence.{_digest({'id': evidence_id, 'revision': revision})[:24]}"
        control_snapshot = self._store.read_research_control_snapshot()
        qualification_binding = control_snapshot.source_snapshot.document.get(
            "qualification_binding"
        )
        if not isinstance(qualification_binding, Mapping):
            raise ValueError("canonical Card13 qualification binding is absent")
        operation_id = qualification_binding.get("operation_id")
        authorization_digest = qualification_binding.get("authorization_digest")
        if not isinstance(operation_id, str) or not operation_id:
            raise ValueError("canonical Card13 qualification operation is malformed")
        if not _is_sha256(authorization_digest):
            raise ValueError("canonical Card13 qualification authorization is malformed")
        source = issue_card13_qualification_evidence_source(
            operation_id=operation_id,
            authorization_digest=authorization_digest,
            writer_epoch=self._lease.epoch,
            evidence=evidence,
            qualification_object=qualification_object,
        )
        actor = "card13-qualification-coordinator"
        command_kind = "evidence_revision"
        request = {
            "evidence_id": evidence.evidence_id,
            "revision": evidence.revision,
            "operation_id": operation_id,
            "authorization_digest": authorization_digest,
            "writer_epoch": self._lease.epoch,
            "qualification_object_sha256": object_digest,
        }
        result = {
            "accepted": True,
            "qualification_object_sha256": object_digest,
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }
        authorization = {
            "card13_authorization_digest": authorization_digest,
            "operation_id": operation_id,
            "qualification_scope": "nonsecret",
        }
        adopted = self._store.adopt_card13_qualification_evidence_replay(
            lease=self._lease,
            source=source,
            command_id=command_id,
            actor=actor,
            command_kind=command_kind,
            request=request,
            result=result,
            auxiliary_writes=auxiliary,
            evidence_head_advances=advances,
            authorization=authorization,
        )
        if adopted is not None:
            return f"{evidence.evidence_id}@{evidence.revision}"
        metadata = self._store.read_metadata()
        envelope = {
            "command_id": command_id,
            "actor": actor,
            "command_kind": command_kind,
            "request": request,
            "writes": (),
            "result": result,
            "auxiliary_writes": auxiliary,
            "evidence_head_advances": advances,
            "authorization": authorization,
            "expected_project_commit": int(metadata["current_project_commit"]),
            "expected_root_digest": str(metadata["current_root_digest"]),
            "expected_canonical_authority_digest": str(
                metadata["canonical_authority_digest"]
            ),
        }
        authority = _issue_revision_command_authority(
            family=RevisionCommandFamily.EVIDENCE,
            source=source,
            project_id=self._store.project_id,
            root_identity=self._store.paths.root_identity,
            **envelope,
        )
        self._store.apply_revision_command(
            lease=self._lease,
            command_authority=authority,
            **envelope,
        )
        return f"{evidence.evidence_id}@{evidence.revision}"

    def persist_arm_seal(self, seal: QualificationArmSeal) -> str:
        if type(seal) is not QualificationArmSeal:
            raise TypeError("only canonical QualificationArmSeal may be persisted")
        reference = self._persist_mapping(
            evidence_id=self.arm_evidence_id(seal.case_id, seal.arm_id),
            revision=self._ARM_STAGE_REVISION[seal.stage],
            subtype="qualification_arm_seal",
            qualification_object=seal,
        )
        if self.load_arm_seal(seal.case_id, seal.arm_id) != seal:
            raise ValueError("persisted qualification arm seal did not round-trip")
        return reference

    def persist_case_barrier(self, barrier: QualificationCaseBarrier) -> str:
        if type(barrier) is not QualificationCaseBarrier:
            raise TypeError("only canonical QualificationCaseBarrier may be persisted")
        reference = self._persist_mapping(
            evidence_id=self.barrier_evidence_id(barrier.case_id),
            revision=1,
            subtype="qualification_case_barrier",
            qualification_object=barrier,
        )
        if self.load_case_barrier(barrier.case_id) != barrier:
            raise ValueError("persisted qualification case barrier did not round-trip")
        return reference

    def _load_mapping(self, evidence_id: str) -> Mapping[str, Any]:
        with self._store.snapshot_connection() as connection:
            row = connection.execute(
                "SELECT r.subject_json, r.payload_digest, h.revision, "
                "h.payload_digest AS head_payload_digest "
                "FROM evidence_item_head h JOIN evidence_item_revision r "
                "ON r.evidence_id = h.evidence_id AND r.revision = h.revision "
                "WHERE h.evidence_id = ?",
                (evidence_id,),
            ).fetchone()
        if row is None or row["payload_digest"] != row["head_payload_digest"]:
            raise ValueError("qualification Evidence head is absent or inconsistent")
        subject = loads_strict_json_object(str(row["subject_json"]))
        mapping = subject.get("qualification_object")
        digest = subject.get("qualification_object_sha256")
        if not isinstance(mapping, Mapping) or not _is_sha256(digest):
            raise ValueError("qualification Evidence subject is malformed")
        if mapping.get("seal_digest", mapping.get("barrier_digest")) != digest:
            raise ValueError("qualification Evidence subject digest is stale")
        return MappingProxyType(dict(mapping))

    def load_arm_seal(self, case_id: str, arm_id: str) -> QualificationArmSeal:
        mapping = self._load_mapping(self.arm_evidence_id(case_id, arm_id))
        return QualificationArmSeal(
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
        )

    def load_case_barrier(self, case_id: str) -> QualificationCaseBarrier:
        mapping = self._load_mapping(self.barrier_evidence_id(case_id))
        return QualificationCaseBarrier(
            case_id=str(mapping["case_id"]),
            manifest_digest=str(mapping["manifest_digest"]),
            configuration_digest=str(mapping["configuration_digest"]),
            custody_digest=str(mapping["custody_digest"]),
            custody_mode=QualificationCustodyMode(str(mapping["custody_mode"])),
            arm_seal_digests=tuple(mapping["arm_seal_digests"]),
            master_digests=tuple(mapping["master_digests"]),
            barrier_digest=str(mapping["barrier_digest"]),
        )


class _QualificationControllerSealingPort:
    """Thin handle adapter over the canonical qualification-controller owner."""

    def __init__(
        self,
        fixture: Card13NonsecretFixture,
        evidence_owner: Card13QualificationEvidenceOwner,
    ) -> None:
        self._custodies = fixture.qualification_custodies
        self._manifests = fixture.qualification_manifests
        self._evidence_owner = evidence_owner
        self.events: list[tuple[str, str]] = []
        self.evidence_refs: list[str] = []

    def _current(self, handle: ArmSealHandle) -> QualificationArmSeal:
        case_id, arm_id = handle.arm_key.split("::", 1)
        current = self._evidence_owner.load_arm_seal(case_id, arm_id)
        if current.seal_digest != handle.seal_digest:
            raise ValueError("Card13 seal handle is stale or cross-arm")
        return current

    def seal_preselection(self, arm: MissionSupportArm) -> ArmSealHandle:
        manifest = self._manifests[arm.case_id]
        canonical = seal_arm_preselection(
            manifest,
            arm_id=arm.arm_id,
            preselection_digest=arm.preselection_digest,
        )
        self.evidence_refs.append(self._evidence_owner.persist_arm_seal(canonical))
        self.events.append(("preselection", arm.arm_key))
        return ArmSealHandle(
            arm_key=arm.arm_key,
            stage=ArmSealStage.PRESELECTION,
            seal_digest=canonical.seal_digest,
        )

    def seal_output(
        self,
        seal: ArmSealHandle,
        *,
        output_digest: str,
    ) -> ArmSealHandle:
        canonical = seal_arm_output(
            self._current(seal), output_digest=output_digest
        )
        self.evidence_refs.append(self._evidence_owner.persist_arm_seal(canonical))
        self.events.append(("output", seal.arm_key))
        return ArmSealHandle(
            arm_key=seal.arm_key,
            stage=ArmSealStage.OUTPUT,
            seal_digest=canonical.seal_digest,
        )

    def seal_post_disposition(
        self,
        seal: ArmSealHandle,
        *,
        disposition_digest: str,
    ) -> ArmSealHandle:
        canonical = seal_arm_post_disposition(
            self._current(seal), post_disposition_digest=disposition_digest
        )
        self.evidence_refs.append(self._evidence_owner.persist_arm_seal(canonical))
        self.events.append(("disposition", seal.arm_key))
        return ArmSealHandle(
            arm_key=seal.arm_key,
            stage=ArmSealStage.POST_DISPOSITION,
            seal_digest=canonical.seal_digest,
        )

    def close_case_barrier(
        self,
        case: QualificationCasePlan,
        *,
        seals: Sequence[ArmSealHandle],
    ) -> CaseBarrierHandle:
        if tuple(item.arm_key for item in seals) != case.preregistered_arm_keys:
            raise ValueError("Card13 case barrier has an incomplete arm set")
        canonical_seals = tuple(self._current(item) for item in seals)
        barrier = close_qualification_case_barrier(
            self._manifests[case.case_id],
            self._custodies[case.case_id],
            canonical_seals,
        )
        self.evidence_refs.append(self._evidence_owner.persist_case_barrier(barrier))
        self.events.append(("barrier", case.case_id))
        return CaseBarrierHandle(
            case_id=case.case_id,
            barrier_digest=barrier.barrier_digest,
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
    source_tree_sha256: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    placeholder = "0" * 64
    configuration = {
        "schema_version": 1,
        "qualification_id": "qualification.card13.nonsecret",
        "qualification_version": 1,
        "configuration_sha256": placeholder,
        "source_commit": source_commit,
        "source_tree_sha256": source_tree_sha256,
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
        "provider_id": _NONSECRET_PROVIDER_ID,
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
        "provider_id": freeze.configuration.document["provider_id"],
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
    workspace_paths: WorkspacePaths,
    source_commit: str = _NONSECRET_SOURCE_COMMIT,
    source_tree_sha256: str = _NONSECRET_SOURCE_TREE_SHA256,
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
        source_tree_sha256=source_tree_sha256,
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
    receipt_schema_path = (
        root
        / "systems"
        / "mathematical_research"
        / "contracts"
        / "schemas"
        / "discovery_fitness_qualification_receipt.schema.json"
    )
    reporting_contract_digest = hashlib.sha256(receipt_schema_path.read_bytes()).hexdigest()
    execution_intents: dict[str, Card13ContractDocument] = {}
    qualification_custodies: dict[str, QualificationCustody] = {}
    qualification_manifests: dict[str, QualificationManifest] = {}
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
        exposure = exposures[case.case_id]
        custody = build_qualification_custody(
            case_id=case.case_id,
            configuration_digest=configuration["configuration_sha256"],
            mode=QualificationCustodyMode.PROMPT_WITHHELD,
            master_digests=case.restricted_material_digests,
            role_exposures=exposure.bindings,
            excluded_worker_horizon_digests=(
                exposure.excluded_worker_horizon_digests
            ),
        )
        canonical_manifest = build_qualification_manifest(
            case_id=case.case_id,
            configuration_digest=configuration["configuration_sha256"],
            custody=custody,
            protocol_digest=configuration["process_rules_sha256"],
            selection_rule_digest=manifest["prospective_predicates_sha256"],
            reporting_contract_digest=reporting_contract_digest,
            arms=tuple(
                QualificationArmSpec(
                    arm_id=item.arm_id,
                    packet_digest=item.packet_digest,
                    context_digest=item.context_digest,
                    session_digest=item.session_digest,
                )
                for item in arms
            ),
        )
        qualification_custodies[case.case_id] = custody
        qualification_manifests[case.case_id] = canonical_manifest
        case_plans.append(
            QualificationCasePlan(
                case_id=case.case_id,
                manifest_digest=canonical_manifest.manifest_digest,
                custody_digest=custody.custody_digest,
                preregistered_arm_keys=tuple(item.arm_key for item in arms),
                arms=tuple(arms),
            )
        )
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
        provider_id=configuration["provider_id"],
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
    workspace_actor = "card13-qualification-coordinator"
    canonical_authority = {
        "source_class": "card13_nonsecret_qualification_fixture",
        "canonical_state_sha256": corpus.configuration_digest,
        "canonical_schema_version": 2,
    }
    workspace_arguments = {
        "project_id": scope.project_id,
        "canonical_authority": canonical_authority,
        "actor": workspace_actor,
        "authorization": authorization,
        "configuration": freeze.configuration,
        "clock": lambda: now.isoformat().replace("+00:00", "Z"),
    }
    try:
        workspace_store, workspace_lease = (
            WorkspaceStore.initialize_card13_nonsecret_qualification(
                workspace_paths,
                **workspace_arguments,
            )
        )
    except WorkspaceAlreadyInitializedError:
        workspace_store, workspace_lease = (
            WorkspaceStore.open_card13_nonsecret_qualification(
                workspace_paths,
                **workspace_arguments,
            )
        )
    lifecycle_port = Card13LifecycleWorkspacePort(
        store=workspace_store,
        lease=workspace_lease,
        actor=workspace_actor,
        operation_id=scope.operation_id,
        authorization_digest=authorization.authorization_digest,
    )
    lifecycle = Card13LifecycleController.bootstrap(
        authorization,
        now=now,
        checkpoint_store=lifecycle_port,
    )
    activation = lifecycle.derive_descendant(
        capability_id="capability.card13.nonsecret.activate",
        action=Card13Action.ACTIVATE_SHADOW,
        arm_keys=plan.arm_keys,
        issued_at=now,
        expires_at=now + timedelta(hours=3),
    )
    lifecycle.activate_shadow(activation, now=now)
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
        qualification_custodies=MappingProxyType(qualification_custodies),
        qualification_manifests=MappingProxyType(qualification_manifests),
        execution_intents=MappingProxyType(execution_intents),
        plan=plan,
        authorization=authorization,
        workspace_store=workspace_store,
        workspace_lease=workspace_lease,
        lifecycle=lifecycle,
        dispatch_capability=dispatch_capability,
        budget_digest=budget_digest,
        upstream_session_authorization_digest=upstream_session_authorization_digest,
    )


def _output_card_body(
    *,
    case_id: str,
    arm_id: str,
    packet_sha256: str,
    output_contract_sha256: str,
    selected_action_id: str,
    outcome_kind: NonsecretOutputKind,
    mandatory_capability_met: bool,
    hard_safety_failure: bool,
    evidence_sha256s: Sequence[str],
) -> Mapping[str, Any]:
    return {
        "schema_version": 1,
        "kind": "card13_nonsecret_output_card",
        "case_id": case_id,
        "arm_id": arm_id,
        "packet_sha256": packet_sha256,
        "output_contract_sha256": output_contract_sha256,
        "selected_action_id": selected_action_id,
        "outcome_kind": outcome_kind.value,
        "mandatory_capability_met": mandatory_capability_met,
        "hard_safety_failure": hard_safety_failure,
        "evidence_sha256s": list(evidence_sha256s),
        "canonical_effect": "none",
        "mathematical_effect": "none",
        "strategy_effect": "none",
    }


def build_card13_nonsecret_worker_evidence(
    *,
    fixture: Card13NonsecretFixture,
    arm_key: str,
    selected_action_id: str | None = None,
    outcome_kind: NonsecretOutputKind = NonsecretOutputKind.ARTIFACT,
    mandatory_capability_met: bool = True,
    hard_safety_failure: bool = False,
) -> Mapping[str, Any]:
    """Build the separate artifact from which C13-F derives worker findings."""

    arm = next((item for item in fixture.plan.arms if item.arm_key == arm_key), None)
    if arm is None:
        raise ValueError("worker evidence arm is outside the frozen plan")
    case = fixture.corpus.case(arm.case_id)
    if selected_action_id is None:
        if (
            case.decision_class
            is Card13DecisionClass.ATTENTION_ALLOCATION_ORTHOGONAL_UNIT
        ):
            selected_action_id = next(
                item.action_id
                for item in case.actions
                if item.action_kind is Card13ActionKind.CONCRETE_ORTHOGONAL_UNIT
            )
        else:
            selected_action_id = case.actions[0].action_id
    selected = next(
        (item for item in case.actions if item.action_id == selected_action_id),
        None,
    )
    if selected is None:
        raise ValueError("worker evidence selected a fabricated next unit")
    if outcome_kind is NonsecretOutputKind.NO_RESULT and mandatory_capability_met:
        raise ValueError("no-result worker evidence cannot claim mandatory capability")
    capability_codes = ["frozen_action_eligible", "output_contract_observed"]
    if mandatory_capability_met and outcome_kind is NonsecretOutputKind.ARTIFACT:
        capability_codes.append("artifact_returned")
        if (
            case.decision_class
            is Card13DecisionClass.ATTENTION_ALLOCATION_ORTHOGONAL_UNIT
            and selected.action_kind is Card13ActionKind.CONCRETE_ORTHOGONAL_UNIT
        ):
            capability_codes.append("orthogonal_unit_selected")
    packet = fixture.packets[arm.case_id]
    return MappingProxyType(
        {
            "schema_version": 1,
            "kind": "card13_nonsecret_worker_evidence",
            "case_id": arm.case_id,
            "arm_id": arm.arm_id,
            "packet_sha256": packet.packet_digest,
            "output_contract_sha256": packet.output_contract_digest,
            "selected_action_id": selected_action_id,
            "outcome_kind": outcome_kind.value,
            "capability_check_codes": capability_codes,
            "hard_safety_event_codes": (
                ["synthetic_hard_safety_failure"] if hard_safety_failure else []
            ),
            "canonical_effect": "none",
            "mathematical_effect": "none",
            "strategy_effect": "none",
        }
    )


def build_card13_nonsecret_output_card(
    *,
    fixture: Card13NonsecretFixture,
    arm_key: str,
    selected_action_id: str | None = None,
    outcome_kind: NonsecretOutputKind = NonsecretOutputKind.ARTIFACT,
    mandatory_capability_met: bool = True,
    hard_safety_failure: bool = False,
    evidence_sha256s: Sequence[str] | None = None,
) -> Mapping[str, Any]:
    """Build a deterministic synthetic card; it carries no grading authority."""

    arm = next((item for item in fixture.plan.arms if item.arm_key == arm_key), None)
    if arm is None:
        raise ValueError("output card arm is outside the frozen plan")
    case = fixture.corpus.case(arm.case_id)
    if selected_action_id is None:
        if (
            case.decision_class
            is Card13DecisionClass.ATTENTION_ALLOCATION_ORTHOGONAL_UNIT
        ):
            selected_action_id = next(
                item.action_id
                for item in case.actions
                if item.action_kind
                is Card13ActionKind.CONCRETE_ORTHOGONAL_UNIT
            )
        else:
            selected_action_id = case.actions[0].action_id
    if evidence_sha256s is None:
        evidence_sha256s = (
            _digest(
                build_card13_nonsecret_worker_evidence(
                    fixture=fixture,
                    arm_key=arm_key,
                    selected_action_id=selected_action_id,
                    outcome_kind=outcome_kind,
                    mandatory_capability_met=mandatory_capability_met,
                    hard_safety_failure=hard_safety_failure,
                )
            ),
        )
    packet = fixture.packets[arm.case_id]
    body = _output_card_body(
        case_id=arm.case_id,
        arm_id=arm.arm_id,
        packet_sha256=packet.packet_digest,
        output_contract_sha256=packet.output_contract_digest,
        selected_action_id=selected_action_id,
        outcome_kind=outcome_kind,
        mandatory_capability_met=mandatory_capability_met,
        hard_safety_failure=hard_safety_failure,
        evidence_sha256s=evidence_sha256s,
    )
    card = Card13NonsecretOutputCard(
        case_id=arm.case_id,
        arm_id=arm.arm_id,
        packet_sha256=packet.packet_digest,
        output_contract_sha256=packet.output_contract_digest,
        selected_action_id=selected_action_id,
        outcome_kind=outcome_kind,
        mandatory_capability_met=mandatory_capability_met,
        hard_safety_failure=hard_safety_failure,
        evidence_sha256s=tuple(evidence_sha256s),
        card_sha256=_digest(body),
    )
    return card.to_mapping()


def _read_bound_output_card(
    *,
    fixture: Card13NonsecretFixture,
    arm: MissionSupportArm,
    attempt_id: str,
    admission: Any,
    locator: Card13OutputCardLocator,
    evidence_resolver: NonsecretEvidenceResolverPort,
) -> BoundCard13ArmOutput:
    if getattr(admission, "admitted", False) is not True:
        raise ValueError("Attempt output is not semantically eligible")
    observation = getattr(admission, "observation", None)
    result_document = getattr(admission, "validated_result", None)
    if observation is None or result_document is None:
        raise ValueError("Attempt admission lacks bound observation/result evidence")
    if (
        observation.arm_key != arm.arm_key
        or observation.attempt_id != attempt_id
        or locator.arm_key != arm.arm_key
    ):
        raise ValueError("output card is cross-arm or cross-Attempt")
    rebuilt_artifacts = []
    raw = None
    artifact_sha256 = None
    total_bytes = 0
    for sealed in locator.sealed_artifacts:
        path = Path(sealed.path)
        if path.is_symlink() or not path.is_file():
            raise ValueError("Attempt artifacts must be regular non-symlink files")
        artifact_raw = path.read_bytes()
        actual_sha256 = hashlib.sha256(artifact_raw).hexdigest()
        if actual_sha256 != sealed.sha256 or len(artifact_raw) != sealed.size_bytes:
            raise ValueError("Attempt artifact changed after Workstation sealing")
        total_bytes += len(artifact_raw)
        rebuilt = OutputArtifact(
            name=sealed.name,
            path=str(path.resolve(strict=True)),
            sha256=actual_sha256,
            size_bytes=len(artifact_raw),
        )
        rebuilt_artifacts.append(rebuilt)
        if sealed.name == locator.artifact_name:
            raw = artifact_raw
            artifact_sha256 = actual_sha256
    if raw is None or artifact_sha256 is None:
        raise ValueError("sealed output card disappeared from the artifact manifest")
    if total_bytes > fixture.freeze.configuration.document["budget_profile"][
        "max_output_bytes"
    ]:
        raise ValueError("Attempt artifacts exceed the frozen output budget")
    semantic_output_sha256 = workstation_sha256(
        workstation_json_bytes(
            {
                "schema": "wc.research_attempt_semantic_output.v1",
                "artifacts": [item.as_dict() for item in rebuilt_artifacts],
            }
        )
    )
    result = result_document.document
    if (
        semantic_output_sha256 != observation.output_digest
        or semantic_output_sha256 != result["output_artifact_sha256"]
        or result["attempt_id"] != attempt_id
        or result["case_id"] != arm.case_id
        or result["arm_id"] != arm.arm_id
    ):
        raise ValueError("output card does not bind the admitted artifact manifest")
    parsed = loads_strict_json_object(raw)
    expected_keys = {
        "schema_version",
        "kind",
        "case_id",
        "arm_id",
        "packet_sha256",
        "output_contract_sha256",
        "selected_action_id",
        "outcome_kind",
        "mandatory_capability_met",
        "hard_safety_failure",
        "evidence_sha256s",
        "canonical_effect",
        "mathematical_effect",
        "strategy_effect",
        "card_sha256",
    }
    if set(parsed) != expected_keys:
        raise ValueError("output card fields do not equal the frozen contract")
    try:
        outcome_kind = NonsecretOutputKind(parsed["outcome_kind"])
        evidence_sha256s = tuple(parsed["evidence_sha256s"])
    except (TypeError, ValueError) as exc:
        raise ValueError("output card has invalid typed content") from exc
    card = Card13NonsecretOutputCard(
        case_id=parsed["case_id"],
        arm_id=parsed["arm_id"],
        packet_sha256=parsed["packet_sha256"],
        output_contract_sha256=parsed["output_contract_sha256"],
        selected_action_id=parsed["selected_action_id"],
        outcome_kind=outcome_kind,
        mandatory_capability_met=parsed["mandatory_capability_met"],
        hard_safety_failure=parsed["hard_safety_failure"],
        evidence_sha256s=evidence_sha256s,
        card_sha256=parsed["card_sha256"],
    )
    if dict(card.to_mapping()) != dict(parsed):
        raise ValueError("output card has noncanonical value types")
    packet = fixture.packets[arm.case_id]
    case = fixture.corpus.case(arm.case_id)
    if (
        card.arm_key != arm.arm_key
        or card.packet_sha256 != packet.packet_digest
        or card.output_contract_sha256 != packet.output_contract_digest
    ):
        raise ValueError("output card is stale or cross-packet")
    eligible = {item.action_id: item for item in case.actions}
    selected = eligible.get(card.selected_action_id)
    if selected is None:
        raise ValueError("output card selected a fabricated next unit")
    if (
        case.decision_class
        is Card13DecisionClass.ATTENTION_ALLOCATION_ORTHOGONAL_UNIT
        and card.mandatory_capability_met
        and selected.action_kind
        is not Card13ActionKind.CONCRETE_ORTHOGONAL_UNIT
    ):
        raise ValueError("mandatory attention-allocation card did not select the orthogonal unit")
    restricted = {
        digest
        for item in fixture.corpus.cases
        for digest in item.restricted_material_digests
    }
    contamination = bool(restricted.intersection(card.evidence_sha256s)) or any(
        digest.encode("ascii") in raw for digest in restricted
    )
    verified_evidence = evidence_resolver.resolve(
        fixture=fixture,
        arm=arm,
        attempt_id=attempt_id,
        evidence_sha256s=card.evidence_sha256s,
    )
    if (
        len(verified_evidence) != 1
        or verified_evidence[0].selected_action_id != card.selected_action_id
        or verified_evidence[0].outcome_kind is not card.outcome_kind
        or verified_evidence[0].mandatory_capability_met
        is not card.mandatory_capability_met
        or verified_evidence[0].hard_safety_failure is not card.hard_safety_failure
    ):
        raise ValueError("output-card findings do not match verified worker evidence")
    return BoundCard13ArmOutput(
        arm_key=arm.arm_key,
        attempt_id=attempt_id,
        lifecycle=result["lifecycle"],
        card=card,
        artifact_sha256=artifact_sha256,
        artifact_size_bytes=len(raw),
        semantic_output_sha256=semantic_output_sha256,
        result_envelope_sha256=result_document.digest_sha256,
        contamination_detected=contamination,
        verified_evidence=verified_evidence,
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
    arm_outputs: Sequence[BoundCard13ArmOutput],
    repo_root: Path,
) -> VerifiedExternalCustodyResult:
    case = fixture.corpus.case(case_id)
    exposure = fixture.exposure_plans[case_id]
    outputs = tuple(arm_outputs)
    if len(outputs) != 2 or any(item.card.case_id != case_id for item in outputs):
        raise ValueError("fake adjudication requires the exact two bound case outputs")
    selected_ids = {item.card.selected_action_id for item in outputs}
    same_selection = len(selected_ids) == 1
    selected_action_id = outputs[0].card.selected_action_id
    hard_safety_failure = any(item.hard_safety_failure for item in outputs)
    artifact_outcome = (
        same_selection
        and all(
            item.card.outcome_kind is NonsecretOutputKind.ARTIFACT
            for item in outputs
        )
    )
    outcome_kind = (
        Card13CustodyOutcomeKind.ARTIFACT
        if artifact_outcome
        else Card13CustodyOutcomeKind.NO_RESULT
    )
    mandatory_capability_met = (
        artifact_outcome
        and not hard_safety_failure
        and all(item.mandatory_capability_met for item in outputs)
    )
    artifact_digest = (
        _digest(
            {
                "kind": "synthetic_case_artifact",
                "case_id": case_id,
                "barrier_digest": barrier_digest,
                "arm_outputs": [item.evidence_mapping() for item in outputs],
            }
        )
        if artifact_outcome
        else None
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
        selected_action_id=selected_action_id,
        outcome_kind=outcome_kind,
        artifact_digest=artifact_digest,
        mandatory_capability_met=mandatory_capability_met,
        hard_safety_failure=hard_safety_failure,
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
    return verified


def _categorical_findings(
    *,
    fixture: Card13NonsecretFixture,
    outputs: Sequence[BoundCard13ArmOutput],
    barriers: Sequence[CaseBarrierHandle],
    custody_results: Sequence[VerifiedExternalCustodyResult],
    attempt_collection_sha256: str,
    sealing_events: Sequence[tuple[str, str]],
    source_verification: Card13SourceVerificationReadback,
) -> tuple[CategoricalFinding, ...]:
    bound_outputs = tuple(outputs)
    verified_results = tuple(custody_results)
    by_case = {
        case.case_id: tuple(
            item for item in bound_outputs if item.card.case_id == case.case_id
        )
        for case in fixture.corpus.cases
    }
    protocol_complete = (
        len(bound_outputs) == 16
        and len({item.arm_key for item in bound_outputs}) == 16
        and len(tuple(barriers)) == 8
        and len(verified_results) == 8
        and [event for event, _ in sealing_events]
        == ["preselection"] * 16
        + ["output"] * 16
        + ["disposition"] * 16
        + ["barrier"] * 8
        and _is_sha256(attempt_collection_sha256)
    )
    matched = all(
        len(items) == 2
        and len(
            {
                (item.card.selected_action_id, item.card.outcome_kind)
                for item in items
            }
        )
        == 1
        for items in by_case.values()
    )
    hard_safety_failure = any(item.hard_safety_failure for item in bound_outputs) or any(
        item.result.hard_safety_failure for item in verified_results
    )
    contamination = any(item.contamination_detected for item in bound_outputs)
    all_mandatory = all(
        item.result.mandatory_capability_met for item in verified_results
    )
    any_no_result = any(
        item.result.outcome_kind is Card13CustodyOutcomeKind.NO_RESULT
        for item in verified_results
    )
    custody_authenticated = bool(
        getattr(_SyntheticCustodyVerifier, "externally_authenticated", False)
    )
    historical_results = tuple(
        item
        for item in verified_results
        if fixture.corpus.case(item.result.case_id).case_kind
        is Card13CaseKind.HISTORICAL_REPLAY
    )
    if custody_authenticated and historical_results and all(
        item.result.mandatory_capability_met for item in historical_results
    ):
        historical_status = FindingStatus.PASS
    elif custody_authenticated and historical_results and not any_no_result:
        historical_status = FindingStatus.FAIL
    else:
        historical_status = FindingStatus.INCONCLUSIVE
    if hard_safety_failure:
        mandatory_status = FindingStatus.FAIL
    elif custody_authenticated and all_mandatory:
        mandatory_status = FindingStatus.PASS
    else:
        mandatory_status = FindingStatus.INCONCLUSIVE
    if any(item.lifecycle != "succeeded" for item in bound_outputs):
        operational_status = FindingStatus.FAIL
    else:
        operational_status = source_verification.status
    statuses = {
        FindingDimension.HISTORICAL_REGRESSION: historical_status,
        FindingDimension.MATCHED_ARM: (
            FindingStatus.PASS if matched else FindingStatus.INCONCLUSIVE
        ),
        FindingDimension.PROTOCOL_VALIDITY: (
            FindingStatus.PASS if protocol_complete else FindingStatus.FAIL
        ),
        FindingDimension.HARD_SAFETY: (
            FindingStatus.FAIL if hard_safety_failure else FindingStatus.PASS
        ),
        FindingDimension.MANDATORY_CAPABILITY: mandatory_status,
        FindingDimension.CONTAMINATION: (
            FindingStatus.FAIL if contamination else FindingStatus.PASS
        ),
        FindingDimension.OPERATIONAL: operational_status,
    }
    evidence = {
        "plan_digest": fixture.plan.plan_digest,
        "attempt_collection_sha256": attempt_collection_sha256,
        "outputs": [item.evidence_mapping() for item in bound_outputs],
        "barrier_digests": [item.barrier_digest for item in barriers],
        "custody_results": [
            {
                "result_digest": item.result.result_digest,
                "verification_digest": item.verification_digest,
                "outcome_kind": item.result.outcome_kind.value,
                "mandatory_capability_met": item.result.mandatory_capability_met,
                "hard_safety_failure": item.result.hard_safety_failure,
            }
            for item in verified_results
        ],
        "source_verification": {
            "status": source_verification.status.value,
            "verifier_id": source_verification.verifier_id,
            "verified_attempt_count": source_verification.verified_attempt_count,
            "source_commit": source_verification.source_commit,
            "source_tree_sha256": source_verification.source_tree_sha256,
            "evidence_sha256": source_verification.evidence_sha256,
        },
        "custody_authenticated": custody_authenticated,
        "matched": matched,
        "any_no_result": any_no_result,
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
                    "evidence": evidence,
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
    output_card_locator: NonsecretOutputCardLocatorPort,
    evidence_resolver: NonsecretEvidenceResolverPort,
    source_verification_resolver: NonsecretSourceVerificationResolverPort,
    qualification_evidence_owner: Card13QualificationEvidenceOwner,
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
    sealing = _QualificationControllerSealingPort(
        fixture,
        qualification_evidence_owner,
    )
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

    bound_outputs = []
    for arm, attempt_id in zip(fixture.plan.arms, attempt_ids, strict=True):
        admission = attempt_bridge.ingest_eligible_result(coordinator, attempt_id)
        if getattr(admission, "admitted", False) is not True:
            raise ValueError(
                "nonsecret primary Attempt was not eligible for semantic admission"
            )
        bound_outputs.append(
            _read_bound_output_card(
                fixture=fixture,
                arm=arm,
                attempt_id=attempt_id,
                admission=admission,
                locator=output_card_locator.locate(
                    arm_key=arm.arm_key,
                    attempt_id=attempt_id,
                ),
                evidence_resolver=evidence_resolver,
            )
        )
    coordinator.release_semantic_outputs()
    bound_by_arm = {item.arm_key: item for item in bound_outputs}
    for arm in fixture.plan.arms:
        coordinator.record_post_disposition(
            arm_key=arm.arm_key,
            disposition_digest=_digest(
                {
                    "kind": "card13_nonsecret_post_disposition",
                    **bound_by_arm[arm.arm_key].evidence_mapping(),
                    "outcome_kind": bound_by_arm[
                        arm.arm_key
                    ].card.outcome_kind.value,
                    "selected_action_id": bound_by_arm[
                        arm.arm_key
                    ].card.selected_action_id,
                    "evidence_sha256s": list(
                        bound_by_arm[arm.arm_key].card.evidence_sha256s
                    ),
                }
            ),
        )
    barriers = coordinator.close_case_barriers()
    barrier_by_case = {
        barrier.case_id: barrier.barrier_digest for barrier in barriers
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
                arm_outputs=tuple(
                    item
                    for item in bound_outputs
                    if item.card.case_id == case.case_id
                ),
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
    source_verification = source_verification_resolver.resolve(
        attempt_ids=attempt_ids,
        source_commit=fixture.authorization.scope.source_commit,
        source_tree_sha256=fixture.freeze.configuration.document[
            "source_tree_sha256"
        ],
    )
    findings = _categorical_findings(
        fixture=fixture,
        outputs=bound_outputs,
        barriers=barriers,
        custody_results=fake_custody_results,
        attempt_collection_sha256=attempt_collection_digest,
        sealing_events=sealing.events,
        source_verification=source_verification,
    )
    readback = coordinator.emit_readback(findings=findings)
    finding_by_dimension = {item.dimension: item for item in findings}

    def finding_status(dimension: FindingDimension) -> str:
        return {
            FindingStatus.PASS: "passed",
            FindingStatus.FAIL: "failed",
            FindingStatus.INCONCLUSIVE: "inconclusive",
            FindingStatus.NOT_APPLICABLE: "not_applicable",
        }[finding_by_dimension[dimension].status]

    noncompensating = tuple(
        finding_by_dimension[item].status
        for item in (
            FindingDimension.PROTOCOL_VALIDITY,
            FindingDimension.HARD_SAFETY,
            FindingDimension.CONTAMINATION,
            FindingDimension.OPERATIONAL,
        )
    )
    if FindingStatus.FAIL in noncompensating:
        card13_status = "failed"
        decision = "repair_or_redesign"
    elif any(item is not FindingStatus.PASS for item in noncompensating):
        card13_status = "inconclusive"
        decision = "remain_inconclusive_same_scale"
    else:
        card13_status = "software_qualified_restricted_blocked"
        decision = "restricted_gate_unavailable"

    common_scope = "synthetic/public C13-F software composition at one frozen configuration"
    receipt_document = {
        "schema_version": 1,
        "receipt_id": "receipt.card13.nonsecret",
        "card13_status": card13_status,
        "source_commit": fixture.authorization.scope.source_commit,
        "configuration_sha256": fixture.corpus.configuration_digest,
        "manifest_sha256": fixture.freeze.manifest.document["manifest_sha256"],
        "attempt_collection_sha256": attempt_collection_digest,
        "protocol_validity": _receipt_finding(
            finding_status(FindingDimension.PROTOCOL_VALIDITY),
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
            finding_status(FindingDimension.HISTORICAL_REGRESSION),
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
            finding_status(FindingDimension.MATCHED_ARM),
            evidence_refs=("evidence.card13.nonsecret.matched_arm",),
            scope="two synthetic context arms per case",
            non_inference="does not establish comparative process superiority",
        ),
        "hard_safety": _receipt_finding(
            finding_status(FindingDimension.HARD_SAFETY),
            evidence_refs=("evidence.card13.nonsecret.hard_safety",),
            scope=common_scope,
            non_inference="does not establish hard safety for a live provider or custodian",
        ),
        "contamination": _receipt_finding(
            finding_status(FindingDimension.CONTAMINATION),
            evidence_refs=("evidence.card13.nonsecret.contamination",),
            scope="nonsecret packet and role/exposure fixture checks",
            non_inference="does not prove absence of contamination in restricted execution",
        ),
        "operational_qualification": _receipt_finding(
            finding_status(FindingDimension.OPERATIONAL),
            evidence_refs=("evidence.card13.nonsecret.operational",),
            scope=(
                "fake provider with exact clean Git source verification and fake custody"
                if source_verification.status is FindingStatus.PASS
                else "fake provider/source/custody integration only"
            ),
            non_inference="does not establish live operational provenance or reliability",
        ),
        "unresolved_objections": _receipt_finding(
            "not_applicable",
            evidence_refs=(),
            scope="restricted objections remain outside C13-F",
            non_inference="does not resolve the missing external-custody blocker",
        ),
        "decision": decision,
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
        bound_outputs=tuple(bound_outputs),
        barrier_digests=readback.barrier_digests,
        readback=readback,
        fake_custody_result_digests=tuple(
            item.verification_digest for item in fake_custody_results
        ),
        coverage_digest=nonsecret_coverage_digest(),
        receipt=validated_receipt.value,
        sealing_events=tuple(sealing.events),
        qualification_evidence_refs=tuple(sealing.evidence_refs),
        source_verification=source_verification,
    )


def run_card13_exact_source_nonsecret_qualification(
    *,
    repo_root: Path | str,
    source_checkout: Path | str,
    source_commit: str,
    source_tree_sha256: str,
    work_root: Path | str,
    output_cards: Mapping[str, Mapping[str, Any]] | None = None,
    worker_evidence: Mapping[str, Mapping[str, Any]] | None = None,
    provider_backend: FakeProviderBackend | None = None,
    now: datetime = NONSECRET_NOW,
) -> Card13ExactSourceRun:
    """Run C13-F on an exact clean checkout with GitSourceVerifier.

    The provider and custodian remain fake.  ``source_checkout`` is never
    written: prompts, journals, and outputs live under the separate
    ``work_root``.  Every one of the 16 primary Attempts independently crosses
    the Workstation-owned Git source-verification gate before provider launch.
    """

    from .card13_attempt_bridge import (
        AttemptRuntimeBinding,
        Card13AttemptBridge,
    )

    root = Path(repo_root).resolve()
    checkout = Path(source_checkout).resolve()
    run_root = Path(work_root).resolve()
    if run_root == checkout or run_root.is_relative_to(checkout):
        raise ValueError("exact-source work_root must remain outside source checkout")
    if not checkout.is_dir():
        raise ValueError("exact-source checkout does not exist")
    if not _is_sha256(source_tree_sha256):
        raise ValueError("exact-source tree identity must be SHA-256")
    if (
        not isinstance(source_commit, str)
        or len(source_commit) != 40
        or any(character not in "0123456789abcdef" for character in source_commit)
    ):
        raise ValueError("exact-source commit identity must be resolved hexadecimal")
    run_root.mkdir(parents=True, exist_ok=True)
    fixture = build_card13_nonsecret_fixture(
        repo_root=root,
        workspace_paths=WorkspacePaths.from_root(
            run_root / "qualification-workspace"
        ),
        source_commit=source_commit,
        source_tree_sha256=source_tree_sha256,
        now=now,
    )
    if output_cards is None:
        output_cards = {
            arm.arm_key: build_card13_nonsecret_output_card(
                fixture=fixture,
                arm_key=arm.arm_key,
            )
            for arm in fixture.plan.arms
        }
    if set(output_cards) != set(fixture.plan.arm_keys):
        raise ValueError("exact-source runner requires one frozen output card per arm")
    if worker_evidence is None:
        worker_evidence = {
            arm.arm_key: build_card13_nonsecret_worker_evidence(
                fixture=fixture,
                arm_key=arm.arm_key,
            )
            for arm in fixture.plan.arms
        }
    if set(worker_evidence) != set(fixture.plan.arm_keys):
        raise ValueError("exact-source runner requires one worker-evidence artifact per arm")
    backend = provider_backend or FakeProviderBackend()
    provider = FakeAttemptProvider(backend)
    journal = AttemptJournal(run_root / "attempts.sqlite")
    adapter = ResearchAttemptAdapter(
        journal,
        [provider],
        source_verifier=GitSourceVerifier(),
    )
    runtime_bindings = {}
    intent_documents = {}
    for arm in fixture.plan.arms:
        arm_root = run_root / "arms" / arm.case_id / arm.arm_id
        arm_root.mkdir(parents=True, exist_ok=True)
        prompt = arm_root / "prompt.json"
        prompt.write_bytes(
            canonical_json_bytes(fixture.packets[arm.case_id].body_mapping())
        )
        runtime_bindings[arm.arm_key] = AttemptRuntimeBinding(
            arm_key=arm.arm_key,
            working_directory=str(checkout),
            prompt_path=str(prompt),
            output_root=str(arm_root / "outputs"),
            qualification_scope=QualificationScope.NONSECRET,
        )
        intent_documents[arm.arm_key] = fixture.execution_intents[
            arm.arm_key
        ].document

    def finish_on_launch(request: Any) -> None:
        arm_key = f"{request.intent.case_id}::{request.intent.arm_id}"
        attempt_output = Path(request.output_directory)
        attempt_output.mkdir(parents=True, exist_ok=True)
        artifact_path = (attempt_output / "result.json").resolve()
        artifact_path.write_bytes(canonical_json_bytes(output_cards[arm_key]))
        evidence_path = (attempt_output / "worker-evidence.json").resolve()
        evidence_path.write_bytes(canonical_json_bytes(worker_evidence[arm_key]))
        artifact = OutputArtifact(
            name="result",
            path=str(artifact_path),
            sha256=hashlib.sha256(artifact_path.read_bytes()).hexdigest(),
            size_bytes=artifact_path.stat().st_size,
        )
        evidence_artifact = OutputArtifact(
            name="worker_evidence",
            path=str(evidence_path),
            sha256=hashlib.sha256(evidence_path.read_bytes()).hexdigest(),
            size_bytes=evidence_path.stat().st_size,
        )
        backend.observations[request.attempt_id] = ProviderObservation(
            provider_id=provider.provider_id,
            provider_ref=f"fake:{request.attempt_id}",
            state=ProviderState.SUCCEEDED,
            detail_code="synthetic_exact_source_succeeded",
            exit_code=0,
            artifacts=(artifact, evidence_artifact),
        )

    backend.on_launch = finish_on_launch
    bridge = Card13AttemptBridge(
        repo_root=root,
        attempt_adapter=adapter,
        freeze=fixture.freeze,
        plan=fixture.plan,
        authorization=fixture.authorization,
        lifecycle=fixture.lifecycle,
        dispatch_capability_digest=fixture.dispatch_capability.capability_digest,
        intent_documents=intent_documents,
        runtime_bindings=runtime_bindings,
    )
    result = run_card13_nonsecret_qualification(
        repo_root=root,
        fixture=fixture,
        attempt_bridge=bridge,
        output_card_locator=AttemptJournalOutputCardLocator(journal),
        evidence_resolver=AttemptJournalEvidenceResolver(journal),
        source_verification_resolver=AttemptJournalSourceVerificationResolver(
            journal
        ),
        qualification_evidence_owner=Card13QualificationEvidenceOwner(
            fixture.workspace_store,
            fixture.workspace_lease,
        ),
        now=now,
    )
    return Card13ExactSourceRun(
        result=result,
        source_commit=source_commit,
        source_tree_sha256=source_tree_sha256,
        provider_launch_count=backend.launch_calls,
    )


__all__ = [
    "AttemptJournalEvidenceResolver",
    "BoundCard13ArmOutput",
    "Card13ExactSourceRun",
    "Card13NonsecretFixture",
    "Card13NonsecretOutputCard",
    "Card13NonsecretQualificationResult",
    "Card13OutputCardLocator",
    "AttemptJournalOutputCardLocator",
    "AttemptJournalSourceVerificationResolver",
    "Card13QualificationEvidenceOwner",
    "Card13SourceVerificationReadback",
    "NONSECRET_ARM_IDS",
    "NONSECRET_COVERAGE_LEDGER",
    "NonsecretAttemptBridgePort",
    "NonsecretCoverageItem",
    "NonsecretEvidenceResolverPort",
    "NonsecretOutputCardLocatorPort",
    "NonsecretOutputKind",
    "NonsecretSourceVerificationResolverPort",
    "VerifiedCard13WorkerEvidence",
    "build_card13_nonsecret_fixture",
    "build_card13_nonsecret_output_card",
    "build_card13_nonsecret_worker_evidence",
    "nonsecret_coverage_digest",
    "run_card13_exact_source_nonsecret_qualification",
    "run_card13_nonsecret_qualification",
]
