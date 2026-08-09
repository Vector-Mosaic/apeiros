from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TESTS_ROOT = Path(__file__).resolve().parent
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))
if str(TESTS_ROOT) not in sys.path:
    sys.path.insert(0, str(TESTS_ROOT))

from research_core.mission_model import (  # noqa: E402
    MISSION_MODEL_SCHEMA_VERSION,
    MissionTransitionKind,
    issue_mission_state_transition,
    revise_strategy,
    session_plan_digest,
    validate_atomic_session_creation,
    validate_mission_bundle,
)
from research_core.research_semantics import SessionFunction, SessionTopology  # noqa: E402
from research_core_test_support import (  # noqa: E402
    mission_bundle_document,
    mission_support_bundle_document,
)


class PreCard11MissionModelTests(unittest.TestCase):
    def test_only_the_current_autonomous_contract_is_accepted(self) -> None:
        current = validate_mission_bundle(mission_bundle_document())
        self.assertTrue(current.ok, current.failure)
        self.assertEqual(MISSION_MODEL_SCHEMA_VERSION, 4)
        self.assertEqual(current.value.document["schema_version"], 4)

        retired = mission_bundle_document()
        retired["schema_version"] = 3
        rejected = validate_mission_bundle(retired)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_contract_invalid")

    def test_branch_work_binds_the_exact_progressive_capsule(self) -> None:
        document = mission_bundle_document()
        result = validate_mission_bundle(document)
        self.assertTrue(result.ok, result.failure)
        session = result.value.document["sessions"][0]
        strategy = result.value.document["strategies"][0]
        self.assertEqual(session["topology"], SessionTopology.BRANCH_WORK.value)
        self.assertEqual(session["session_function"], SessionFunction.CONSTRUCTION.value)
        self.assertEqual(session["ready_unit_digest"], strategy["decision_capsule_sha256"])

        tampered = copy.deepcopy(document)
        tampered["sessions"][0]["question"] = "silently retargeted question"
        tampered["sessions"][0]["planned_session_digest"] = session_plan_digest(
            tampered["sessions"][0]
        )
        tampered["contexts"][0]["planned_session_digest"] = tampered["sessions"][0][
            "planned_session_digest"
        ]
        rejected = validate_mission_bundle(tampered)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_topology_invalid")

    def test_capsule_digest_and_bounded_frontier_are_enforced(self) -> None:
        bad_digest = mission_bundle_document()
        bad_digest["strategies"][0]["decision_capsule"]["concise_rationale"] = "changed"
        rejected = validate_mission_bundle(bad_digest)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.location, "mission_bundle.strategies[0].decision_capsule_sha256")

        ceremonial_frontier = mission_bundle_document()
        ceremonial_frontier["strategies"][0]["decision_capsule"]["eligibility_frontier"] = [
            {
                "unit_kind": "review",
                "exact_reference": "review.unneeded",
                "status": "eligible",
                "basis": "ordinary continuation must not author alternatives",
            }
        ]
        import hashlib
        from research_core.json_support import canonical_json_bytes

        ceremonial_frontier["strategies"][0]["decision_capsule_sha256"] = hashlib.sha256(
            canonical_json_bytes(ceremonial_frontier["strategies"][0]["decision_capsule"])
        ).hexdigest()
        rejected = validate_mission_bundle(ceremonial_frontier)
        self.assertFalse(rejected.ok)
        self.assertIn("bounded-frontier", rejected.failure.message)

    def test_mission_support_has_no_owning_branch_strategy_or_ready_unit(self) -> None:
        document = mission_support_bundle_document()
        result = validate_mission_bundle(document)
        self.assertTrue(result.ok, result.failure)
        session = result.value.document["sessions"][0]
        self.assertEqual(session["topology"], SessionTopology.MISSION_SUPPORT.value)
        self.assertIsNone(session["branch_id"])
        self.assertIsNone(session["strategy_id"])
        self.assertIsNone(session["ready_unit_digest"])
        self.assertEqual(session["input_references"][0]["kind"], "branch")

        false_owner = copy.deepcopy(document)
        for record in (false_owner["sessions"][0], false_owner["contexts"][0]):
            record["branch_id"] = "branch.theta"
            record["branch_revision"] = 1
        false_owner["sessions"][0]["planned_session_digest"] = session_plan_digest(
            false_owner["sessions"][0]
        )
        false_owner["contexts"][0]["planned_session_digest"] = false_owner["sessions"][0][
            "planned_session_digest"
        ]
        rejected = validate_mission_bundle(false_owner)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_topology_invalid")

    def test_mission_support_accepts_every_frozen_support_function(self) -> None:
        for function in (
            "normalization",
            "collision",
            "source_work",
            "review",
            "recombination",
            "synthesis",
            "strategy_work",
            "admission_preparation",
            "validation",
            "calibration",
        ):
            with self.subTest(function=function):
                document = mission_support_bundle_document()
                for record in (document["sessions"][0], document["contexts"][0]):
                    record["session_function"] = function
                    record["support_function"] = function
                document["sessions"][0]["planned_session_digest"] = session_plan_digest(
                    document["sessions"][0]
                )
                document["contexts"][0]["planned_session_digest"] = document[
                    "sessions"
                ][0]["planned_session_digest"]
                result = validate_mission_bundle(document)
                self.assertTrue(result.ok, result.failure)

        rejected_document = mission_support_bundle_document()
        for record in (
            rejected_document["sessions"][0],
            rejected_document["contexts"][0],
        ):
            record["session_function"] = "construction"
            record["support_function"] = "construction"
        rejected_document["sessions"][0]["planned_session_digest"] = (
            session_plan_digest(rejected_document["sessions"][0])
        )
        rejected_document["contexts"][0]["planned_session_digest"] = (
            rejected_document["sessions"][0]["planned_session_digest"]
        )
        rejected = validate_mission_bundle(rejected_document)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_topology_invalid")

        mismatched_debt = mission_support_bundle_document()
        requirement = {
            "relation_id": "relation.requirement.normalization",
            "requirement_evidence_id": "evidence.requirement.normalization",
            "requirement_revision": 1,
            "requirement_kind": "normalization",
        }
        for record in (
            mismatched_debt["sessions"][0],
            mismatched_debt["contexts"][0],
        ):
            record["session_function"] = "review"
            record["support_function"] = "review"
            record["resolution_requirement_ref"] = copy.deepcopy(requirement)
        mismatched_debt["sessions"][0]["planned_session_digest"] = (
            session_plan_digest(mismatched_debt["sessions"][0])
        )
        mismatched_debt["contexts"][0]["planned_session_digest"] = (
            mismatched_debt["sessions"][0]["planned_session_digest"]
        )
        rejected = validate_mission_bundle(mismatched_debt)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_topology_invalid")

    def test_closed_session_function_is_not_role_alias(self) -> None:
        document = mission_bundle_document()
        for record in (document["sessions"][0], document["contexts"][0]):
            record["session_function"] = "independent_derivation"
        document["sessions"][0]["planned_session_digest"] = session_plan_digest(
            document["sessions"][0]
        )
        document["contexts"][0]["planned_session_digest"] = document["sessions"][0][
            "planned_session_digest"
        ]
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_contract_invalid")

    def test_atomic_v3_creation_rejects_schema_mix_and_accepts_exact_binding(self) -> None:
        document = mission_bundle_document()
        for authorization in document["authorizations"]:
            authorization["resource_ceilings"]["session_count"] = 2
        existing_result = validate_mission_bundle(document)
        self.assertTrue(existing_result.ok, existing_result.failure)

        session = copy.deepcopy(document["sessions"][0])
        context = copy.deepcopy(document["contexts"][0])
        session.update(
            {
                "session_id": "session.2",
                "context_id": "context.2",
                "lifecycle": "planned",
                "attempt_refs": [],
            }
        )
        context["context_id"] = "context.2"
        session["planned_session_digest"] = session_plan_digest(session)
        context["planned_session_digest"] = session["planned_session_digest"]
        reservation = {
            "reservation_id": "reservation.session.2.vcpu",
            "session_id": "session.2",
            "resource_kind": "vcpu",
            "amount": 1,
            "status": "reserved",
            "attempt_id": None,
        }
        creation = validate_atomic_session_creation(
            {"context": context, "session": session, "reservation": reservation},
            existing=existing_result.value,
        )
        self.assertTrue(creation.ok, creation.failure)

        incomplete_session = copy.deepcopy(mission_bundle_document()["sessions"][0])
        incomplete_context = copy.deepcopy(mission_bundle_document()["contexts"][0])
        incomplete_session["session_id"] = "session.incomplete"
        incomplete_session["context_id"] = "context.incomplete"
        incomplete_context["context_id"] = "context.incomplete"
        incomplete_session["lifecycle"] = "planned"
        for record in (incomplete_session, incomplete_context):
            for key in (
                "topology",
                "session_function",
                "ready_unit_digest",
                "support_function",
                "input_references",
                "resolution_requirement_ref",
            ):
                del record[key]
        incomplete_session["planned_session_digest"] = session_plan_digest(
            incomplete_session
        )
        incomplete_context["planned_session_digest"] = incomplete_session[
            "planned_session_digest"
        ]
        mixed = validate_atomic_session_creation(
            {
                "context": incomplete_context,
                "session": incomplete_session,
                "reservation": {
                    **reservation,
                    "reservation_id": "reservation.incomplete.vcpu",
                    "session_id": "session.incomplete",
                },
            },
            existing=existing_result.value,
        )
        self.assertFalse(mixed.ok)
        self.assertEqual(mixed.failure.code, "mission_contract_invalid")

    def test_debt_clearing_unit_requires_one_exact_requirement_binding(self) -> None:
        document = mission_bundle_document()
        requirement = {
            "relation_id": "relation.requirement.1",
            "requirement_evidence_id": "evidence.requirement.1",
            "requirement_revision": 1,
            "requirement_kind": "review",
        }
        selected = document["strategies"][0]["decision_capsule"][
            "selected_ready_unit"
        ]
        selected["unit_kind"] = "review"
        selected["resolution_requirement_ref"] = requirement
        for record in (document["sessions"][0], document["contexts"][0]):
            record["session_function"] = "review"
            record["resolution_requirement_ref"] = copy.deepcopy(requirement)

        import hashlib
        from research_core.json_support import canonical_json_bytes

        strategy = document["strategies"][0]
        strategy["decision_capsule_sha256"] = hashlib.sha256(
            canonical_json_bytes(strategy["decision_capsule"])
        ).hexdigest()
        for record in (document["sessions"][0], document["contexts"][0]):
            record["ready_unit_digest"] = strategy["decision_capsule_sha256"]
        document["sessions"][0]["planned_session_digest"] = session_plan_digest(
            document["sessions"][0]
        )
        document["contexts"][0]["planned_session_digest"] = document["sessions"][0][
            "planned_session_digest"
        ]
        accepted = validate_mission_bundle(document)
        self.assertTrue(accepted.ok, accepted.failure)

        mismatch = copy.deepcopy(document)
        mismatch["sessions"][0]["resolution_requirement_ref"][
            "relation_id"
        ] = "relation.requirement.other"
        mismatch["contexts"][0]["resolution_requirement_ref"][
            "relation_id"
        ] = "relation.requirement.other"
        mismatch["sessions"][0]["planned_session_digest"] = session_plan_digest(
            mismatch["sessions"][0]
        )
        mismatch["contexts"][0]["planned_session_digest"] = mismatch["sessions"][0][
            "planned_session_digest"
        ]
        rejected = validate_mission_bundle(mismatch)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_topology_invalid")

        wrong_function = copy.deepcopy(document)
        wrong_function["strategies"][0]["decision_capsule"]["selected_ready_unit"][
            "unit_kind"
        ] = "construction"
        wrong_function["strategies"][0]["decision_capsule_sha256"] = hashlib.sha256(
            canonical_json_bytes(wrong_function["strategies"][0]["decision_capsule"])
        ).hexdigest()
        rejected = validate_mission_bundle(wrong_function)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_topology_invalid")

    def test_strategy_pause_is_one_issued_atomic_strategy_branch_transition(self) -> None:
        document = mission_bundle_document()
        document["sessions"][0]["lifecycle"] = "closed"
        for reservation in document["reservations"]:
            reservation["status"] = "released"
        before_result = validate_mission_bundle(document)
        self.assertTrue(before_result.ok, before_result.failure)
        before = before_result.value
        capsule = copy.deepcopy(document["strategies"][0]["decision_capsule"])
        capsule.update(
            {
                "decision_class": "no_unit",
                "attention_transition": "pause",
                "selected_action": "pause this Branch with an exact revival condition",
                "selected_ready_unit": None,
                "exact_no_unit_reason": "no nonredundant in-envelope unit is currently eligible",
                "eligibility_frontier": [
                    {
                        "unit_kind": "source_work",
                        "exact_reference": "source.revival",
                        "status": "blocked",
                        "basis": "revive when a source-specific interface theorem is found",
                    }
                ],
            }
        )
        revised = revise_strategy(
            before,
            "strategy.theta.1",
            expected_strategy_revision=1,
            expected_branch_revision=1,
            attention_state="dormant",
            decision_capsule=capsule,
        )
        self.assertTrue(revised.ok, revised.failure)
        self.assertEqual(revised.value.document["strategies"][0]["revision"], 2)
        self.assertEqual(revised.value.document["branches"][0]["revision"], 2)
        self.assertEqual(revised.value.document["branches"][0]["current_disposition"], "pause")
        issued = issue_mission_state_transition(
            before,
            revised.value,
            transition_kind=MissionTransitionKind.REVISE_STRATEGY,
            parameters={
                "strategy_id": "strategy.theta.1",
                "expected_strategy_revision": 1,
                "expected_branch_revision": 1,
                "attention_state": "dormant",
                "decision_capsule": capsule,
            },
        )
        self.assertTrue(issued.ok, issued.failure)
        issued.value.verify_issued()
        self.assertEqual(issued.value.mathematical_effect, "none")

    def test_strategy_attention_and_transition_cannot_disagree(self) -> None:
        document = mission_bundle_document()
        capsule = document["strategies"][0]["decision_capsule"]
        capsule["attention_transition"] = "pause"

        import hashlib
        from research_core.json_support import canonical_json_bytes

        document["strategies"][0]["decision_capsule_sha256"] = hashlib.sha256(
            canonical_json_bytes(capsule)
        ).hexdigest()
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_topology_invalid")

        before = validate_mission_bundle(mission_bundle_document()).value
        revised = revise_strategy(
            before,
            "strategy.theta.1",
            expected_strategy_revision=1,
            expected_branch_revision=1,
            attention_state="active",
            decision_capsule=capsule,
        )
        self.assertFalse(revised.ok)
        self.assertEqual(revised.failure.code, "mission_topology_invalid")

    def test_strategy_attention_must_match_the_current_branch_disposition(self) -> None:
        document = mission_bundle_document()
        document["branches"][0]["current_disposition"] = "pause"
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_topology_invalid")

    def test_unresolved_bundle_ceiling_is_a_strictly_positive_integer(self) -> None:
        for invalid in (0, -1, True, 1.5):
            with self.subTest(invalid=invalid):
                document = mission_bundle_document()
                document["missions"][0][
                    "unresolved_decision_bundle_ceiling"
                ] = invalid
                result = validate_mission_bundle(document)
                self.assertFalse(result.ok)
                self.assertEqual(result.failure.code, "mission_contract_invalid")


if __name__ == "__main__":
    unittest.main()
