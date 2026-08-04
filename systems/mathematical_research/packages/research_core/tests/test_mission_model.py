from __future__ import annotations

import copy
import sys
import unittest
from dataclasses import replace
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from research_core.mission_model import (  # noqa: E402
    MissionStateTransitionCertificate,
    MissionTransitionKind,
    activate_planned_session,
    close_mission,
    issue_mission_state_transition,
    restrictive_subset_failure,
    validate_atomic_session_creation,
    validate_mission_bundle,
    validate_successor_session,
)
from research_core.research_model import deep_thaw  # noqa: E402
from research_core_test_support import (  # noqa: E402
    child_authorization,
    mission_bundle_document,
    refresh_pair,
    root_authorization,
    session_and_context,
    settled_mission_bundle_document,
)


class MissionModelTests(unittest.TestCase):
    def test_complete_topology_is_immutable_and_repeat_deterministic(self) -> None:
        document = mission_bundle_document()
        original = copy.deepcopy(document)
        first = validate_mission_bundle(document)
        second = validate_mission_bundle(document)
        self.assertTrue(first.ok, first.failure)
        self.assertEqual(first.value.digest_sha256, second.value.digest_sha256)
        self.assertEqual(document, original)
        with self.assertRaises(TypeError):
            first.value.document["project_id"] = "changed"  # type: ignore[index]

    def test_human_root_and_restrictive_descendant_do_not_reset_ceiling(self) -> None:
        self.assertIsNone(restrictive_subset_failure(root_authorization(), child_authorization()))
        expanded = child_authorization()
        expanded["resource_ceilings"]["vcpu_hours"] = 21
        failure = restrictive_subset_failure(root_authorization(), expanded)
        self.assertIsNotNone(failure)
        self.assertEqual(failure.code, "mission_authorization_expansion")

        added_tool = child_authorization()
        added_tool["allowed_tools"].append("network")
        self.assertEqual(
            restrictive_subset_failure(root_authorization(), added_tool).code,
            "mission_authorization_expansion",
        )

    def test_effective_mission_strategy_and_disposition_invariants(self) -> None:
        document = mission_bundle_document()
        duplicate = copy.deepcopy(document["missions"][0])
        duplicate["mission_id"] = "mission.2"
        duplicate["strategy_ids"] = []
        document["missions"].append(duplicate)
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_effective_conflict")

        document = mission_bundle_document()
        document["branches"][0]["disposition_actor_kind"] = "mission"
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_authority_violation")

    def test_effective_authorization_expiry_scope_and_aggregate_ceilings(self) -> None:
        document = mission_bundle_document()
        document["effective_authorization_id"] = "auth.root.1"
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_authorization_invalid")

        document = mission_bundle_document()
        document["evaluated_at"] = "2026-12-01T00:00:00+00:00"
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_authorization_expired")

        document = mission_bundle_document()
        document["reservations"].append(
            {
                **copy.deepcopy(document["reservations"][0]),
                "reservation_id": "reservation.2",
                "amount": 9,
            }
        )
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_accounting_invalid")

        document = mission_bundle_document()
        document["sessions"][0]["requested_action"] = "forbidden_action"
        refresh_pair(document["sessions"][0], document["contexts"][0])
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_authority_violation")

        document = mission_bundle_document()
        document["sessions"][0]["program_revision"] = None
        document["sessions"][0]["explicit_no_program"] = True
        refresh_pair(document["sessions"][0], document["contexts"][0])
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_authority_violation")

        document = mission_bundle_document()
        document["strategies"][0]["lifecycle"] = "dormant"
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_stale_control")

    def test_context_session_creation_is_atomic_and_exact(self) -> None:
        session, context = session_and_context()
        session["lifecycle"] = "planned"
        session["attempt_refs"] = []
        refresh_pair(session, context)
        payload = {
            "context": context,
            "session": session,
            "reservation": mission_bundle_document()["reservations"][0],
        }
        result = validate_atomic_session_creation(payload)
        self.assertTrue(result.ok, result.failure)

        fabricated = copy.deepcopy(payload)
        fabricated["session"]["attempt_refs"] = ["attempt.fabricated"]
        result = validate_atomic_session_creation(fabricated)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_lifecycle_invalid")

        broken = copy.deepcopy(payload)
        broken["context"]["strategy_id"] = "strategy.other"
        result = validate_atomic_session_creation(broken)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_topology_invalid")

        broken = copy.deepcopy(payload)
        broken["session"]["candidate_revisions"] = []
        result = validate_atomic_session_creation(broken)
        self.assertFalse(result.ok)

    def test_planned_session_requires_explicit_activation_transition(self) -> None:
        document = mission_bundle_document()
        document["sessions"][0]["lifecycle"] = "planned"
        planned = validate_mission_bundle(document)
        self.assertTrue(planned.ok, planned.failure)
        activated = activate_planned_session(
            planned.value,
            "session.1",
            expected_session_revision=1,
        )
        self.assertTrue(activated.ok, activated.failure)
        self.assertEqual(
            activated.value.document["sessions"][0]["lifecycle"], "active"
        )
        replay = activate_planned_session(
            activated.value,
            "session.1",
            expected_session_revision=1,
        )
        self.assertFalse(replay.ok)
        self.assertEqual(replay.failure.code, "mission_lifecycle_invalid")

    def test_state_transition_certificate_is_exact_sealed_and_proof_neutral(self) -> None:
        document = mission_bundle_document()
        document["sessions"][0]["lifecycle"] = "planned"
        before = validate_mission_bundle(document).value
        after = activate_planned_session(
            before,
            "session.1",
            expected_session_revision=1,
        ).value
        issued = issue_mission_state_transition(
            before,
            after,
            transition_kind=MissionTransitionKind.ACTIVATE_PLANNED_SESSION,
            parameters={
                "session_id": "session.1",
                "expected_session_revision": 1,
            },
        )
        self.assertTrue(issued.ok, issued.failure)
        certificate = issued.value
        certificate.verify_issued()
        self.assertEqual(certificate.before_mission.digest_sha256, before.digest_sha256)
        self.assertEqual(certificate.after_mission.digest_sha256, after.digest_sha256)
        self.assertEqual(certificate.adapter_state, "inactive")
        self.assertEqual(certificate.mathematical_effect, "none")

        mismatched = issue_mission_state_transition(
            before,
            before,
            transition_kind=MissionTransitionKind.ACTIVATE_PLANNED_SESSION,
            parameters={
                "session_id": "session.1",
                "expected_session_revision": 1,
            },
        )
        self.assertFalse(mismatched.ok)
        self.assertEqual(mismatched.failure.code, "mission_transition_mismatch")

        with self.assertRaises(ValueError):
            MissionStateTransitionCertificate(
                before_mission=before,
                after_mission=after,
                transition_kind=MissionTransitionKind.ACTIVATE_PLANNED_SESSION,
                parameters=certificate.parameters,
                transition_sha256=certificate.transition_sha256,
            )
        with self.assertRaises(ValueError):
            replace(certificate, parameters={"session_id": "session.other"})
        with self.assertRaises(ValueError):
            replace(certificate, _issuer_seal="")

        object.__setattr__(certificate, "transition_sha256", "0" * 64)
        with self.assertRaises(ValueError):
            certificate.verify_issued()

    def test_closeout_requires_accounting_and_preserves_history(self) -> None:
        loaded = validate_mission_bundle(mission_bundle_document()).value
        blocked = close_mission(loaded, "mission.1")
        self.assertFalse(blocked.ok)
        self.assertEqual(blocked.failure.code, "mission_accounting_invalid")

        document = mission_bundle_document()
        for reservation in document["reservations"]:
            reservation["status"] = "released"
        released = validate_mission_bundle(document).value
        closed = close_mission(released, "mission.1")
        self.assertTrue(closed.ok, closed.failure)
        self.assertEqual(
            deep_thaw(closed.value.document["branches"]),
            deep_thaw(released.document["branches"]),
        )
        self.assertEqual(
            deep_thaw(closed.value.document["candidates"]),
            deep_thaw(released.document["candidates"]),
        )

        historical = deep_thaw(closed.value.document)
        historical["missions"][0]["revision"] = 2
        historical["strategies"][0]["revision"] = 2
        historical["branches"][0]["revision"] = 2
        historical["candidates"][0]["revision"] = 2
        historical["evaluated_at"] = "2026-12-15T00:00:00+00:00"
        revalidated = validate_mission_bundle(historical)
        self.assertTrue(revalidated.ok, revalidated.failure)
        self.assertEqual(
            revalidated.value.document["sessions"][0]["mission_revision"], 1
        )

    def test_settled_reservation_requires_a_bound_settlement_record(self) -> None:
        document = mission_bundle_document()
        for reservation in document["reservations"]:
            reservation["status"] = "settled"
            reservation["attempt_id"] = "attempt.1"
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_accounting_invalid")

    def test_settlement_digests_must_match_bound_attempt_reference(self) -> None:
        valid = validate_mission_bundle(settled_mission_bundle_document())
        self.assertTrue(valid.ok, valid.failure)

        forged_result = settled_mission_bundle_document()
        forged_result["settlements"][0]["result_envelope_sha256"] = "9" * 64
        result = validate_mission_bundle(forged_result)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_settlement_stale")
        self.assertEqual(
            result.failure.location,
            "mission_bundle.settlements[0].result_envelope_sha256",
        )

        forged_semantic_intent = settled_mission_bundle_document()
        forged_semantic_intent["settlements"][0]["semantic_intent_sha256"] = (
            "8" * 64
        )
        result = validate_mission_bundle(forged_semantic_intent)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_settlement_stale")
        self.assertEqual(
            result.failure.location,
            "mission_bundle.settlements[0].semantic_intent_sha256",
        )

    def test_new_session_must_change_a_discriminator(self) -> None:
        previous, _ = session_and_context()
        bundle = validate_mission_bundle(mission_bundle_document()).value
        clone = copy.deepcopy(previous)
        clone["session_id"] = "session.2"
        clone["context_id"] = "context.2"
        clone_context = copy.deepcopy(mission_bundle_document()["contexts"][0])
        clone_context["context_id"] = "context.2"
        refresh_pair(clone, clone_context)
        result = validate_successor_session(
            previous,
            clone,
            successor_context=clone_context,
            mission_bundle=bundle,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_anti_loop")

        changed = copy.deepcopy(clone)
        changed_context = copy.deepcopy(clone_context)
        changed["question"] = "derive the frozen identity by a distinct transform"
        refresh_pair(changed, changed_context)
        result = validate_successor_session(
            previous,
            changed,
            successor_context=changed_context,
            mission_bundle=bundle,
        )
        self.assertTrue(result.ok, result.failure)

        invalid = copy.deepcopy(changed)
        invalid_context = copy.deepcopy(changed_context)
        invalid["candidate_revisions"][0]["revision"] = 2
        refresh_pair(invalid, invalid_context)
        result = validate_successor_session(
            previous,
            invalid,
            successor_context=invalid_context,
            mission_bundle=bundle,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_topology_invalid")

        forged_previous = copy.deepcopy(previous)
        forged_previous["question"] = "a forged predecessor question"
        refresh_pair(forged_previous, mission_bundle_document()["contexts"][0])
        result = validate_successor_session(
            forged_previous,
            changed,
            successor_context=changed_context,
            mission_bundle=bundle,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_stale_control")


if __name__ == "__main__":
    unittest.main()
