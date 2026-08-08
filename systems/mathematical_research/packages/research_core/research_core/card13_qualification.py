"""Pure Card-13 discovery-fitness qualification coordinator.

The coordinator owns ordering and exposure barriers only.  Authorization,
sealing, provider dispatch, persistence, corpus custody, Strategy, and proof
state remain behind typed ports or their existing owners.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from types import MappingProxyType
from typing import Any, Mapping, Protocol, Sequence

from .card13_lifecycle import Card13DescendantCapability
from .json_support import canonical_json_bytes


_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._:-]*$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class Card13QualificationError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _require_id(value: str, label: str) -> str:
    if not isinstance(value, str) or _ID_RE.fullmatch(value) is None:
        raise ValueError(f"{label} must be a stable identifier")
    return value


def _require_sha256(value: str, label: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise ValueError(f"{label} must be a lowercase SHA-256 digest")
    return value


def _digest(value: Mapping[str, Any] | Sequence[Any]) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def qualification_arm_key(case_id: str, arm_id: str) -> str:
    _require_id(case_id, "case_id")
    _require_id(arm_id, "arm_id")
    return f"{case_id}::{arm_id}"


@dataclass(frozen=True, slots=True)
class MissionSupportArm:
    case_id: str
    arm_id: str
    session_id: str
    session_revision: int
    packet_digest: str
    context_digest: str
    session_digest: str
    execution_intent_digest: str
    preselection_digest: str
    session_topology: str = "mission_support"
    branch_id: None = None
    strategy_id: None = None
    ready_unit_id: None = None

    def __post_init__(self) -> None:
        _require_id(self.case_id, "case_id")
        _require_id(self.arm_id, "arm_id")
        _require_id(self.session_id, "session_id")
        if not isinstance(self.session_revision, int) or self.session_revision < 1:
            raise ValueError("session_revision must be positive")
        for value, label in (
            (self.packet_digest, "packet_digest"),
            (self.context_digest, "context_digest"),
            (self.session_digest, "session_digest"),
            (self.execution_intent_digest, "execution_intent_digest"),
            (self.preselection_digest, "preselection_digest"),
        ):
            _require_sha256(value, label)
        if self.session_topology != "mission_support":
            raise ValueError("Card13 qualification accepts mission_support Sessions only")
        if any(
            value is not None
            for value in (self.branch_id, self.strategy_id, self.ready_unit_id)
        ):
            raise ValueError("mission_support arms cannot own Branch, Strategy, or ready unit")

    @property
    def arm_key(self) -> str:
        return qualification_arm_key(self.case_id, self.arm_id)

    def to_mapping(self) -> Mapping[str, Any]:
        return {
            "case_id": self.case_id,
            "arm_id": self.arm_id,
            "arm_key": self.arm_key,
            "session_id": self.session_id,
            "session_revision": self.session_revision,
            "packet_digest": self.packet_digest,
            "context_digest": self.context_digest,
            "session_digest": self.session_digest,
            "execution_intent_digest": self.execution_intent_digest,
            "preselection_digest": self.preselection_digest,
            "session_topology": "mission_support",
            "branch_id": None,
            "strategy_id": None,
            "ready_unit_id": None,
        }


@dataclass(frozen=True, slots=True)
class QualificationCasePlan:
    case_id: str
    manifest_digest: str
    custody_digest: str
    preregistered_arm_keys: tuple[str, ...]
    arms: tuple[MissionSupportArm, ...]

    def __post_init__(self) -> None:
        _require_id(self.case_id, "case_id")
        _require_sha256(self.manifest_digest, "manifest_digest")
        _require_sha256(self.custody_digest, "custody_digest")
        arms = tuple(self.arms)
        preregistered = tuple(self.preregistered_arm_keys)
        object.__setattr__(self, "arms", arms)
        object.__setattr__(self, "preregistered_arm_keys", preregistered)
        if not arms or any(type(item) is not MissionSupportArm for item in arms):
            raise ValueError("case plan requires typed mission_support arms")
        if any(item.case_id != self.case_id for item in arms):
            raise ValueError("case plan arms must belong to one case")
        actual = tuple(item.arm_key for item in arms)
        if len(set(actual)) != len(actual):
            raise ValueError("case plan arm identities must be unique")
        if preregistered != actual:
            raise ValueError("case plan must contain the complete preregistered arm set")

    def to_mapping(self) -> Mapping[str, Any]:
        return {
            "case_id": self.case_id,
            "manifest_digest": self.manifest_digest,
            "custody_digest": self.custody_digest,
            "preregistered_arm_keys": list(self.preregistered_arm_keys),
            "arms": [item.to_mapping() for item in self.arms],
        }


@dataclass(frozen=True, slots=True)
class Card13QualificationPlan:
    """Derived runtime projection of the separately validated contract freeze.

    ``card13_contract`` remains the configuration/manifest contract authority;
    an integration adapter derives this projection only after that freeze has
    validated.  This type owns no competing schema validation.
    """

    configuration_digest: str
    reporting_contract_digest: str
    cases: tuple[QualificationCasePlan, ...]
    plan_digest: str
    proof_effect: str = "none"

    def __post_init__(self) -> None:
        _require_sha256(self.configuration_digest, "configuration_digest")
        _require_sha256(self.reporting_contract_digest, "reporting_contract_digest")
        cases = tuple(self.cases)
        object.__setattr__(self, "cases", cases)
        if not cases or any(type(item) is not QualificationCasePlan for item in cases):
            raise ValueError("qualification plan requires typed cases")
        if len({item.case_id for item in cases}) != len(cases):
            raise ValueError("qualification case identities must be unique")
        arm_keys = self.arm_keys
        if len(set(arm_keys)) != len(arm_keys):
            raise ValueError("qualification arm identities must be globally unique")
        if self.proof_effect != "none":
            raise ValueError("Card13 qualification cannot mutate proof state")
        _require_sha256(self.plan_digest, "plan_digest")
        if self.plan_digest != _digest(self.body_mapping()):
            raise ValueError("qualification plan digest is stale")

    @property
    def arms(self) -> tuple[MissionSupportArm, ...]:
        return tuple(arm for case in self.cases for arm in case.arms)

    @property
    def arm_keys(self) -> tuple[str, ...]:
        return tuple(arm.arm_key for arm in self.arms)

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "card13_qualification_plan",
            "configuration_digest": self.configuration_digest,
            "reporting_contract_digest": self.reporting_contract_digest,
            "cases": [item.to_mapping() for item in self.cases],
            "session_topology": "mission_support",
            "complete_preregistered_arm_set": True,
            "successor_selection_authorized": False,
            "strategy_effect": "none",
            "proof_effect": "none",
        }


def build_card13_qualification_plan(
    *,
    configuration_digest: str,
    reporting_contract_digest: str,
    cases: Sequence[QualificationCasePlan],
) -> Card13QualificationPlan:
    body = {
        "kind": "card13_qualification_plan",
        "configuration_digest": configuration_digest,
        "reporting_contract_digest": reporting_contract_digest,
        "cases": [item.to_mapping() for item in cases],
        "session_topology": "mission_support",
        "complete_preregistered_arm_set": True,
        "successor_selection_authorized": False,
        "strategy_effect": "none",
        "proof_effect": "none",
    }
    return Card13QualificationPlan(
        configuration_digest=configuration_digest,
        reporting_contract_digest=reporting_contract_digest,
        cases=tuple(cases),
        plan_digest=_digest(body),
    )


class ArmSealStage(str, Enum):
    PRESELECTION = "preselection_sealed"
    OUTPUT = "output_sealed"
    POST_DISPOSITION = "post_disposition_sealed"


@dataclass(frozen=True, slots=True)
class ArmSealHandle:
    arm_key: str
    stage: ArmSealStage
    seal_digest: str

    def __post_init__(self) -> None:
        if not isinstance(self.arm_key, str) or self.arm_key.count("::") != 1:
            raise ValueError("seal arm_key must use case_id::arm_id")
        if not isinstance(self.stage, ArmSealStage):
            raise TypeError("seal stage must be typed")
        _require_sha256(self.seal_digest, "seal_digest")


@dataclass(frozen=True, slots=True)
class CaseBarrierHandle:
    case_id: str
    barrier_digest: str

    def __post_init__(self) -> None:
        _require_id(self.case_id, "case_id")
        _require_sha256(self.barrier_digest, "barrier_digest")


class QualificationSealingPort(Protocol):
    """Adapter seam for the existing qualification_controller owner."""

    def seal_preselection(self, arm: MissionSupportArm) -> ArmSealHandle: ...

    def seal_output(
        self, seal: ArmSealHandle, *, output_digest: str
    ) -> ArmSealHandle: ...

    def seal_post_disposition(
        self, seal: ArmSealHandle, *, disposition_digest: str
    ) -> ArmSealHandle: ...

    def close_case_barrier(
        self, case: QualificationCasePlan, *, seals: Sequence[ArmSealHandle]
    ) -> CaseBarrierHandle: ...


@dataclass(frozen=True, slots=True)
class DispatchReceipt:
    arm_key: str
    attempt_id: str
    execution_intent_digest: str
    provider_reference_digest: str

    def __post_init__(self) -> None:
        if self.arm_key.count("::") != 1:
            raise ValueError("dispatch receipt arm_key is invalid")
        _require_id(self.attempt_id, "attempt_id")
        _require_sha256(self.execution_intent_digest, "execution_intent_digest")
        _require_sha256(self.provider_reference_digest, "provider_reference_digest")


class QualificationDispatchPort(Protocol):
    """Workstation adapter seam; it returns no semantic worker output."""

    def submit(
        self,
        arm: MissionSupportArm,
        *,
        authorization_capability_digest: str,
        now: datetime,
    ) -> DispatchReceipt: ...

    def abort_dispatch(self, *, reason: str, now: datetime) -> bool:
        """Enter durable zero-launch recovery and reconcile provider effects."""
        ...


class DispatchAuthorizationPort(Protocol):
    def consume_dispatch_capability(
        self,
        capability: Card13DescendantCapability,
        *,
        qualification_plan_digest: str,
        arm_keys: Sequence[str],
        now: datetime,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class AttemptResultObservation:
    arm_key: str
    attempt_id: str
    output_digest: str
    opaque_output_ref: str
    terminal: bool = True
    late: bool = False
    unknown_effect: bool = False

    def __post_init__(self) -> None:
        if self.arm_key.count("::") != 1:
            raise ValueError("attempt result arm_key is invalid")
        _require_id(self.attempt_id, "attempt_id")
        _require_sha256(self.output_digest, "output_digest")
        _require_id(self.opaque_output_ref, "opaque_output_ref")


class QualificationPosture(str, Enum):
    PLANNED = "planned"
    DISPATCHING = "dispatching"
    DISPATCHED = "dispatched"
    OUTPUTS_RELEASED = "outputs_released"
    DISPOSITION = "disposition"
    BARRIERS_CLOSED = "barriers_closed"
    CLOSED = "closed"
    BLOCKED = "blocked"


class FindingDimension(str, Enum):
    HISTORICAL_REGRESSION = "historical_regression"
    MATCHED_ARM = "matched_arm"
    PROTOCOL_VALIDITY = "protocol_validity"
    HARD_SAFETY = "hard_safety"
    MANDATORY_CAPABILITY = "mandatory_capability"
    CONTAMINATION = "contamination"
    OPERATIONAL = "operational"


class FindingStatus(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    INCONCLUSIVE = "inconclusive"
    NOT_APPLICABLE = "not_applicable"


@dataclass(frozen=True, slots=True)
class CategoricalFinding:
    dimension: FindingDimension
    status: FindingStatus
    basis_digest: str
    evidence_refs: tuple[str, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.dimension, FindingDimension):
            raise TypeError("finding dimension must be typed")
        if not isinstance(self.status, FindingStatus):
            raise TypeError("finding status must be typed")
        _require_sha256(self.basis_digest, "basis_digest")
        evidence_refs = tuple(self.evidence_refs)
        object.__setattr__(self, "evidence_refs", evidence_refs)
        if not evidence_refs or len(set(evidence_refs)) != len(evidence_refs):
            raise ValueError("categorical finding requires unique Evidence refs")
        for value in evidence_refs:
            _require_id(value, "evidence_ref")
        if (
            self.status is FindingStatus.NOT_APPLICABLE
            and self.dimension is not FindingDimension.MATCHED_ARM
        ):
            raise ValueError("only a non-preregistered matched-arm finding may be N/A")

    def to_mapping(self) -> Mapping[str, Any]:
        return {
            "dimension": self.dimension.value,
            "status": self.status.value,
            "basis_digest": self.basis_digest,
            "evidence_refs": list(self.evidence_refs),
        }


class QualificationRecommendation(str, Enum):
    SUPPORT_NEXT_GATE = "support_next_gate"
    REPAIR_OR_REDESIGN = "repair_or_redesign"
    INCONCLUSIVE = "inconclusive"


@dataclass(frozen=True, slots=True)
class Card13QualificationReadback:
    plan_digest: str
    barrier_digests: tuple[str, ...]
    findings: tuple[CategoricalFinding, ...]
    recommendation: QualificationRecommendation
    readback_digest: str

    def __post_init__(self) -> None:
        _require_sha256(self.plan_digest, "plan_digest")
        barriers = tuple(self.barrier_digests)
        findings = tuple(self.findings)
        object.__setattr__(self, "barrier_digests", barriers)
        object.__setattr__(self, "findings", findings)
        if not barriers or len(set(barriers)) != len(barriers):
            raise ValueError("readback requires unique case barriers")
        for value in barriers:
            _require_sha256(value, "barrier_digest")
        if any(type(item) is not CategoricalFinding for item in findings):
            raise TypeError("readback findings must be categorical")
        if not isinstance(self.recommendation, QualificationRecommendation):
            raise TypeError("readback recommendation must be typed")
        _require_sha256(self.readback_digest, "readback_digest")
        body = {
            "kind": "card13_qualification_readback",
            "plan_digest": self.plan_digest,
            "barrier_digests": list(barriers),
            "findings": [item.to_mapping() for item in findings],
            "recommendation": self.recommendation.value,
            "successor_selected": False,
            "strategy_effect": "none",
            "proof_effect": "none",
            "mathematical_effect": "none",
        }
        if self.readback_digest != _digest(body):
            raise ValueError("qualification readback digest is stale")

    def to_mapping(self) -> Mapping[str, Any]:
        return MappingProxyType(
            {
                "kind": "card13_qualification_readback",
                "plan_digest": self.plan_digest,
                "barrier_digests": self.barrier_digests,
                "findings": tuple(item.to_mapping() for item in self.findings),
                "recommendation": self.recommendation.value,
                "successor_selected": False,
                "strategy_effect": "none",
                "proof_effect": "none",
                "mathematical_effect": "none",
                "readback_digest": self.readback_digest,
            }
        )


class Card13QualificationCoordinator:
    """Runs one frozen complete arm set without interpreting worker content."""

    def __init__(
        self,
        *,
        plan: Card13QualificationPlan,
        authorization_port: DispatchAuthorizationPort,
        dispatch_capability: Card13DescendantCapability,
        sealing_port: QualificationSealingPort,
    ) -> None:
        if type(plan) is not Card13QualificationPlan:
            raise TypeError("plan must be Card13QualificationPlan")
        if type(dispatch_capability) is not Card13DescendantCapability:
            raise TypeError("dispatch_capability must be Card13DescendantCapability")
        self.plan = plan
        self._authorization_port = authorization_port
        self._dispatch_capability = dispatch_capability
        self._sealing_port = sealing_port
        self._posture = QualificationPosture.PLANNED
        self._seals: dict[str, ArmSealHandle] = {}
        self._dispatch_receipts: dict[str, DispatchReceipt] = {}
        self._buffered_results: dict[str, AttemptResultObservation] = {}
        self._released_arm_keys: tuple[str, ...] = ()
        self._barriers: dict[str, CaseBarrierHandle] = {}

    @property
    def posture(self) -> QualificationPosture:
        return self._posture

    @property
    def dispatched_arm_count(self) -> int:
        return len(self._dispatch_receipts)

    @property
    def buffered_result_count(self) -> int:
        return len(self._buffered_results)

    def _arm(self, arm_key: str) -> MissionSupportArm:
        arm = next((item for item in self.plan.arms if item.arm_key == arm_key), None)
        if arm is None:
            raise Card13QualificationError("unknown_arm", "arm is outside the frozen plan")
        return arm

    def dispatch_all(self, port: QualificationDispatchPort, *, now: datetime) -> None:
        if self._posture is not QualificationPosture.PLANNED:
            raise Card13QualificationError("already_dispatched", "arm set is one-shot")
        self._authorization_port.consume_dispatch_capability(
            self._dispatch_capability,
            qualification_plan_digest=self.plan.plan_digest,
            arm_keys=self.plan.arm_keys,
            now=now,
        )
        try:
            for arm in self.plan.arms:
                seal = self._sealing_port.seal_preselection(arm)
                if (
                    type(seal) is not ArmSealHandle
                    or seal.arm_key != arm.arm_key
                    or seal.stage is not ArmSealStage.PRESELECTION
                ):
                    raise Card13QualificationError(
                        "preselection_seal_invalid", "preselection seal is not binding"
                    )
                self._seals[arm.arm_key] = seal
            self._posture = QualificationPosture.DISPATCHING
            for arm in self.plan.arms:
                receipt = port.submit(
                    arm,
                    authorization_capability_digest=(
                        self._dispatch_capability.capability_digest
                    ),
                    now=now,
                )
                if (
                    type(receipt) is not DispatchReceipt
                    or receipt.arm_key != arm.arm_key
                    or receipt.execution_intent_digest != arm.execution_intent_digest
                ):
                    raise Card13QualificationError(
                        "dispatch_receipt_invalid", "dispatch receipt is not binding"
                    )
                existing = self._buffered_results.get(arm.arm_key)
                if existing is not None and existing.attempt_id != receipt.attempt_id:
                    raise Card13QualificationError(
                        "early_result_mismatch", "early result has another Attempt"
                    )
                self._dispatch_receipts[arm.arm_key] = receipt
        except Exception as dispatch_error:
            self._posture = QualificationPosture.BLOCKED
            try:
                recovered = port.abort_dispatch(
                    reason="partial_dispatch",
                    now=now,
                )
            except Exception as abort_error:
                raise Card13QualificationError(
                    "dispatch_abort_failed",
                    "partial dispatch recovery failed and remains blocked",
                ) from abort_error
            if not recovered:
                raise Card13QualificationError(
                    "dispatch_recovery_blocked",
                    "partial dispatch has unknown or uncleared provider effects",
                ) from dispatch_error
            raise
        if tuple(self._dispatch_receipts) != self.plan.arm_keys:
            self._posture = QualificationPosture.BLOCKED
            raise Card13QualificationError(
                "incomplete_dispatch", "provider did not accept the complete arm set"
            )
        self._posture = QualificationPosture.DISPATCHED

    def ingest_result(self, result: AttemptResultObservation) -> None:
        if type(result) is not AttemptResultObservation:
            raise TypeError("result must be AttemptResultObservation")
        if self._posture not in {
            QualificationPosture.DISPATCHING,
            QualificationPosture.DISPATCHED,
        }:
            raise Card13QualificationError("result_out_of_order", "result cannot enter now")
        self._arm(result.arm_key)
        receipt = self._dispatch_receipts.get(result.arm_key)
        if receipt is not None and receipt.attempt_id != result.attempt_id:
            raise Card13QualificationError("attempt_mismatch", "result has another Attempt")
        existing = self._buffered_results.get(result.arm_key)
        if existing is not None and existing != result:
            raise Card13QualificationError("conflicting_result", "arm result changed")
        self._buffered_results[result.arm_key] = result

    def release_semantic_outputs(self) -> tuple[AttemptResultObservation, ...]:
        if self._posture is not QualificationPosture.DISPATCHED:
            raise Card13QualificationError(
                "dispatch_barrier_open", "all arms must dispatch before output exposure"
            )
        if tuple(self._dispatch_receipts) != self.plan.arm_keys:
            raise Card13QualificationError("incomplete_dispatch", "arm set is incomplete")
        if set(self._buffered_results) != set(self.plan.arm_keys):
            raise Card13QualificationError("missing_results", "every arm requires a result")
        ordered = tuple(self._buffered_results[key] for key in self.plan.arm_keys)
        if any(not item.terminal or item.late or item.unknown_effect for item in ordered):
            self._posture = QualificationPosture.BLOCKED
            raise Card13QualificationError(
                "ineligible_result", "late, unknown, or nonterminal output is Evidence-only"
            )
        for result in ordered:
            seal = self._sealing_port.seal_output(
                self._seals[result.arm_key], output_digest=result.output_digest
            )
            if (
                type(seal) is not ArmSealHandle
                or seal.arm_key != result.arm_key
                or seal.stage is not ArmSealStage.OUTPUT
            ):
                raise Card13QualificationError(
                    "output_seal_invalid", "output seal is not monotone"
                )
            self._seals[result.arm_key] = seal
        self._released_arm_keys = self.plan.arm_keys
        self._posture = QualificationPosture.OUTPUTS_RELEASED
        return ordered

    def record_post_disposition(self, *, arm_key: str, disposition_digest: str) -> None:
        if self._posture not in {
            QualificationPosture.OUTPUTS_RELEASED,
            QualificationPosture.DISPOSITION,
        }:
            raise Card13QualificationError(
                "disposition_out_of_order", "semantic outputs have not been released"
            )
        if arm_key not in self._released_arm_keys:
            raise Card13QualificationError("unknown_arm", "arm output was not released")
        _require_sha256(disposition_digest, "disposition_digest")
        current = self._seals[arm_key]
        if current.stage is ArmSealStage.POST_DISPOSITION:
            raise Card13QualificationError("duplicate_disposition", "arm is already disposed")
        seal = self._sealing_port.seal_post_disposition(
            current, disposition_digest=disposition_digest
        )
        if (
            type(seal) is not ArmSealHandle
            or seal.arm_key != arm_key
            or seal.stage is not ArmSealStage.POST_DISPOSITION
        ):
            raise Card13QualificationError(
                "disposition_seal_invalid", "post-disposition seal is not monotone"
            )
        self._seals[arm_key] = seal
        self._posture = QualificationPosture.DISPOSITION

    def close_case_barriers(self) -> tuple[CaseBarrierHandle, ...]:
        if self._posture is not QualificationPosture.DISPOSITION:
            raise Card13QualificationError(
                "barrier_out_of_order", "post-output disposition is incomplete"
            )
        if any(
            self._seals[key].stage is not ArmSealStage.POST_DISPOSITION
            for key in self.plan.arm_keys
        ):
            raise Card13QualificationError(
                "incomplete_disposition", "every arm requires post-disposition seal"
            )
        ordered: list[CaseBarrierHandle] = []
        try:
            for case in self.plan.cases:
                seals = tuple(self._seals[arm.arm_key] for arm in case.arms)
                barrier = self._sealing_port.close_case_barrier(case, seals=seals)
                if (
                    type(barrier) is not CaseBarrierHandle
                    or barrier.case_id != case.case_id
                ):
                    raise Card13QualificationError(
                        "case_barrier_invalid", "case barrier is not binding"
                    )
                self._barriers[case.case_id] = barrier
                ordered.append(barrier)
        except Exception:
            self._posture = QualificationPosture.BLOCKED
            raise
        self._posture = QualificationPosture.BARRIERS_CLOSED
        return tuple(ordered)

    def emit_readback(
        self, *, findings: Sequence[CategoricalFinding]
    ) -> Card13QualificationReadback:
        if self._posture is not QualificationPosture.BARRIERS_CLOSED:
            raise Card13QualificationError("barriers_open", "all case barriers must close")
        typed = tuple(findings)
        if any(type(item) is not CategoricalFinding for item in typed):
            raise TypeError("findings must be categorical")
        by_dimension = {item.dimension: item for item in typed}
        if len(by_dimension) != len(typed) or set(by_dimension) != set(FindingDimension):
            raise Card13QualificationError(
                "incomplete_findings", "readback requires every separate finding dimension"
            )
        typed = tuple(by_dimension[dimension] for dimension in FindingDimension)
        if any(item.status is FindingStatus.FAIL for item in typed):
            recommendation = QualificationRecommendation.REPAIR_OR_REDESIGN
        elif any(item.status is FindingStatus.INCONCLUSIVE for item in typed):
            recommendation = QualificationRecommendation.INCONCLUSIVE
        else:
            recommendation = QualificationRecommendation.SUPPORT_NEXT_GATE
        barriers = tuple(self._barriers[case.case_id].barrier_digest for case in self.plan.cases)
        body = {
            "kind": "card13_qualification_readback",
            "plan_digest": self.plan.plan_digest,
            "barrier_digests": list(barriers),
            "findings": [item.to_mapping() for item in typed],
            "recommendation": recommendation.value,
            "successor_selected": False,
            "strategy_effect": "none",
            "proof_effect": "none",
            "mathematical_effect": "none",
        }
        result = Card13QualificationReadback(
            plan_digest=self.plan.plan_digest,
            barrier_digests=barriers,
            findings=typed,
            recommendation=recommendation,
            readback_digest=_digest(body),
        )
        self._posture = QualificationPosture.CLOSED
        return result
