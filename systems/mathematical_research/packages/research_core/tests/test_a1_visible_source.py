"""Durable scientific links for private A1 participant accounts."""

import os
import unittest

from current_participant_admission_fixture import current_participant_admission_fixture


@unittest.skipUnless(os.name == "posix" and os.environ.get("RH_NATIVE_INDEX_LIBRARY")
                     and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the Linux staging-admitted native library")
class A1VisibleSourceTests(unittest.TestCase):
    def test_private_read_binds_exact_candidate_and_each_distinct_review_operation(self):
        case = current_participant_admission_fixture(self)
        def source(op):
            return case.interface.read_organization({"mode": "a1_visible_source", "id": op})["sources"]
        original = case.harness.role1
        last_commit = 0
        for stage, role, expected in (
                ("candidate", None, case.candidate_ref.digest_sha256),
                ("triage", "candidate_a1_reviewer", case.triage_ref.payload_sha256),
                ("review", "admission_reviewer", case.review_ref.payload_sha256),
                ("decision", "admitter", case.decision_ref.payload_sha256)):
            with self.subTest(stage=stage):
                found, = source(case.operation_ids[stage])
                self.assertEqual(found["stage"], stage)
                self.assertGreater(found["project_commit"], last_commit)
                last_commit = found["project_commit"]
                self.assertRegex(found["recorded_at"], r"^\d{4}-\d{2}-\d{2}T")
                self.assertEqual(found["scientific_ref"]["payload_sha256"], expected)
                self.assertEqual(found["candidate_ref"], {"candidate_id": case.candidate_ref.candidate_id,
                    "revision": case.candidate_ref.revision, "payload_sha256": case.candidate_ref.digest_sha256})
                self.assertEqual(found["submitter"], case.actors[role] if role else original)
                self.assertEqual(found["author"], original)
                self.assertEqual(found["publisher"], original)
                self.assertEqual(found["author_operation_id"], case.operation_ids["candidate"])
        self.assertEqual(source(case.operation_ids["case"]), [])
        self.assertEqual(source("never-filed"), [])
        with self.assertRaisesRegex(ValueError, "exact Host operation"):
            case.interface.read_organization({"mode": "a1_visible_source", "id": case.operation_ids["review"]},
                                             binding=original)

        origin = case.harness.assignment(original, responsibility_id="investigation.admission-fixture",
                                         identity="assignment.synthetic-candidate-author")
        def write(operation, args, actor, op_id):
            return case.interface.execute_participant_semantic_operation(
                {"schema_version": "mathematical_research.mission_semantic_request.v1", "operation": operation,
                 "input": args}, binding=actor, operation_id=op_id)
        proposal = {"candidate_id": "candidate:pre-a1-fixture", "proposal_kind": "proof_architecture",
                    "exact_statement": "Synthetic partial result, engineering test only.",
                    "mechanism": "Staging fixture for frozen-source attribution.",
                    "scope_and_reach": "Synthetic mathematical proposal.",
                    "standing": {"status": "open", "basis": "Synthetic test only."}}
        prerequisite = write("record_candidate", proposal, origin, "record-original.partial")
        self.assertEqual(prerequisite["status"], "completed", prerequisite)
        self.assertEqual(source("record-original.partial"), [])
        auxiliary = dict(proposal, candidate_id="candidate:fixture-input")
        self.assertEqual(write("record_candidate", auxiliary, origin, "auxiliary.partial")["status"], "completed")
        case.harness.apply("grant_maintenance", {"grant_id": "grant.fixture-revision", "grantee_kind": "participant",
            "grantee_id": original["participant_id"], "scope": {"owner_kind": "candidate", "owner_id": "pre-a1-fixture",
            "treatment_ids": None}, "reason": "Permit the fixture publisher to revise this exact Candidate."}, original)
        first = dict(proposal, complete_target_claim={"target": "riemann_hypothesis", "disposition": "proof"})
        second = dict(first, candidate_id="candidate:second-a1-fixture")
        synthesis = {"relation_question": "Test a pair of synthetic consequences.",
            "inputs": [{"id": "candidate:" + case.candidate_ref.candidate_id, "role": "fixture claim"},
                       {"id": auxiliary["candidate_id"], "role": "fixture input"}],
            "compatibility_analysis": "Two authenticated fixture records.",
            "derivation_or_incompatibility": "Engineering input only.", "strength": "heuristic",
            "scope": "Synthetic.", "edge_survival": "No mathematical conclusion.",
            "consequences": [{"kind": "candidate", "candidate": first}, {"kind": "candidate", "candidate": second},
                             {"kind": "candidate", "candidate": dict(second, candidate_id="not-an-owner-handle")}]}
        written = write("synthesize", synthesis, original, "synth.pair")
        self.assertEqual(written["status"], "completed", written)
        self.assertEqual(len(written["result"]["rejections"]), 1, written)
        pair = source("synth.pair")
        self.assertEqual([item["candidate_ref"]["candidate_id"] for item in pair],
                         ["pre-a1-fixture", "second-a1-fixture"], written)
        self.assertLess(pair[0]["project_commit"], pair[1]["project_commit"])
        self.assertEqual(pair[0]["author"], origin)
        self.assertEqual(pair[0]["publisher"], original)
        self.assertEqual(pair[0]["author_operation_id"], "record-original.partial")
        self.assertEqual(pair[1]["author_operation_id"], "synth.pair")
