"""Actual current participant formal chain; selected RH staging only."""
from __future__ import annotations

import os
from contextvars import copy_context
from dataclasses import replace
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

for path in (Path(__file__).resolve().parents[1], Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from current_participant_admission_fixture import (
    _evidence_ref, current_participant_admission_case_fixture, current_participant_admission_fixture,
)
from test_complete_claim_admission import BSD_DISPROOF_RECONSTRUCTION, FINITE_SUM_RECONSTRUCTION
from research_core.mission_interface import MissionInterface, MissionInterfaceError
from research_core.complete_claim_admission import admission_review_from_evidence, admission_decision_from_evidence
from research_core.research_model import deep_thaw
from research_core.workspace_paths import attest_current_principal
from research_core.workspace_store import WorkspaceStore, WorkspaceStoreError


@unittest.skipUnless(os.name == "posix" and os.environ.get("RH_NATIVE_INDEX_LIBRARY")
                     and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the Linux staging-admitted native library")
class CurrentParticipantAdmissionTests(unittest.TestCase):
    def test_bsd_proof_binds_project_at_every_review_and_admission_stage(self):
        from research_core.candidate_revision import candidate_a1_requirement, validate_candidate_revision_v5
        from research_core.scientific_target import BSD, RH

        fixture = current_participant_admission_fixture(self, commissioning_project_id=BSD.project_id)
        reopened = WorkspaceStore.open(fixture.store.paths)
        candidate = reopened.read_candidate_revision(mission_id=fixture.candidate_ref.mission_id,
            candidate_id=fixture.candidate_ref.candidate_id)
        document = deep_thaw(candidate["payload"])
        self.assertEqual(candidate_a1_requirement(document)["classification"], BSD.a1_classification)
        case = reopened.read_complete_claim_admission_case(fixture.case_ref)
        review = reopened.read_complete_claim_admission_review(fixture.review_ref)
        decision = reopened.read_complete_claim_admission_decision(fixture.decision_ref)
        self.assertEqual(case.project_id, BSD.project_id)
        self.assertEqual(review.evidence.subject["reconstruction"], FINITE_SUM_RECONSTRUCTION)
        self.assertEqual(decision.evidence.subject["verified_reconstruction"], fixture.review_ref.payload_sha256)
        self.assertEqual(decision.canonical_result_binding["target"], BSD.selector)
        self.assertEqual(decision.canonical_result_binding["result"], "proved")
        stage = fixture.interface.read_organization({"mode": "mission_execution"})["open_a1"][0]["stage"]
        self.assertEqual(stage, "awaiting_external_canonical_rebind")
        with self.assertRaises(MissionInterfaceError) as error:
            fixture.assign("admitter", name="after-final-decision")
        self.assertEqual(error.exception.code, "participant_formal_case_decided")
        original = fixture.interface.original_participant_operation(fixture.operation_ids["decision"],
            binding=fixture.actors["admitter"])
        self.assertEqual(original["state"], "effects_recorded")

        for record in (case, review, decision):
            self.assertIn(BSD.truth_non_inference, record.non_inferences)
            self.assertNotIn(RH.truth_non_inference, record.non_inferences)

        # Source-pinned participant payloads from before the BSD change retain their own schema.
        document["contract_schema_sha256"] = "908388a36f818c458fc1a7d6f74629da8e5abf21ec16e2edf7c50eed9bdb22df"
        self.assertFalse(validate_candidate_revision_v5(document).ok)
        document["complete_target_claim"]["target"] = RH.selector
        self.assertTrue(validate_candidate_revision_v5(document).ok)

    def test_bsd_terminal_reconstruction_is_required_and_bound_to_the_returned_review(self):
        from research_core.scientific_target import BSD

        case = current_participant_admission_case_fixture(self, commissioning_project_id=BSD.project_id,
                                                         disposition="disproof")
        interface = case.interface
        reviewer, grant = case.assign("admission_reviewer")
        review = {"mode": "submit", "disposition": "no_material_objection", "review_finding": "Reviewed the totals in the synthetic two-curve example."}
        bad_requests = {
            "missing": review,
            "blank": {**review, "reconstruction": {**BSD_DISPROOF_RECONSTRUCTION, "derivation": " "}},
            "incomplete": {**review, "reconstruction": {"derivation": "9=3·3."}},
            "wrong-disposition": {**review, "disposition": "material_objection",
                "objections": [{"exact_objection": "An order of vanishing is missing.", "affected_scope": "The two-curve calculation.",
                                "materiality_basis": "An unknown total would leave both equalities possible."}],
                "reconstruction": BSD_DISPROOF_RECONSTRUCTION},
        }
        for label, request in bad_requests.items():
            with self.subTest(label=label), self.assertRaises((MissionInterfaceError, ValueError)):
                interface.execute_participant_formal(request, grant=grant, binding=reviewer,
                    operation_id="terminal-reconstruction.review-" + label)
        def reject_unsubmitted_records(commit, read, field, replacement):
            # Bypass the request validator with internally consistent Evidence. The
            # actual Store must still require the exact authenticated captured work.
            def check(**kwargs):
                record = kwargs["record"]
                missing = record.subject_payload()
                del missing[field]
                changed = {**record.subject_payload(), **replacement}
                before = case.store.read_metadata()["current_project_commit"]
                for subject in (missing, changed):
                    forged = read(replace(record.evidence, subject=subject))
                    with self.assertRaises((ValueError, WorkspaceStoreError)):
                        copy_context().run(commit, **{**kwargs, "record": forged})
                    self.assertEqual(case.store.read_metadata()["current_project_commit"], before)
                return commit(**kwargs)
            return check

        submit_review = reject_unsubmitted_records(interface._store.commit_complete_claim_admission_review,
            admission_review_from_evidence, "reconstruction", {"reconstruction": FINITE_SUM_RECONSTRUCTION})
        with patch.object(interface._store, "commit_complete_claim_admission_review", side_effect=submit_review):
            result = interface.execute_participant_formal({**review, "reconstruction": BSD_DISPROOF_RECONSTRUCTION},
                grant=grant, binding=reviewer, operation_id="terminal-reconstruction.review")
        expected = _evidence_ref(result["record_ref"])

        admitter, decision_grant = case.assign("admitter")
        packet = interface.execute_participant_formal({"mode": "retrieve"}, grant=decision_grant, binding=admitter)
        [item] = [row for row in packet["items"] if row["role"] == "independent_admission_review"]
        self.assertEqual(item["document"]["subject"]["reconstruction"], BSD_DISPROOF_RECONSTRUCTION)
        digest = item["reference"]["payload_sha256"]
        self.assertEqual(digest, expected.payload_sha256)
        decision = {"mode": "submit", "disposition": "authorize_exact_delta",
                    "decision_basis": "The specimen supplies unequal totals on two curves over Q. "
                                      "Agreement on every such curve would make those totals equal."}
        wrong_review = {**decision, "verified_reconstruction": case.case_ref.payload_sha256}
        for label, request in (("missing", decision), ("wrong-review", wrong_review)):
            with self.subTest(label=label), self.assertRaises((MissionInterfaceError, ValueError)):
                interface.execute_participant_formal(request, grant=decision_grant, binding=admitter,
                    operation_id="terminal-reconstruction.decision-" + label)
        submit_decision = reject_unsubmitted_records(interface._store.commit_complete_claim_admission_decision,
            admission_decision_from_evidence, "verified_reconstruction", {"decision_basis": "Substituted explanation."})
        with patch.object(interface._store, "commit_complete_claim_admission_decision", side_effect=submit_decision):
            accepted = interface.execute_participant_formal({**decision, "verified_reconstruction": digest},
                grant=decision_grant, binding=admitter, operation_id="terminal-reconstruction.decision")
        cold = WorkspaceStore.open(case.store.paths)
        stored = cold.read_complete_claim_admission_decision(_evidence_ref(accepted["record_ref"]))
        self.assertEqual(stored.evidence.subject["verified_reconstruction"], digest)
        self.assertEqual(stored.canonical_result_binding["result"], "disproved")
        self.assertEqual(stored.canonical_result_binding["exact_claim"], BSD_DISPROOF_RECONSTRUCTION["conclusion"])
        self.assertIsNone(cold.read_admitted_result(case.harness.mission_id))

    def test_explicit_correction_assignment_for_the_original_reviewer_is_visible(self):
        from research_core.scientific_target import BSD

        case = current_participant_admission_case_fixture(self, commissioning_project_id=BSD.project_id)
        reviewer, grant = case.assign("admission_reviewer")
        objection = {"exact_objection": "The claim omits the base field.", "affected_scope": "Which elliptic curves qualify.",
                     "materiality_basis": "Rank depends on the base field."}
        case.interface.execute_participant_formal({"mode": "submit", "disposition": "material_objection",
            "review_finding": "Test objection about the base field.", "objections": [objection]},
            grant=grant, binding=reviewer, operation_id="first.review")
        def current_assignments():
            progress = case.interface.read_organization({"mode": "mission_execution"})
            return progress["open_a1"][0]["assignments"]
        self.assertEqual(current_assignments(), [])
        h = case.harness
        assignment_id = grant["participant_binding"]["assignment_id"]
        scope = {"role": "admission_reviewer", "target": {"kind": "evidence", "identity": case.case_ref.evidence_id,
                 "revision": 1, "payload_sha256": case.case_ref.payload_sha256}, "context": case.context_ref}
        h.apply("revise_assignment", {"assignment_id": assignment_id, **h.expected("assignment", assignment_id),
            "instructions": "Check the stated base field against the recorded objection.",
            "reason": "The original wording explicitly mentions rational curves.", "formal_scope": scope}, h.role1)
        [active] = current_assignments()
        self.assertEqual((active["assignment_id"], active["participant_id"]), (assignment_id, reviewer["participant_id"]))
        fresh = case.interface.issue_participant_formal_grant({"participant_id": reviewer["participant_id"],
            "assignment_revision": active["assignment_revision"]}, binding=h.role1)
        self.assertIsNotNone(fresh["review_ref"])
        self.assertNotEqual(fresh["grant_id"], grant["grant_id"])

    def test_corrected_review_retains_frozen_case_objections_and_requires_separate_admitter(self):
        case = current_participant_admission_case_fixture(self)
        interface, store = case.interface, case.store
        def progress(key=None):
            return interface.read_organization({"mode": "mission_execution", **(
                {"known_proof_progress": key} if key else {})})
        unassigned = progress()
        opening = unassigned["open_a1"][0]
        self.assertEqual(opening["candidate_ref"], case.candidate_ref.to_payload())
        self.assertEqual((opening["stage"], opening["stage_ref"]["payload_sha256"], opening["assignments"]),
                         ("awaiting_admission_review", case.case_ref.payload_sha256, []))
        self.assertEqual(opening["claim_disposition"], "proof")
        first_actor, first_grant = case.assign("admission_reviewer")
        assigned = progress(unassigned["proof_progress_key"])
        self.assertEqual(assigned["open_a1"][0]["assignments"][0]["participant_id"], first_actor["participant_id"])
        self.assertEqual(assigned["open_a1"][0]["assignments"][0]["work_disposition"], "continue")
        for execution_state in ("running", "suspended", "stopped"):
            case.harness.apply("report_execution", {**first_actor, "execution_state": execution_state}, host=True)
            changed = progress(assigned["proof_progress_key"])
            self.assertEqual(changed["open_a1"][0]["assignments"][0]["execution_state"], execution_state)
            self.assertEqual(changed["open_a1"][0]["stage"], "awaiting_admission_review")
            assigned = changed
        case.harness.apply("report_execution", {**first_actor, "execution_state": "running"}, host=True)
        # Ordinary science does not force the Host to reload the complete proof or its CAS sources.
        from unittest.mock import patch
        key = progress()["proof_progress_key"]
        from research_core.mission_operation_contract import MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION
        ordinary = interface.execute_participant_semantic_operation({
            "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION, "operation": "record_candidate",
            "input": {"candidate_id": "candidate:other-ordinary-mathematics", "proposal_kind": "mathematical_statement",
                      "exact_statement": "A bounded engineering fixture.",
                      "standing": {"status": "open", "basis": "Pending a separate check."}}},
            binding=case.harness.role1, operation_id="proof-watch.unrelated")
        self.assertEqual(ordinary["status"], "completed", ordinary)
        with patch.object(interface._store, "_list_open_mission_candidate_a1_bindings",
                          side_effect=AssertionError("unchanged stage reloaded proof content")):
            self.assertIsNone(progress(key)["open_a1"])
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
        objection = progress(key)["open_a1"][0]
        self.assertEqual((objection["stage"], objection["review_disposition"], objection["review_objection_count"],
                          objection["review_corrected"], objection["assignments"]),
                         ("awaiting_admission_decision", "material_objection", 2, False, []))
        self.assertEqual(objection["review_ref"]["payload_sha256"], first_ref.payload_sha256)
        first_review = store.read_complete_claim_admission_review(first_ref)
        self.assertEqual(first_review.case_ref, case.case_ref)
        self.assertEqual(len(first_review.objections), 2)
        decision_input = {"mode": "submit", "disposition": "authorize_exact_delta",
            "verified_reconstruction": first_ref.payload_sha256,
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
            "reconstruction": FINITE_SUM_RECONSTRUCTION,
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
        corrected_stage = progress()["open_a1"][0]
        self.assertTrue(corrected_stage["review_corrected"])
        self.assertEqual(corrected_stage["review_disposition"], "no_material_objection")
        self.assertEqual([item["role"] for item in corrected_stage["assignments"]], ["admitter"])
        self.assertEqual(corrected_stage["stage_ref"]["payload_sha256"], corrected_ref.payload_sha256)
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
        decision_input["verified_reconstruction"] = corrected_ref.payload_sha256
        for actor in (case.actors["author"], first_actor, reviewer):
            with self.subTest(actor=actor["participant_id"]), self.assertRaises(MissionInterfaceError):
                interface.execute_participant_formal(decision_input, grant=decision_grant, binding=actor,
                    operation_id="objection-fixture.wrong-actor." + actor["participant_id"])
        admitted = interface.execute_participant_formal(decision_input, grant=decision_grant, binding=admitter,
            operation_id="objection-fixture.decision")
        decision_ref = _evidence_ref(admitted["record_ref"])
        self.assertEqual(admitted["canonical_effect"], "none")
        self.assertEqual(admitted["public_effect"], "none")
        final_stage = progress()["open_a1"][0]
        self.assertEqual((final_stage["stage"], final_stage["stage_ref"]["payload_sha256"], final_stage["assignments"]),
                         ("awaiting_external_canonical_rebind", decision_ref.payload_sha256, []))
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
        params = {"project_id": case.store.project_id, "mission_id": case.harness.mission_id, "decision_ref": decision_ref}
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
