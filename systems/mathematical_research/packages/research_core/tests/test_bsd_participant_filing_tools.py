"""Exercise BSD scientific filing and personal grants on an isolated staging Store."""

import os
import unittest

import test_current_intermediate_admission as admission
from research_core.mission_interface import MissionInterfaceError
from research_core.mission_operation_contract import MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION
from research_core.scientific_target import BSD


@unittest.skipUnless(os.environ.get("RH_NATIVE_INDEX_LIBRARY") and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the staging-admitted native Store")
class BSDParticipantFilingToolTests(unittest.TestCase):
    def setUp(self):
        self.fixture = admission.BSDIntermediateAdmissionTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.h = self.fixture.h
        self.api = self.fixture.interface

    def assign(self, role, name, target):
        assignment = "assignment.tool-surface." + name
        actor = self.h.assignment(self.h.role1, responsibility_id="investigation.admission-fixture",
            identity=assignment, role=role, formal_scope={"role": role, "target": target,
            "context": self.fixture.existing.context_ref})
        record = self.h.store.read_mission_organization_record(self.h.mission_id, "assignment", assignment)
        return actor, {"participant_id": actor["participant_id"], "assignment_revision": record["revision"]}

    def test_researcher_files_a1_and_independent_reviewer_uses_the_exact_frozen_claim(self):
        author = self.fixture.author
        candidate_id = "candidate:researcher-complete-target-staging"
        filed = self.api.execute_participant_semantic_operation({
            "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION, "operation": "record_candidate", "input": {
                "candidate_id": candidate_id, "proposal_kind": "proof_architecture", "exact_statement": BSD.statement,
                "mechanism": "Synthetic complete-target argument used only to exercise the isolated review boundary.",
                "scope_and_reach": "Engineering fixture for the rank form over the rationals.",
                "complete_target_claim": {"target": BSD.selector, "disposition": "proof"},
                "standing": {"status": "open", "basis": "Independent assessment pending."},
                "non_inferences": ["This fixture establishes no mathematics."],
            }}, binding=author, operation_id="tool-surface.researcher-file")
        self.assertEqual(filed["status"], "completed", filed)
        opened = filed["result"]["open_candidate_a1"]
        self.assertEqual((opened["hold_lifecycle"], opened["classification"], opened["disposition"]),
                         ("open", BSD.a1_classification, "proof"))
        reviewer, request = self.assign("candidate_a1_reviewer", "independent-triage", opened["candidate_ref"])
        with self.assertRaises(MissionInterfaceError) as unauthorized:
            self.api.issue_participant_formal_grant(request, binding=author)
        self.assertEqual(unauthorized.exception.code, "participant_formal_permission_denied")
        grant = self.api.issue_participant_formal_grant(request, binding=reviewer)
        self.assertNotEqual(author["participant_id"], grant["participant_binding"]["participant_id"])
        page = self.api.execute_participant_formal({"mode": "retrieve", "page_size": 1}, grant=grant, binding=reviewer)
        frozen, = page["items"]
        self.assertEqual(frozen["reference"], opened["candidate_ref"])
        self.assertEqual(frozen["document"]["provenance"]["participant_id"], author["participant_id"])
        self.assertEqual(frozen["document"]["complete_target_claim"]["target"], BSD.selector)
        self.assertEqual(page["formal_guidance"]["target_retrieval_handle"], opened["retrieval_handle"])
        triage = self.api.execute_participant_formal({"mode": "submit", "disposition": "admission_ready",
            "review_finding": "Role-separated engineering fixture; mathematical truth is outside this exercise.",
            "no_remaining_material_objection": True, "non_inferences": ["No theorem is established by this test."]},
            binding=reviewer, grant=grant, operation_id="tool-surface.reviewer-triage")
        self.assertEqual((triage["status"], triage["disposition"], triage["canonical_effect"], triage["public_effect"]),
                         ("completed", "admission_ready", "none", "none"))
        self.assertEqual(triage["candidate_ref"]["digest_sha256"], opened["candidate_ref"]["payload_sha256"])
        self.assertIsNone(self.h.store.read_admitted_result(self.h.mission_id))

    def test_intermediate_reviewer_discovers_submission_and_role1_can_resolve_its_personal_grant(self):
        candidate = self.fixture.candidate("tool-surface-square", "At x=1, x²=1.", "Multiply one by one.")
        case = self.fixture.open_lemma("tool-surface-square", candidate, claim_id="claim.BSD-TOOL-SURFACE-SQUARE",
                                     change_basis="Retain the equality at the stated input.")
        ref = admission._evidence_ref(case["case_ref"])
        reviewer, request = self.assign("admission_reviewer", "intermediate", {"kind": "evidence",
            "identity": ref.evidence_id, "revision": ref.revision, "payload_sha256": ref.payload_sha256})
        # The public grant tool can be called by Role1 for an assigned reviewer,
        # and by the reviewer for itself. Only the reviewer can use that grant.
        grant = self.api.issue_participant_formal_grant(request, binding=self.h.role1)
        self.assertEqual(self.api.issue_participant_formal_grant(request, binding=reviewer)["grant_id"], grant["grant_id"])
        first = {"mode": "retrieve", "page_size": 1}
        with self.assertRaises(MissionInterfaceError):
            self.api.execute_participant_formal(first, grant=grant, binding=self.h.role1)
        page = self.api.execute_participant_formal(first, grant=grant, binding=reviewer)
        self.assertEqual(page["formal_guidance"]["target_retrieval_handle"], case["retrieval_handle"])
        self.assertIn("review_finding", page["formal_guidance"]["submission_fields"])
        self.assertEqual(page["items"][0]["reference"]["payload_sha256"], candidate["payload_sha256"])
        tail = self.api.execute_participant_formal(page["continue_packet"], grant=grant, binding=reviewer)
        self.assertIn("admission_case", [row["role"] for row in tail["items"]])
        publication = self.api.execute_participant_formal({"mode": "submit", "disposition": "no_material_objection",
            "review_finding": "At x=1 the product equals one.", "limitations": ["Only x=1 was evaluated."]},
            grant=grant, binding=reviewer, operation_id="tool-surface.intermediate-review")
        self.assertEqual(publication["canonical_effect"], "published_intermediate_claim")
        exact = self.fixture.read_item("canonical:claims/claim.BSD-TOOL-SURFACE-SQUARE@1")
        self.assertEqual(exact["review_limitations"], ["Only x=1 was evaluated."])
        self.assertIsNone(exact["decision_ref"])
