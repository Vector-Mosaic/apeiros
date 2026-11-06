"""Actual current participant formal chain; selected RH staging only."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest

for path in (Path(__file__).resolve().parents[1], Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from current_participant_admission_fixture import current_participant_admission_fixture
from research_core.mission_interface import MissionInterface, MissionInterfaceError
from research_core.research_model import deep_thaw
from research_core.workspace_store import WorkspaceStore


@unittest.skipUnless(os.name == "posix" and os.environ.get("RH_NATIVE_INDEX_LIBRARY")
                     and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the Linux staging-admitted native library")
class CurrentParticipantAdmissionTests(unittest.TestCase):
    def test_real_formal_chain_retains_original_actors_and_exact_evidence_after_reopen(self):
        fixture = current_participant_admission_fixture(self)
        store, interface = fixture.store, fixture.interface
        self.assertEqual(store.project_id, fixture.harness.fixture.canonical_snapshot.state["project"]["id"])
        case = store.read_complete_claim_admission_case(fixture.case_ref)
        review = store.read_complete_claim_admission_review(fixture.review_ref)
        decision = store.read_complete_claim_admission_decision(fixture.decision_ref)
        self.assertEqual(case.candidate_ref, fixture.candidate_ref)
        self.assertEqual(case.triage_ref, fixture.triage_ref)
        self.assertEqual(review.case_ref, fixture.case_ref)
        self.assertEqual(decision.case_ref, fixture.case_ref)
        self.assertEqual(decision.review_ref, fixture.review_ref)
        self.assertEqual(decision.disposition, "authorize_exact_delta")
        self.assertEqual(review.reviewer.participant_binding["participant_id"],
                         fixture.actors["admission_reviewer"]["participant_id"])
        self.assertEqual(decision.admitter.participant_binding["participant_id"],
                         fixture.actors["admitter"]["participant_id"])
        self.assertIsNone(review.reviewer.root_thread_id)
        self.assertIsNone(decision.admitter.parent_thread_id)
        for name, role in (("triage", "candidate_a1_reviewer"),
                           ("review", "admission_reviewer"), ("decision", "admitter")):
            original = interface.original_participant_operation(
                fixture.operation_ids[name], binding=fixture.actors[role])
            self.assertEqual(original["state"], "effects_recorded")
            self.assertEqual(deep_thaw(original["original_binding"]), fixture.actors[role])
            self.assertFalse(original["may_reexecute_original_request"])
            self.assertGreaterEqual(len(original["effects"]), 2)
            for effect in original["effects"]:
                self.assertEqual(effect["participant_operation"]["operation_id"], fixture.operation_ids[name])

        before = dict(store.read_metadata())
        with self.assertRaises(MissionInterfaceError):
            interface.execute_participant_formal(fixture.submissions["decision"],
                grant=fixture.grants["admitter"], binding=fixture.actors["author"],
                operation_id="participant-admission-fixture.wrong-actor")
        self.assertEqual(dict(store.read_metadata()), before)
        with self.assertRaises(MissionInterfaceError):
            interface.execute_participant_formal(fixture.submissions["decision"],
                grant=fixture.grants["admitter"], binding=fixture.actors["admitter"],
                operation_id=fixture.operation_ids["decision"])
        self.assertEqual(dict(store.read_metadata()), before)

        reopened = WorkspaceStore.open(store.paths)
        self.assertEqual(reopened.read_complete_claim_admission_case(fixture.case_ref), case)
        self.assertEqual(reopened.read_complete_claim_admission_review(fixture.review_ref), review)
        self.assertEqual(reopened.read_complete_claim_admission_decision(fixture.decision_ref), decision)
        self.assertEqual(reopened.read_metadata()["canonical_authority_digest"], fixture.canonical_authority_digest)
        fresh = MissionInterface.open(store.paths.root, store.project_id, fixture.harness.mission_id,
                                      canonical_snapshot=fixture.harness.fixture.canonical_snapshot)
        self.assertEqual(fresh.original_participant_operation(fixture.operation_ids["decision"],
            binding=fixture.actors["admitter"])["state"], "effects_recorded")


if __name__ == "__main__":
    unittest.main()
