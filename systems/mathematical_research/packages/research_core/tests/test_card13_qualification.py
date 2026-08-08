from __future__ import annotations

import hashlib
import sys
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.card13_lifecycle import (  # noqa: E402
    Card13Action,
    Card13DescendantCapability,
)
from research_core.card13_qualification import (  # noqa: E402
    ArmSealHandle,
    ArmSealStage,
    AttemptResultObservation,
    Card13QualificationCoordinator,
    Card13QualificationError,
    CaseBarrierHandle,
    CategoricalFinding,
    DispatchReceipt,
    FindingDimension,
    FindingStatus,
    MissionSupportArm,
    QualificationCasePlan,
    QualificationPosture,
    QualificationRecommendation,
    build_card13_qualification_plan,
)


def digest(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


NOW = datetime(2026, 8, 8, 12, 0, tzinfo=timezone.utc)


class FakeAuthorizationPort:
    def __init__(self):
        self.calls = []

    def consume_dispatch_capability(
        self,
        capability,
        *,
        qualification_plan_digest,
        arm_keys,
        now,
    ):
        if capability.action is not Card13Action.DISPATCH_PREREGISTERED_ARMS:
            raise AssertionError("wrong capability action")
        if capability.qualification_plan_digest != qualification_plan_digest:
            raise AssertionError("wrong plan")
        if tuple(capability.arm_keys) != tuple(arm_keys):
            raise AssertionError("incomplete arm set")
        self.calls.append((capability.capability_digest, tuple(arm_keys), now))


class FakeSealingPort:
    def __init__(self):
        self.events = []

    def seal_preselection(self, arm):
        self.events.append(("preselection", arm.arm_key))
        return ArmSealHandle(
            arm_key=arm.arm_key,
            stage=ArmSealStage.PRESELECTION,
            seal_digest=digest(f"pre:{arm.arm_key}"),
        )

    def seal_output(self, seal, *, output_digest):
        if seal.stage is not ArmSealStage.PRESELECTION:
            raise AssertionError("output seal is not monotone")
        self.events.append(("output", seal.arm_key))
        return ArmSealHandle(
            arm_key=seal.arm_key,
            stage=ArmSealStage.OUTPUT,
            seal_digest=digest(f"output:{seal.arm_key}:{output_digest}"),
        )

    def seal_post_disposition(self, seal, *, disposition_digest):
        if seal.stage is not ArmSealStage.OUTPUT:
            raise AssertionError("disposition seal is not monotone")
        self.events.append(("disposition", seal.arm_key))
        return ArmSealHandle(
            arm_key=seal.arm_key,
            stage=ArmSealStage.POST_DISPOSITION,
            seal_digest=digest(f"post:{seal.arm_key}:{disposition_digest}"),
        )

    def close_case_barrier(self, case, *, seals):
        if tuple(item.arm_key for item in seals) != case.preregistered_arm_keys:
            raise AssertionError("barrier arm set is incomplete")
        if any(item.stage is not ArmSealStage.POST_DISPOSITION for item in seals):
            raise AssertionError("barrier closed early")
        self.events.append(("barrier", case.case_id))
        return CaseBarrierHandle(
            case_id=case.case_id,
            barrier_digest=digest(f"barrier:{case.case_id}"),
        )


class FakeDispatchPort:
    def __init__(self, *, callback=None, fail_on_arm=None, abort_result=True):
        self.callback = callback
        self.fail_on_arm = fail_on_arm
        self.abort_result = abort_result
        self.submitted = []
        self.abort_calls = []

    def submit(self, arm, *, authorization_capability_digest, now):
        if now != NOW:
            raise AssertionError("dispatch time changed")
        self.submitted.append(arm.arm_key)
        if arm.arm_key == self.fail_on_arm:
            raise RuntimeError("synthetic provider failure")
        attempt_id = f"attempt.{arm.case_id}.{arm.arm_id}"
        if self.callback is not None:
            self.callback(arm, attempt_id, len(self.submitted))
        return DispatchReceipt(
            arm_key=arm.arm_key,
            attempt_id=attempt_id,
            execution_intent_digest=arm.execution_intent_digest,
            provider_reference_digest=digest(f"provider:{arm.arm_key}"),
        )

    def abort_dispatch(self, *, reason, now):
        self.abort_calls.append((reason, now))
        return self.abort_result


class Card13QualificationTest(unittest.TestCase):
    def _arm(self, case_id, arm_id):
        return MissionSupportArm(
            case_id=case_id,
            arm_id=arm_id,
            session_id=f"session.{case_id}.{arm_id}",
            session_revision=1,
            packet_digest=digest(f"packet:{case_id}:{arm_id}"),
            context_digest=digest(f"context:{case_id}:{arm_id}"),
            session_digest=digest(f"session:{case_id}:{arm_id}"),
            execution_intent_digest=digest(f"intent:{case_id}:{arm_id}"),
            preselection_digest=digest(f"preselection:{case_id}:{arm_id}"),
        )

    def _plan(self):
        cases = []
        for case_id, arm_ids in (("case.one", ("arm.a", "arm.b")), ("case.two", ("arm.c",))):
            arms = tuple(self._arm(case_id, arm_id) for arm_id in arm_ids)
            cases.append(
                QualificationCasePlan(
                    case_id=case_id,
                    manifest_digest=digest(f"manifest:{case_id}"),
                    custody_digest=digest(f"custody:{case_id}"),
                    preregistered_arm_keys=tuple(item.arm_key for item in arms),
                    arms=arms,
                )
            )
        return build_card13_qualification_plan(
            configuration_digest=digest("configuration"),
            reporting_contract_digest=digest("reporting"),
            cases=cases,
        )

    def _capability(self, plan):
        body = {
            "kind": "card13_descendant_capability",
            "capability_id": "capability.card13.dispatch",
            "parent_authorization_digest": digest("authorization"),
            "action": Card13Action.DISPATCH_PREREGISTERED_ARMS.value,
            "qualification_plan_digest": plan.plan_digest,
            "arm_keys": list(plan.arm_keys),
            "issued_at": "2026-08-08T12:00:00Z",
            "expires_at": "2026-08-08T14:00:00Z",
            "interactive_approval_required": False,
            "may_expand_parent": False,
        }
        from research_core.json_support import canonical_json_bytes

        capability_digest = hashlib.sha256(canonical_json_bytes(body)).hexdigest()
        return Card13DescendantCapability(
            capability_id="capability.card13.dispatch",
            parent_authorization_digest=digest("authorization"),
            action=Card13Action.DISPATCH_PREREGISTERED_ARMS,
            qualification_plan_digest=plan.plan_digest,
            arm_keys=plan.arm_keys,
            issued_at=NOW,
            expires_at=datetime(2026, 8, 8, 14, 0, tzinfo=timezone.utc),
            capability_digest=capability_digest,
        )

    def _findings(self, *, failed=None, inconclusive=None):
        result = []
        for dimension in FindingDimension:
            if dimension is failed:
                status = FindingStatus.FAIL
            elif dimension is inconclusive:
                status = FindingStatus.INCONCLUSIVE
            elif dimension is FindingDimension.MATCHED_ARM:
                status = FindingStatus.NOT_APPLICABLE
            else:
                status = FindingStatus.PASS
            result.append(
                CategoricalFinding(
                    dimension=dimension,
                    status=status,
                    basis_digest=digest(f"basis:{dimension.value}:{status.value}"),
                    evidence_refs=(f"evidence.{dimension.value}",),
                )
            )
        return tuple(result)

    def _coordinator(self):
        plan = self._plan()
        auth = FakeAuthorizationPort()
        seals = FakeSealingPort()
        coordinator = Card13QualificationCoordinator(
            plan=plan,
            authorization_port=auth,
            dispatch_capability=self._capability(plan),
            sealing_port=seals,
        )
        return plan, auth, seals, coordinator

    def _complete(self, coordinator, plan):
        coordinator.dispatch_all(FakeDispatchPort(), now=NOW)
        for arm in plan.arms:
            coordinator.ingest_result(
                AttemptResultObservation(
                    arm_key=arm.arm_key,
                    attempt_id=f"attempt.{arm.case_id}.{arm.arm_id}",
                    output_digest=digest(f"output:{arm.arm_key}"),
                    opaque_output_ref=f"output.{arm.case_id}.{arm.arm_id}",
                )
            )
        coordinator.release_semantic_outputs()
        for arm in plan.arms:
            coordinator.record_post_disposition(
                arm_key=arm.arm_key,
                disposition_digest=digest(f"disposition:{arm.arm_key}"),
            )
        coordinator.close_case_barriers()

    def test_complete_arm_set_dispatches_before_early_output_can_be_exposed(self):
        plan, auth, seals, coordinator = self._coordinator()
        early_barrier_errors = []

        def callback(arm, attempt_id, ordinal):
            if ordinal != 1:
                return
            coordinator.ingest_result(
                AttemptResultObservation(
                    arm_key=arm.arm_key,
                    attempt_id=attempt_id,
                    output_digest=digest(f"output:{arm.arm_key}"),
                    opaque_output_ref=f"output.{arm.case_id}.{arm.arm_id}",
                )
            )
            try:
                coordinator.release_semantic_outputs()
            except Card13QualificationError as exc:
                early_barrier_errors.append(exc.code)

        dispatch = FakeDispatchPort(callback=callback)
        coordinator.dispatch_all(dispatch, now=NOW)
        self.assertEqual(dispatch.submitted, list(plan.arm_keys))
        self.assertEqual(early_barrier_errors, ["dispatch_barrier_open"])
        self.assertEqual(coordinator.buffered_result_count, 1)
        self.assertEqual(len(auth.calls), 1)
        self.assertEqual(
            [event for event in seals.events if event[0] == "preselection"],
            [("preselection", key) for key in plan.arm_keys],
        )

        for arm in plan.arms[1:]:
            coordinator.ingest_result(
                AttemptResultObservation(
                    arm_key=arm.arm_key,
                    attempt_id=f"attempt.{arm.case_id}.{arm.arm_id}",
                    output_digest=digest(f"output:{arm.arm_key}"),
                    opaque_output_ref=f"output.{arm.case_id}.{arm.arm_id}",
                )
            )
        released = coordinator.release_semantic_outputs()
        self.assertEqual(tuple(item.arm_key for item in released), plan.arm_keys)
        self.assertEqual(coordinator.posture, QualificationPosture.OUTPUTS_RELEASED)

        with self.assertRaisesRegex(Card13QualificationError, "incomplete"):
            coordinator.close_case_barriers()
        for arm in plan.arms:
            coordinator.record_post_disposition(
                arm_key=arm.arm_key,
                disposition_digest=digest(f"disposition:{arm.arm_key}"),
            )
        barriers = coordinator.close_case_barriers()
        self.assertEqual(tuple(item.case_id for item in barriers), ("case.one", "case.two"))

        readback = coordinator.emit_readback(findings=self._findings())
        mapping = readback.to_mapping()
        self.assertEqual(
            readback.recommendation, QualificationRecommendation.SUPPORT_NEXT_GATE
        )
        self.assertNotIn("scalar_score", mapping)
        self.assertNotIn("winner", mapping)
        self.assertFalse(mapping["successor_selected"])
        self.assertEqual(mapping["strategy_effect"], "none")
        self.assertEqual(mapping["proof_effect"], "none")

    def test_incomplete_manifest_provider_failure_and_ineligible_result_fail_closed(self):
        first = self._arm("case.one", "arm.a")
        with self.assertRaisesRegex(ValueError, "complete preregistered"):
            QualificationCasePlan(
                case_id="case.one",
                manifest_digest=digest("manifest"),
                custody_digest=digest("custody"),
                preregistered_arm_keys=(first.arm_key, "case.one::arm.missing"),
                arms=(first,),
            )
        with self.assertRaisesRegex(ValueError, "mission_support"):
            replace(first, session_topology="owned_branch")

        plan, _, _, coordinator = self._coordinator()
        failed_port = FakeDispatchPort(fail_on_arm=plan.arm_keys[1])
        with self.assertRaisesRegex(RuntimeError, "synthetic provider failure"):
            coordinator.dispatch_all(failed_port, now=NOW)
        self.assertEqual(
            failed_port.abort_calls,
            [("partial_dispatch", NOW)],
        )
        self.assertEqual(coordinator.posture, QualificationPosture.BLOCKED)
        with self.assertRaises(Card13QualificationError):
            coordinator.release_semantic_outputs()

        plan, _, _, coordinator = self._coordinator()
        coordinator.dispatch_all(FakeDispatchPort(), now=NOW)
        for arm in plan.arms:
            coordinator.ingest_result(
                AttemptResultObservation(
                    arm_key=arm.arm_key,
                    attempt_id=f"attempt.{arm.case_id}.{arm.arm_id}",
                    output_digest=digest(f"output:{arm.arm_key}"),
                    opaque_output_ref=f"output.{arm.case_id}.{arm.arm_id}",
                    late=arm is plan.arms[0],
                )
            )
        with self.assertRaisesRegex(Card13QualificationError, "Evidence-only"):
            coordinator.release_semantic_outputs()
        self.assertEqual(coordinator.posture, QualificationPosture.BLOCKED)

    def test_unclear_partial_dispatch_recovery_propagates_blocked_state(self):
        plan, _, _, coordinator = self._coordinator()
        dispatch = FakeDispatchPort(
            fail_on_arm=plan.arm_keys[1],
            abort_result=False,
        )
        with self.assertRaisesRegex(
            Card13QualificationError,
            "unknown or uncleared",
        ):
            coordinator.dispatch_all(dispatch, now=NOW)
        self.assertEqual(coordinator.posture, QualificationPosture.BLOCKED)
        self.assertEqual(
            dispatch.abort_calls,
            [("partial_dispatch", NOW)],
        )

    def test_findings_are_separate_and_noncompensating(self):
        plan, _, _, coordinator = self._coordinator()
        self._complete(coordinator, plan)
        readback = coordinator.emit_readback(
            findings=self._findings(failed=FindingDimension.HARD_SAFETY)
        )
        self.assertEqual(
            readback.recommendation, QualificationRecommendation.REPAIR_OR_REDESIGN
        )

        plan, _, _, coordinator = self._coordinator()
        self._complete(coordinator, plan)
        readback = coordinator.emit_readback(
            findings=self._findings(
                inconclusive=FindingDimension.MANDATORY_CAPABILITY
            )
        )
        self.assertEqual(
            readback.recommendation, QualificationRecommendation.INCONCLUSIVE
        )

        plan, _, _, coordinator = self._coordinator()
        self._complete(coordinator, plan)
        with self.assertRaisesRegex(Card13QualificationError, "every separate"):
            coordinator.emit_readback(findings=self._findings()[:-1])


if __name__ == "__main__":
    unittest.main()
