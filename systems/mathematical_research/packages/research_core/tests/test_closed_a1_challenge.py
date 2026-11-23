"""Exercise re-filing against real, closed A1 decisions in a disposable Store."""
import unittest

from current_participant_admission_fixture import _assign_formal, _evidence_ref, current_participant_admission_case_fixture
from test_complete_claim_admission import FINITE_SUM_RECONSTRUCTION
from research_core.candidate_a1_triage import CandidateA1Ref
from research_core.complete_claim_admission import AdmissionEvidenceRef
from research_core.mission_interface import MissionInterfaceError
from research_core.mission_operation_contract import MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION
from research_core.research_model import deep_thaw


class ClosedA1ChallengeTests(unittest.TestCase):
    def setUp(self):
        self.case = current_participant_admission_case_fixture(self)
        self.h = self.case.harness
        self.service = self.case.interface
        self.store = self.case.store
        self.defect = "The universal quantifier is missing."
        self.answer = "The statement begins ‘Every nontrivial zero’, supplying the disputed universal quantifier."
        self.original = self.store.read_candidate_revision(mission_id=self.h.mission_id,
            candidate_id=self.case.candidate_ref.candidate_id)
        fields = ("proposal_kind", "exact_statement", "mechanism", "scope_and_reach",
                  "complete_target_claim", "standing", "non_inferences")
        self.proof = {key: deep_thaw(self.original["payload"][key]) for key in fields}

    def write(self, operation, data, actor, label):
        return self.service.execute_participant_semantic_operation({
            "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION, "operation": operation,
            "input": data}, binding=actor, operation_id=label)

    def submit(self, actor, grant, label, **data):
        return self.service.execute_participant_formal({"mode": "submit", **data},
            binding=actor, grant=grant, operation_id=label)

    def candidate(self, identity, actor, **overrides):
        result = self.write("record_candidate", {**self.proof, "candidate_id": "candidate:" + identity, **overrides},
                            actor, identity + ".record")
        self.assertEqual(result["status"], "completed", result)
        return self.store.read_candidate_revision(mission_id=self.h.mission_id, candidate_id=identity)

    def target(self, row):
        return {"kind": "candidate", "identity": row["candidate_id"], "revision": row["revision"],
                "payload_sha256": row["payload_digest"]}

    def read(self, handle, actor):
        page = self.service.execute_participant_research_read({"mode": "retrieve", "selection": {
            "mode": "read", "purpose": "Read closed proof and its later challengers.", "ids": [handle]}},
            binding=actor, participant_query_context={"cursor_mac_key": "a" * 64})
        return page["result"]["items"][0]

    def adjudicate_successor(self, old, verdict, challenged, *, legacy=False):
        name = old["candidate_id"]
        prior = {"id": "candidate:" + name, "revision": old["revision"]}
        finding = {"id": "evidence:" + verdict.evidence_id, "revision": 1}
        parent = self.h.assignment(self.h.role1, "investigation.admission-fixture", "assignment.answer." + name)
        interpreter = self.h.assignment(self.h.role1, "investigation.admission-fixture", "assignment.interpret." + name)
        unrelated = self.h.assignment(self.h.role1, "investigation.admission-fixture", "assignment.context." + name)
        helper = "native.answer." + name
        capture = self.service.capture_participant_material_observation({
            "observation_id": "answer." + name, "material_kind": "output", "content": self.answer,
            "native_lineage": {"root_thread_id": parent["native_thread_id"], "parent_thread_id": parent["native_thread_id"],
                               "child_thread_id": helper}}, binding=parent)
        cited = self.service.capture_participant_material_observation({
            "observation_id": "context." + name, "material_kind": "output",
            "content": "Previously cited notation; supplies no part of the rebuttal."}, binding=unrelated)
        def scope(receipt):
            return {"captured_material_id": receipt["material_id"], "artifact_ordinal": 0,
                    "exact_scope": "Captured text at the identified revision.", "coverage": "complete_artifact"}
        evidence_id = "evidence:answer." + name
        data = {"evidence_id": evidence_id, "capture_scopes": [scope(capture)], "interpretation": self.answer,
                "scope": "Finding " + verdict.evidence_id + " " + verdict.payload_sha256,
                "strength": "objection", "limitations": ["Answers the disputed quantifier only."],
                "significance": "Reconsider the complete frozen argument on independent review."}
        if not legacy:
            data["capture_scopes"].append(scope(cited))
            marker = {"candidate": prior, "finding": finding, "answer_source_ordinals": [0]}
            data["answers_closed_finding"] = {**marker, "finding": {"id": "evidence:unrelated", "revision": 1}}
            cut = self.store.read_metadata()["current_project_commit"]
            self.assertNotEqual(self.write("interpret_material", data, interpreter, name + ".wrong")["status"], "completed")
            self.assertEqual(self.store.read_metadata()["current_project_commit"], cut)
            data["answers_closed_finding"] = marker
        saved = self.write("interpret_material", data, interpreter, name + ".answer")
        self.assertEqual(saved["status"], "completed", saved)
        evidence = self.store.read_evidence_meaning_revision(evidence_id.removeprefix("evidence:"), 1)
        if not legacy:
            self.assertEqual(evidence["record"]["subject"]["answers_closed_finding"]["finding_ref"]["payload_sha256"],
                             verdict.payload_sha256)
        before = self.read(prior["id"] + "@1", interpreter)
        self.assertNotIn("linked_complete_target_successors", before)
        new = self.candidate(name + ".rebuttal", self.h.role1, predecessor=prior,
            genealogy=[{"relation": "successor_of", "candidate": prior}], supporting_refs=[{"id": evidence_id, "revision": 1}])
        ref = CandidateA1Ref(self.h.mission_id, new["candidate_id"], new["revision"], new["payload_digest"])
        conflicts = self.store.read_closed_challenge_conflicts(ref, new["payload"])
        self.assertEqual({x["participant_id"] for x in conflicts},
                         {None, challenged["participant_id"], interpreter["participant_id"], parent["participant_id"],
                          self.h.role1["participant_id"]})
        self.assertIn(helper, {x["native_thread_id"] for x in conflicts})
        after = self.read(prior["id"] + "@1", interpreter)
        self.assertEqual(after["linked_complete_target_successors"]["handles"], ["candidate:" + new["candidate_id"] + "@1"])
        self.assertEqual(before["readable_content"], after["readable_content"])
        target = self.target(new)
        if not legacy:
            assignment_id = "assignment.admission-fixture.challenged"
            self.h.apply("revise_assignment", {"assignment_id": assignment_id, **self.h.expected("assignment", assignment_id),
                "instructions": "Assess the frozen successor and rebuttal.", "reason": "Exercise the actual prior judge conflict.",
                "formal_scope": {"role": "candidate_a1_reviewer", "target": target, "context": self.case.context_ref}}, self.h.role1)
            revised = self.store.read_mission_organization_record(self.h.mission_id, "assignment", assignment_id)
            with self.assertRaises(MissionInterfaceError) as error:
                self.service.issue_participant_formal_grant({"participant_id": challenged["participant_id"],
                    "assignment_revision": revised["revision"]}, binding=self.h.role1)
            self.assertEqual(error.exception.code, "participant_formal_role_conflict")
        fresh, grant = _assign_formal(self.h, self.service, self.case.context_ref, "candidate_a1_reviewer", target, name="fresh")
        reviewed = self.submit(fresh, grant, "fresh.triage", disposition="admission_ready", review_finding=self.answer,
                              no_remaining_material_objection=True)
        self.assertEqual(reviewed["disposition"], "admission_ready")
        result = self.service.open_participant_admission_case({"candidate_ref": {"id": "candidate:" + new["candidate_id"],
            "revision": 1, "payload_sha256": new["payload_digest"]}}, binding=self.h.role1, operation_id="fresh.case")
        self.assertEqual(result["public_effect"], "none")
        original_ref = CandidateA1Ref(self.h.mission_id, name, old["revision"], old["payload_digest"])
        closure = self.store.read_candidate_a1_closed_finding(original_ref)
        self.assertEqual(closure["record_ref"]["payload_sha256"], verdict.payload_sha256)
        self.assertIsNone(self.store.read_candidate_a1_closed_finding(original_ref,
            as_of_project_commit=closure["project_commit"] - 1))
        self.assertEqual(self.store.read_metadata()["canonical_authority_digest"], self.case.canonical_authority_digest)

    def test_invalidating_reviewer_and_delegated_rebuttal_authors_cannot_adjudicate_successor(self):
        old = self.candidate("closed-triage", self.h.role1)
        actor, grant = _assign_formal(self.h, self.service, self.case.context_ref, "candidate_a1_reviewer",
                                      self.target(old), name="challenged")
        invalidated = self.submit(actor, grant, "initial.invalidated", disposition="invalidated", review_finding=self.defect,
            concrete_defects=[{"exact_defect": self.defect, "affected_scope": "All nontrivial zeros.",
                               "sufficiency_basis": "Unquantified range would leave the conclusion open."}],
            no_remaining_material_objection=False)
        self.adjudicate_successor(old, AdmissionEvidenceRef.from_payload(invalidated["triage_evidence_ref"]), actor)

    def test_final_reject_and_existing_unmarked_rebuttal_receive_independent_reconsideration(self):
        reviewer, grant = self.case.assign("admission_reviewer")
        self.submit(reviewer, grant, "closed.review", disposition="no_material_objection",
                    reconstruction=FINITE_SUM_RECONSTRUCTION,
                    review_finding="The fixed synthetic proof has the declared scope.")
        challenged, grant = self.case.assign("admitter")
        rejected = self.submit(challenged, grant, "closed.reject", disposition="reject", decision_basis=self.defect,
                    objections=[{"exact_objection": self.defect, "affected_scope": "All nontrivial zeros.",
                                 "materiality_basis": "An unquantified conclusion would not reach the target."}],
                    cited_basis=[self.target(self.original)])
        self.adjudicate_successor(self.original, _evidence_ref(rejected["record_ref"]), challenged, legacy=True)
