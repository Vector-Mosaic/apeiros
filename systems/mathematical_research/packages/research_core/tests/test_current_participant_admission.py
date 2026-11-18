"""Actual current participant formal chain; selected RH staging only."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest

for path in (Path(__file__).resolve().parents[1], Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from current_participant_admission_fixture import (
    _evidence_ref, current_participant_admission_case_fixture, current_participant_admission_fixture,
)
from research_core.mission_interface import MissionInterface, MissionInterfaceError
from research_core.research_model import deep_thaw
from research_core.workspace_paths import attest_current_principal
from research_core.workspace_store import WorkspaceStore


@unittest.skipUnless(os.name == "posix" and os.environ.get("RH_NATIVE_INDEX_LIBRARY")
                     and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the Linux staging-admitted native library")
class CurrentParticipantAdmissionTests(unittest.TestCase):
    def test_corrected_review_retains_frozen_case_objections_and_requires_separate_admitter(self):
        case = current_participant_admission_case_fixture(self)
        interface, store = case.interface, case.store
        first_actor, first_grant = case.assign("admission_reviewer")
        objections = [
            {"exact_objection": "The fixture statement omits the nontrivial-zero qualifier.",
             "affected_scope": "Which zeros occur in the target.",
             "materiality_basis": "Including trivial zeros would change the target."},
            {"exact_objection": "The fixture statement gives no zero-location conclusion.",
             "affected_scope": "The asserted predicate on the target zeros.",
             "materiality_basis": "An unspecified location would leave the target undefined."},
        ]
        first = interface.execute_participant_formal({
            "mode": "submit", "disposition": "material_objection",
            "review_finding": "Two synthetic objections to the wording of the frozen fixture target.",
            "objections": objections,
        }, grant=first_grant, binding=first_actor, operation_id="objection-fixture.original-review")
        first_ref = _evidence_ref(first["record_ref"])
        first_review = store.read_complete_claim_admission_review(first_ref)
        self.assertEqual(first_review.case_ref, case.case_ref)
        self.assertEqual(len(first_review.objections), 2)
        decision_input = {"mode": "submit", "disposition": "authorize_exact_delta",
            "decision_basis": "Synthetic acceptance of the fixture Case after an independent corrected review."}
        admitter, prior_decision_grant = case.assign("admitter")
        with self.assertRaisesRegex(MissionInterfaceError, "objection"):
            interface.execute_participant_formal(decision_input, grant=prior_decision_grant, binding=admitter,
                operation_id="objection-fixture.premature-authorization")

        reviewer, correction_grant = case.assign("admission_reviewer", name="correcting-reviewer")
        self.assertEqual(deep_thaw(correction_grant["review_ref"]), first_ref.to_payload())
        exact_candidate = {"kind": "candidate", "identity": case.candidate_ref.candidate_id,
            "revision": case.candidate_ref.revision, "payload_sha256": case.candidate_ref.digest_sha256}
        rebuttals = {
            objections[0]["exact_objection"]: "The exact statement quantifies over 'Every nontrivial zero'.",
            objections[1]["exact_objection"]: "The exact statement concludes 'lies on the critical line'.",
        }
        resolutions = [{"objection_index": index, "resolution": rebuttals[objection.exact_objection],
                        "cited_basis": [exact_candidate]} for index, objection in enumerate(first_review.objections)]
        correction = {"mode": "submit", "disposition": "no_material_objection",
            "review_finding": "Both textual objections fail against the original fixture statement.",
            "objection_resolutions": resolutions}
        invalid = {
            "missing": resolutions[:1],
            "duplicate": [resolutions[0], resolutions[0]],
            "wrong-source": [{**resolutions[0], "cited_basis": [{**exact_candidate, "payload_sha256": "0" * 64}]},
                             resolutions[1]],
        }
        for reason, rows in invalid.items():
            with self.subTest(reason=reason), self.assertRaises((ValueError, MissionInterfaceError)):
                interface.execute_participant_formal({**correction, "objection_resolutions": rows},
                    grant=correction_grant, binding=reviewer, operation_id=f"objection-fixture.{reason}")

        corrected = interface.execute_participant_formal(correction, grant=correction_grant, binding=reviewer,
            operation_id="objection-fixture.corrected-review")
        corrected_ref = _evidence_ref(corrected["record_ref"])
        self.assertNotEqual(first_ref, corrected_ref)
        self.assertEqual(corrected["canonical_effect"], "none")
        self.assertEqual(corrected["public_effect"], "none")
        corrected_review = store.read_complete_claim_admission_review(corrected_ref)
        self.assertEqual(corrected_review.prior_review_ref, first_ref)
        self.assertEqual(corrected_review.case_ref, case.case_ref)
        self.assertEqual(corrected_review.candidate_ref, first_review.candidate_ref)
        self.assertEqual(corrected_review.disposition, "no_material_objection")
        self.assertEqual([row.to_payload() for row in corrected_review.objection_resolutions], resolutions)
        self.assertEqual(store.read_complete_claim_admission_review(first_ref), first_review)

        with self.assertRaises(MissionInterfaceError):
            interface.execute_participant_formal(decision_input, grant=prior_decision_grant, binding=admitter,
                operation_id="objection-fixture.stale-authorization")
        decision_grant = interface.issue_participant_formal_grant({
            "participant_id": admitter["participant_id"],
            "assignment_revision": prior_decision_grant["participant_binding"]["assignment_revision"],
        }, binding=case.actors["author"])
        self.assertEqual(deep_thaw(decision_grant["review_ref"]), corrected_ref.to_payload())
        for actor in (case.actors["author"], first_actor, reviewer):
            with self.subTest(actor=actor["participant_id"]), self.assertRaises(MissionInterfaceError):
                interface.execute_participant_formal(decision_input, grant=decision_grant, binding=actor,
                    operation_id="objection-fixture.wrong-actor." + actor["participant_id"])
        admitted = interface.execute_participant_formal(decision_input, grant=decision_grant, binding=admitter,
            operation_id="objection-fixture.decision")
        decision_ref = _evidence_ref(admitted["record_ref"])
        self.assertEqual(admitted["canonical_effect"], "none")
        self.assertEqual(admitted["public_effect"], "none")
        saved = store.read_complete_claim_admission_decision(decision_ref)
        self.assertEqual(saved.review_ref, corrected_ref)
        self.assertEqual(saved.admitter.thread_id, admitter["native_thread_id"])
        metadata = store.read_metadata()
        store.prepare_inactive_participant(mission_id=case.harness.mission_id,
            principal_attestation=attest_current_principal(), expected_project_commit=metadata["current_project_commit"],
            expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=case.canonical_authority_digest)
        cold = WorkspaceStore.open(store.paths)
        cut = cold.read_participant_admission(mission_id=case.harness.mission_id, admission_decision_ref=decision_ref)
        selected = {item["current_reference"]["identity"]: item for item in cut["selected_readback"]}
        for ref in (case.case_ref, first_ref, corrected_ref, decision_ref):
            self.assertEqual(selected[ref.evidence_id]["current_reference"]["payload_sha256"], ref.payload_sha256)
        self.assertEqual(cold.read_complete_claim_admission_review(first_ref), first_review)
        self.assertEqual(cold.read_complete_claim_admission_review(corrected_ref), corrected_review)
        self.assertEqual(cold.read_metadata()["canonical_authority_digest"], case.canonical_authority_digest)
        from scripts.tools import rh_admission as operator
        packet = deep_thaw(cut["selected_readback"])
        params = {"mission_id": case.harness.mission_id, "decision_ref": decision_ref}
        self.assertEqual(operator._authorizing_chain_from_selected(packet, **params), saved)
        missing_original = [item for item in packet if item["current_reference"]["identity"] != first_ref.evidence_id]
        with self.assertRaises(operator.AdmissionToolError):
            operator._authorizing_chain_from_selected(missing_original, **params)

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
