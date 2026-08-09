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
    MissionFenceReason,
    MissionStateTransitionCertificate,
    MissionTransitionKind,
    activate_planned_session,
    apply_atomic_session_creation,
    close_mission,
    fence_mission,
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
    multi_scope_mission_bundle_document,
    planned_session_creation_payload,
    refresh_pair,
    root_authorization,
    session_and_context,
    settled_mission_bundle_document,
    successor_mission_control_document,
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

    def test_root_and_restrictive_descendant_do_not_reset_ceiling(self) -> None:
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

    def test_owner_expansion_requires_exact_matching_authority_source(self) -> None:
        document = mission_bundle_document()
        expansion = root_authorization()
        expansion.update(
            {
                "authorization_id": "auth.expansion.2",
                "authorization_revision": 2,
                "control_revision": 2,
                "mode": "owner_expansion",
                "parent_authorization_id": "auth.root.1",
                "authority_source_ref": "owner.authorization.expansion.2",
            }
        )
        child = copy.deepcopy(document["authorizations"][1])
        child.update(
            {
                "authorization_id": "auth.child.3",
                "authorization_revision": 3,
                "control_revision": 3,
                "parent_authorization_id": "auth.expansion.2",
            }
        )
        document["authorizations"] = [document["authorizations"][0], expansion, child]
        document["effective_authorization_id"] = "auth.child.3"
        document["missions"][0].update(
            {"authorization_id": "auth.child.3", "control_revision": 3}
        )
        document["sessions"][0].update(
            {
                "authorization_id": "auth.child.3",
                "authorization_revision": 3,
                "control_revision": 3,
            }
        )
        refresh_pair(document["sessions"][0], document["contexts"][0])
        accepted = validate_mission_bundle(document)
        self.assertTrue(accepted.ok, accepted.failure)

        mismatched_source = copy.deepcopy(document)
        mismatched_source["authorizations"][1]["authority_source_ref"] = (
            "system.policy.expansion.2"
        )
        rejected = validate_mission_bundle(mismatched_source)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_authorization_invalid")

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

    def test_one_mission_spans_multiple_authorized_programs_branches_and_sessions(self) -> None:
        result = validate_mission_bundle(multi_scope_mission_bundle_document())
        self.assertTrue(result.ok, result.failure)
        self.assertEqual(result.metrics["mission_count"], 1)
        self.assertEqual(result.metrics["session_count"], 2)
        bundle = result.value.document
        self.assertEqual(
            set(bundle["missions"][0]["strategy_ids"]),
            {"strategy.theta.1", "strategy.spectral.1"},
        )
        self.assertEqual(
            {item["program_revision"] for item in bundle["sessions"]},
            {"program.theta@1", "program.spectral@1"},
        )
        self.assertEqual(
            {item["branch_id"] for item in bundle["sessions"]},
            {"branch.theta", "branch.spectral"},
        )
        self.assertTrue(all(item["mission_id"] == "mission.1" for item in bundle["sessions"]))

    def test_strategy_currentness_and_cross_branch_adversaries_fail(self) -> None:
        duplicate_current = multi_scope_mission_bundle_document()
        duplicate = copy.deepcopy(duplicate_current["strategies"][0])
        duplicate["strategy_id"] = "strategy.theta.duplicate"
        duplicate_current["strategies"].append(duplicate)
        duplicate_current["missions"][0]["strategy_ids"].append(
            "strategy.theta.duplicate"
        )
        result = validate_mission_bundle(duplicate_current)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_topology_invalid")
        self.assertEqual(
            result.failure.location,
            "mission_bundle.branches[0].current_strategy_id",
        )

        cross_branch = multi_scope_mission_bundle_document()
        cross_branch["branches"][1]["current_strategy_id"] = "strategy.theta.1"
        result = validate_mission_bundle(cross_branch)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_topology_invalid")
        self.assertEqual(
            result.failure.location,
            "mission_bundle.branches[1].current_strategy_id",
        )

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
        self.assertEqual(result.failure.code, "mission_topology_invalid")

        document = mission_bundle_document()
        document["strategies"][0]["lifecycle"] = "dormant"
        result = validate_mission_bundle(document)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_topology_invalid")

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

    def test_authorization_control_revision_is_an_issuance_floor(self) -> None:
        below_floor = mission_bundle_document()
        below_floor["missions"][0]["control_revision"] = 1
        rejected = validate_mission_bundle(below_floor)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_stale_control")
        self.assertEqual(
            rejected.failure.location,
            "mission_bundle.missions[0].control_revision",
        )

        above_floor = mission_bundle_document()
        above_floor["missions"][0]["control_revision"] = 3
        accepted = validate_mission_bundle(above_floor)
        self.assertTrue(accepted.ok, accepted.failure)
        self.assertEqual(
            accepted.value.document["authorizations"][1]["control_revision"], 2
        )
        self.assertEqual(
            accepted.value.document["missions"][0]["control_revision"], 3
        )
        self.assertEqual(
            accepted.value.document["sessions"][0]["control_revision"], 2
        )

    def test_atomic_reservations_compete_at_one_control_head_and_advance_once(self) -> None:
        document = mission_bundle_document()
        document["authorizations"][1]["resource_ceilings"]["session_count"] = 3
        base = validate_mission_bundle(document).value
        self.assertEqual(base.document["missions"][0]["control_revision"], 2)

        payload_a = planned_session_creation_payload(
            "control-a", control_revision=2
        )
        payload_b = planned_session_creation_payload(
            "control-b", control_revision=2
        )
        creation_a = validate_atomic_session_creation(payload_a, existing=base)
        creation_b = validate_atomic_session_creation(payload_b, existing=base)
        self.assertTrue(creation_a.ok, creation_a.failure)
        self.assertTrue(creation_b.ok, creation_b.failure)

        winner = apply_atomic_session_creation(base, creation_a.value)
        self.assertTrue(winner.ok, winner.failure)
        self.assertEqual(
            winner.value.document["missions"][0]["control_revision"], 3
        )
        winner_session = next(
            item
            for item in winner.value.document["sessions"]
            if item["session_id"] == "session.control-a"
        )
        self.assertEqual(winner_session["control_revision"], 2)
        self.assertEqual(
            winner.metrics["mission_control_revision_before"], 2
        )
        self.assertEqual(
            winner.metrics["mission_control_revision_after"], 3
        )

        replay = apply_atomic_session_creation(winner.value, creation_a.value)
        self.assertFalse(replay.ok)
        self.assertEqual(replay.failure.code, "mission_identity_collision")
        stale_competitor = validate_atomic_session_creation(
            payload_b, existing=winner.value
        )
        self.assertFalse(stale_competitor.ok)
        self.assertEqual(stale_competitor.failure.code, "mission_stale_control")

        payload_c = planned_session_creation_payload(
            "control-c", control_revision=3
        )
        creation_c = validate_atomic_session_creation(
            payload_c, existing=winner.value
        )
        self.assertTrue(creation_c.ok, creation_c.failure)
        advanced = apply_atomic_session_creation(winner.value, creation_c.value)
        self.assertTrue(advanced.ok, advanced.failure)
        self.assertEqual(
            advanced.value.document["missions"][0]["control_revision"], 4
        )
        session_controls = {
            item["session_id"]: item["control_revision"]
            for item in advanced.value.document["sessions"]
        }
        self.assertEqual(session_controls["session.1"], 2)
        self.assertEqual(session_controls["session.control-a"], 2)
        self.assertEqual(session_controls["session.control-c"], 3)
        self.assertNotIn("control_revision", payload_c["context"])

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
            closed.value.document["branches"][0]["branch_id"],
            released.document["branches"][0]["branch_id"],
        )
        self.assertEqual(closed.value.document["branches"][0]["lifecycle"], "dormant")
        self.assertEqual(
            closed.value.document["branches"][0]["current_disposition"], "pause"
        )
        self.assertEqual(
            deep_thaw(closed.value.document["candidates"]),
            deep_thaw(released.document["candidates"]),
        )

        historical = deep_thaw(closed.value.document)
        historical["missions"][0]["revision"] = 2
        historical["strategies"][0]["revision"] = 2
        historical["branches"][0]["revision"] = 2
        historical["strategies"][0]["branch_revision"] = 2
        historical["candidates"][0]["revision"] = 2
        historical["evaluated_at"] = "2026-12-15T00:00:00+00:00"
        revalidated = validate_mission_bundle(historical)
        self.assertTrue(revalidated.ok, revalidated.failure)
        self.assertEqual(
            revalidated.value.document["sessions"][0]["mission_revision"], 1
        )

    def test_reasoned_mission_fences_are_terminal_and_preserve_research(self) -> None:
        before = validate_mission_bundle(mission_bundle_document()).value
        before_branches = deep_thaw(before.document["branches"])
        before_candidates = deep_thaw(before.document["candidates"])
        cases = {
            MissionFenceReason.REVOKED: "2026-08-04T12:02:00+00:00",
            MissionFenceReason.SUPERSEDED: "2026-08-04T12:02:00+00:00",
            MissionFenceReason.EXPIRED: "2026-12-01T00:00:00+00:00",
        }
        for reason, effective_at in cases.items():
            with self.subTest(reason=reason.value):
                fenced = fence_mission(
                    before,
                    "mission.1",
                    expected_mission_revision=1,
                    reason=reason,
                    effective_at=effective_at,
                )
                self.assertTrue(fenced.ok, fenced.failure)
                after = fenced.value
                mission = after.document["missions"][0]
                self.assertEqual(mission["lifecycle"], "held")
                self.assertEqual(mission["fence_reason"], reason.value)
                self.assertEqual(mission["fenced_at"], effective_at)
                self.assertFalse(mission["effective"])
                self.assertEqual(mission["control_revision"], 3)
                self.assertEqual(
                    fenced.metrics["mission_control_revision_before"], 2
                )
                self.assertEqual(
                    fenced.metrics["mission_control_revision_after"], 3
                )
                self.assertTrue(
                    all(item["lifecycle"] == "held" for item in after.document["sessions"])
                )
                self.assertTrue(
                    all(
                        item["control_revision"] == 2
                        for item in after.document["sessions"]
                    )
                )
                self.assertTrue(
                    all(item["status"] == "held" for item in after.document["reservations"])
                )
                self.assertTrue(
                    all(item["status"] == "active" for item in after.document["holds"])
                )
                self.assertEqual(deep_thaw(after.document["branches"]), before_branches)
                self.assertEqual(deep_thaw(after.document["candidates"]), before_candidates)

                replay = fence_mission(
                    after,
                    "mission.1",
                    expected_mission_revision=1,
                    reason=reason,
                    effective_at=effective_at,
                )
                self.assertFalse(replay.ok)
                self.assertEqual(replay.failure.code, "mission_lifecycle_invalid")
                stale = fence_mission(
                    before,
                    "mission.1",
                    expected_mission_revision=2,
                    reason=reason,
                    effective_at=effective_at,
                )
                self.assertFalse(stale.ok)
                self.assertEqual(stale.failure.code, "mission_stale_control")

                issued = issue_mission_state_transition(
                    before,
                    after,
                    transition_kind=MissionTransitionKind.FENCE_MISSION,
                    parameters={
                        "mission_id": "mission.1",
                        "expected_mission_revision": 1,
                        "reason": reason.value,
                        "effective_at": effective_at,
                    },
                )
                self.assertTrue(issued.ok, issued.failure)
                issued.value.verify_issued()
                self.assertEqual(issued.value.mathematical_effect, "none")

    def test_expiry_fence_requires_the_actual_authorization_boundary(self) -> None:
        before = validate_mission_bundle(mission_bundle_document()).value
        early = fence_mission(
            before,
            "mission.1",
            expected_mission_revision=1,
            reason=MissionFenceReason.EXPIRED,
            effective_at="2026-11-30T23:59:59+00:00",
        )
        self.assertFalse(early.ok)
        self.assertEqual(early.failure.code, "mission_fence_invalid")

    def test_held_history_can_coexist_with_one_effective_successor_mission(self) -> None:
        active = validate_mission_bundle(mission_bundle_document()).value
        fenced = fence_mission(
            active,
            "mission.1",
            expected_mission_revision=1,
            reason=MissionFenceReason.REVOKED,
            effective_at="2026-08-04T12:03:00+00:00",
        )
        self.assertTrue(fenced.ok, fenced.failure)

        successor_document = successor_mission_control_document(
            deep_thaw(fenced.value.document)
        )
        accepted = validate_mission_bundle(successor_document)
        self.assertTrue(accepted.ok, accepted.failure)
        missions = {
            item["mission_id"]: item for item in accepted.value.document["missions"]
        }
        self.assertEqual(missions["mission.1"]["lifecycle"], "held")
        self.assertFalse(missions["mission.1"]["effective"])
        self.assertEqual(missions["mission.1"]["control_revision"], 3)
        self.assertEqual(missions["mission.2"]["lifecycle"], "active")
        self.assertTrue(missions["mission.2"]["effective"])
        self.assertEqual(missions["mission.2"]["control_revision"], 3)
        self.assertEqual(
            sum(
                item["autonomous"] and item["effective"]
                for item in accepted.value.document["missions"]
            ),
            1,
        )
        held_session = accepted.value.document["sessions"][0]
        self.assertEqual(held_session["authorization_id"], "auth.child.2")
        self.assertEqual(held_session["strategy_id"], "strategy.theta.1")
        self.assertEqual(held_session["branch_revision"], 1)
        self.assertEqual(held_session["control_revision"], 2)
        self.assertEqual(accepted.value.document["branches"][0]["revision"], 2)

    def test_fence_reason_and_timestamp_are_an_immutable_pair(self) -> None:
        missing_time = mission_bundle_document()
        missing_time["missions"][0]["lifecycle"] = "held"
        missing_time["missions"][0]["effective"] = False
        missing_time["missions"][0]["fence_reason"] = "revoked"
        result = validate_mission_bundle(missing_time)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_contract_invalid")

        stray_time = mission_bundle_document()
        stray_time["missions"][0]["fenced_at"] = "2026-08-04T12:00:30+00:00"
        result = validate_mission_bundle(stray_time)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "mission_contract_invalid")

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
