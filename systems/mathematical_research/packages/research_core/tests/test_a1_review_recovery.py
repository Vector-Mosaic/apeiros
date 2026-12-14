"""Role1 commissioning, cold readback and independent A1 receipts on the native BSD Store."""

import os
import unittest
from unittest.mock import patch

import test_bsd_mission_genesis_cli as genesis
import test_bsd_opening_science as opening
from research_core.formal_assignment import FormalAssignmentError
from research_core.mission_interface import FormalGrantReferenceRejected, MissionInterfaceError
from research_core.mission_operation_contract import MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION
from research_core.mission_organization import OrganizationError
from research_core.scientific_target import BSD
from research_core.workspace_store import StaleCommandError


@unittest.skipUnless(os.environ.get("RH_NATIVE_INDEX_LIBRARY") and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the staging-admitted native Store")
class A1ReviewRecoveryTests(unittest.TestCase):
    run_genesis = genesis.BSDMissionGenesisCliTests.run_genesis
    identity = "synthetic-bounded-derivative"
    role = "candidate_a1_reviewer"

    def setUp(self):
        genesis.BSDMissionGenesisCliTests.setUp(self)
        self.interface, self.h = genesis.BSDMissionGenesisCliTests.open_organization(self)
        opening.BSDOpeningScienceTests.initialize(self)
        self.interface.admit_participant_runtime()
        self.h.lease = self.interface._writer_lease()
        self.h.role1 = self.h.bootstrap()
        self.lead = self.h.role1
        self.responsibility = self.h.mission_id + ".role1"
        self.author = self.h.assignment(self.lead, responsibility_id=self.responsibility, identity="author")
        saved = self.h.store.read_context_revision("context.bsd.scientific")
        self.context = {"id": "context:context.bsd.scientific", "revision": saved["revision"],
                        "payload_sha256": saved["payload_digest"]}
        self.first = self.file("first")["result"]["open_candidate_a1"]["candidate_ref"]
        self.h.apply("grant_maintenance", {
            "grant_id": "maintain-revisions", "grantee_kind": "participant", "grantee_id": self.author["participant_id"],
            "scope": {"owner_kind": "candidate", "owner_id": self.identity, "treatment_ids": None},
            "reason": "Compare exact revisions on an isolated synthetic claim."}, self.lead)

    def file(self, name, *, previous=None, status="open", assert_claim=True, reject=False, support=()):
        fields = {"candidate_id": "candidate:" + self.identity, "proposal_kind": "proof_architecture",
                  "exact_statement": "A synthetic counterexample to " + BSD.statement,
                  "mechanism": "The synthetic calculation uses finite-precision input.",
                  "scope_and_reach": "An invented example for isolated review qualification.",
                  "supporting_refs": [{"id": self.context["id"], "revision": self.context["revision"]}, *support], "non_inferences": ["No real theorem follows."],
                  "standing": {"status": status, "basis": "Independent replay " + name}}
        if previous is not None:
            fields["predecessor"] = {"id": fields["candidate_id"], "revision": previous}
        if assert_claim:
            fields["complete_target_claim"] = {"target": BSD.selector, "disposition": "disproof"}
        result = self.interface.execute_participant_semantic_operation({
            "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION, "operation": "record_candidate", "input": fields},
            binding=self.author, operation_id="fixture." + name)
        if not reject:
            self.assertEqual(result["status"], "completed", result)
        return result

    def commission(self, *revisions, key="group"):
        return {"operation": "commission_a1_review", "operation_id": key,
                "input": {"candidate_id": self.identity, "revisions": list(revisions)}}

    def preview(self, request):
        return self.interface.read_organization({"mode": "prepare_operation", "request": request}, binding=self.lead)

    def execute(self, request):
        return self.interface.execute_organization_operation(request, binding=self.lead)

    def page(self, **options):
        return self.interface.read_organization({"mode": "list", "kind": "a1_reviews", **options}, binding=self.lead)

    def assignment(self, **changes):
        fields = {"assignment_id": "triage", "role": self.role, "instructions": "Review candidate:" + self.identity + "@1",
                  "formal_scope": {"role": self.role, "target": self.first, "context": self.context},
                  "responsibility_id": self.responsibility, "parent_assignment_id": None, "routine_succession": False,
                  "participant_id": "reviewer", "launch_id": "launch-reviewer", **changes}
        return {"operation_id": "manual", "operation": "assign_work", "input": fields}

    def refused(self, request, code):
        cut = self.h.store.read_metadata()["current_project_commit"]
        failure = self.preview(request)
        self.assertEqual(failure["state"], "not_prepared")
        self.assertEqual(failure["error"]["code"], "participant_formal_" + code)
        self.assertEqual(failure["error"]["outcome"], "not_executed")
        with self.assertRaises(FormalAssignmentError) as error:
            self.execute(request)
        self.assertEqual(error.exception.code, failure["error"]["code"])
        self.assertEqual(self.h.store.read_metadata()["current_project_commit"], cut)

    def test_wrong_context_digest_case_or_instruction_rejected_by_preview_and_writer(self):
        for wrong, code in (({"id": "context:bsd.scientific"}, "context_absent"), ({"revision": 99}, "context_absent"),
                            ({"revision": 2**63}, "context_absent"),
                            ({"payload_sha256": "a" * 64}, "context_mismatch")):
            request = self.assignment()
            request["input"]["formal_scope"]["context"] = {**self.context, **wrong}
            self.refused(request, code)
        self.refused(self.assignment(formal_scope=None), "scope_required")
        self.refused(self.assignment(formal_scope={"role": self.role}), "scope_invalid")
        for wrong, code in (({"revision": 2}, "a1_not_open"), ({"identity": "wrong"}, "a1_not_open"),
                            ({"payload_sha256": "0" * 64}, "candidate_mismatch")):
            request = self.assignment(instructions="Review independently.")
            request["input"]["formal_scope"]["target"] = {**self.first, **wrong}
            self.refused(request, code)
        self.refused(self.assignment(role="admission_reviewer", instructions="Examine the Case.",
            formal_scope={"role": "admission_reviewer", "context": self.context, "target": {"kind": "evidence",
                "identity": "evidence:intermediate-admission-case:" + "0" * 64, "revision": 1,
                "payload_sha256": "1" * 64}}), "case_mismatch")
        self.refused(self.assignment(instructions="Review candidate:" + self.identity + "@2"), "direction_conflict")
        self.refused(self.assignment(instructions="Triage @6."), "direction_conflict")
        self.refused(self.assignment(instructions="Review Candidate revision 2."), "direction_conflict")
        self.execute(self.assignment())
        revise = {"operation_id": "revision", "operation": "revise_assignment", "input": {"assignment_id": "triage",
            **self.h.expected("assignment", "triage"), "instructions": "Triage candidate:" + self.identity + "@2",
            "reason": "Review a revision."}}
        self.refused(revise, "scope_required")
        revise["input"]["formal_scope"] = self.assignment()["input"]["formal_scope"]
        self.refused(revise, "direction_conflict")
        revise["input"]["instructions"] = "Review the exact frozen claim."
        self.assertEqual(self.execute(revise)["status"], "completed")

    def test_retraction_preserves_old_alert_and_renewed_claim_gets_new_alert(self):
        for status in ("refuted_at_scope", "withdrawn", "failed"):
            blocked = self.file("contradiction-" + status, previous=1, status=status, reject=True)
            self.assertNotEqual(blocked["status"], "completed")
            self.assertIn("omit complete_target_claim", str(blocked))
        corrected = self.file("gamma-replay", previous=1, status="refuted_at_scope", assert_claim=False)
        self.assertFalse(corrected["result"].get("open_candidate_a1"))
        self.assertEqual([r["revision"] for r in self.page()["candidates"][0]["revisions"]], [1])
        self.file("renewed", previous=2)
        self.assertEqual([r["revision"] for r in self.page()["candidates"][0]["revisions"]], [1, 3])

    def test_one_atomic_commission_shared_basis_and_two_distinct_independent_dispositions(self):
        self.file("second", previous=1)
        self.refused(self.commission(1, 3), "a1_not_open")
        self.refused(self.commission(1, 1), "selection_invalid")
        self.refused(self.commission(True), "selection_invalid")
        self.refused({**self.commission(1), "input": {"candidate_id": self.identity}}, "selection_invalid")
        with self.assertRaises(OrganizationError):
            self.interface.execute_organization_operation(self.commission(1), binding=self.author)
        with self.assertRaises(PermissionError):
            self.interface.read_organization({"mode": "list", "kind": "a1_reviews"}, binding=self.author)
        group = self.page()
        rows = group["candidates"][0]["revisions"]
        self.assertEqual([r["revision"] for r in rows], [1, 2])
        self.assertEqual(rows[1]["compared_with"], 1)
        self.assertIn("standing", rows[1]["changed_fields"])
        self.assertEqual(len(group["support"]), 1)
        self.assertEqual([r["support_indexes"] for r in rows], [[0], [0]])
        cursor = self.page(page_size=1)["next_after"]
        self.assertEqual(self.page(after=cursor)["candidates"][0]["revisions"][0]["revision"], 2)
        request = self.commission(1, 2)
        preview = self.preview(request)
        self.assertEqual(len(preview["proposed_changes"]), 6)
        self.assertEqual(self.page(), group)
        result = self.execute(request)
        self.assertEqual(result["result"], preview["proposed_result"])
        self.assertTrue(self.execute(request)["replayed"])
        self.refused(self.commission(1, 2, key="duplicate"), "review_assigned")
        assigned = result["result"]["assignments"]
        self.assertEqual(len(set(a["assignment_id"] for a in assigned)), 2)
        grants = []
        for revision, assignment in enumerate(assigned, 1):
            self.assertEqual(assignment["formal_scope"]["context"], self.context)
            reviewer = self.h.materialize(assignment["launch_id"])
            grant = self.interface.issue_participant_formal_grant({
                "participant_id": reviewer["participant_id"], "assignment_revision": 1}, binding=reviewer)
            comparison = self.interface.read_organization({"mode": "list", "kind": "a1_reviews"}, binding=reviewer)
            self.assertEqual(comparison["support"], group["support"])
            related, = comparison["candidates"]
            self.assertEqual([r["assigned_target"] for r in related["revisions"]], [revision == 1, revision == 2])
            self.assertTrue(all("assignments" not in r for r in related["revisions"]))
            self.assertEqual(grant["candidate_ref"]["revision"], revision)
            self.assertEqual(grant["candidate_ref"]["payload_sha256"], rows[revision - 1]["payload_sha256"])
            packet = self.interface.execute_participant_formal({"mode": "retrieve", "page_size": 1}, grant=grant, binding=reviewer)
            self.assertEqual(packet["items"][0]["reference"], assignment["formal_scope"]["target"])
            grants.append((reviewer, grant))
        with self.assertRaises(MissionInterfaceError):
            self.interface.execute_participant_formal({"mode": "retrieve"}, grant=grants[0][1], binding=grants[1][0])
        defect = "The synthetic interval contains zero."
        for revision, (reviewer, grant) in enumerate(grants, 1):
            receipt = self.interface.execute_participant_formal({"mode": "submit", "disposition": "invalidated",
                "review_finding": defect, "no_remaining_material_objection": False, "concrete_defects": [{
                    "exact_defect": defect, "affected_scope": "The sign assertion.",
                    "sufficiency_basis": "The interval permits either sign."}]},
                grant=grant, binding=reviewer, operation_id="triage-" + str(revision))
            self.assertEqual(receipt["candidate_ref"]["revision"], revision)
            self.assertEqual(receipt["disposition"], "invalidated")
            self.assertEqual(len(self.page()["candidates"]), 2 - revision)
        self.assertTrue(self.execute(request)["replayed"])
        self.refused(self.commission(1, key="after-resolution"), "a1_not_open")

    def test_rejected_citations_are_diagnosed_together_before_capture_and_can_be_corrected(self):
        support = []
        for identity in ("observed-bound", "corrected-bound"):
            capture = self.interface.capture_participant_material_observation({
                "observation_id": identity, "material_kind": "output", "content": "Staging interval [-1,1]."},
                binding=self.author)
            saved = self.interface.execute_participant_semantic_operation({
                "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION, "operation": "interpret_material", "input": {
                    "evidence_id": "evidence:" + identity,
                    "capture_scopes": [{"captured_material_id": capture["material_id"], "artifact_ordinal": 0,
                                        "exact_scope": "Entire fixture.", "coverage": "complete_artifact"}],
                    "interpretation": "The interval contains zero.", "scope": "Staging only.",
                    "strength": "heuristic", "limitations": ["No general conclusion."],
                    "significance": "Provide independently readable interval metadata."}},
                binding=self.author, operation_id="save-" + identity)
            self.assertEqual(saved["status"], "completed", saved)
            support.append({"id": "evidence:" + identity, "revision": 1})
        self.file("corrected", previous=1, support=support)
        assigned, = self.execute(self.commission(2))["result"]["assignments"]
        reviewer = self.h.materialize(assigned["launch_id"])
        grant = self.interface.issue_participant_formal_grant({
            "participant_id": reviewer["participant_id"], "assignment_revision": 1}, binding=reviewer)
        packet = self.interface.execute_participant_formal({"mode": "retrieve"}, grant=grant, binding=reviewer)
        citations = [item["citation"] for item in packet["items"] if "citation" in item]
        self.assertEqual({c["id"] for c in citations}, {s["id"] for s in support})
        a, b = citations
        request = {"mode": "submit", "disposition": "invalidated", "review_finding": "The interval contains zero.",
                   "no_remaining_material_objection": False, "concrete_defects": [{
                       "exact_defect": "The calculation fails to exclude zero.", "affected_scope": "Strict sign.",
                       "sufficiency_basis": "Both signs remain possible."}]}

        def submit(refs, op):
            return self.interface.execute_participant_formal({**request, "cited_basis": [dict(c) for c in refs]},
                grant=grant, binding=reviewer, operation_id=op)

        cut = self.h.store.read_metadata()["current_project_commit"]
        with patch("research_core.participant_formal._capture", side_effect=AssertionError("unexpected capture")):
            for digest in ("a" * 66, "b" * 64):
                refused = submit([{**a, "payload_sha256": digest}, {**b, "id": "evidence:absent"}], "bad-" + str(len(digest)))
                self.assertEqual(refused["status"], "rejected")
                self.assertEqual(refused["error"]["outcome"], "not_executed")
                self.assertEqual(refused["error"]["location"], "$.cited_basis[0].payload_sha256")
                wrong, absent = refused["correction"]["citation_issues"]
                self.assertEqual(wrong["stored_reference"], a)
                self.assertEqual(absent["same_digest_in_packet"], b)
            duplicate = submit([a, a], "duplicate-citation")
            self.assertEqual(duplicate["correction"]["citation_issues"][0]["reason"], "duplicate_citation")
            with patch.object(self.interface, "_candidate_a1_review_evidence_ref", side_effect=RuntimeError("unknown")):
                with self.assertRaisesRegex(RuntimeError, "unknown"):
                    submit(citations, "unexpected-failure")
        self.assertEqual(self.h.store.read_metadata()["current_project_commit"], cut)
        self.assertEqual(submit(citations, "fresh-corrected")["disposition"], "invalidated")
        self.assertEqual([r["revision"] for r in self.page()["candidates"][0]["revisions"]], [1])

    def test_concurrent_commission_revalidates_the_entire_batch(self):
        self.file("second", previous=1)
        stale = self.commission(1, 2)
        self.assertEqual(len(self.preview(stale)["proposed_changes"]), 6)
        self.execute(self.commission(2, key="other"))
        with self.assertRaises(FormalAssignmentError) as blocked:
            self.execute(stale)
        self.assertEqual(blocked.exception.code, "participant_formal_review_assigned")
        first, second = self.page()["candidates"][0]["revisions"]
        self.assertEqual(first["assignments"], [])
        self.assertEqual(len(second["assignments"]), 1)

    def test_inactive_assignment_remains_visible_and_allows_independent_replacement(self):
        assignment, = self.execute(self.commission(1))["result"]["assignments"]
        reviewer = self.h.materialize(assignment["launch_id"])
        with patch("research_core.participant_formal.read_context_revision", side_effect=StaleCommandError("private path")):
            with self.assertRaises(FormalGrantReferenceRejected) as refused:
                self.interface.issue_participant_formal_grant({"participant_id": reviewer["participant_id"],
                    "assignment_revision": 1}, binding=reviewer)
            self.assertEqual(refused.exception.code, "participant_formal_context_absent")
            self.assertNotIn("private path", str(refused.exception))
        self.h.apply("report_execution", {**reviewer, "execution_state": "stopped"}, host=True)
        self.assertEqual(self.page()["candidates"][0]["revisions"][0]["assignments"][0]["blockers"], ["execution_stopped"])
        poll = self.interface.read_organization({"mode": "mission_execution"})
        self.assertEqual(poll["open_a1"][0]["assignments"][0]["blockers"], ["execution_stopped"])
        with self.assertRaises(FormalGrantReferenceRejected) as ended:
            self.interface.issue_participant_formal_grant({"participant_id": reviewer["participant_id"],
                "assignment_revision": 1}, binding=self.lead)
        self.assertEqual(ended.exception.code, "participant_formal_execution_ended")
        revision = self.execute({"operation_id": "edited", "operation": "revise_assignment", "input": {
            "assignment_id": assignment["assignment_id"], **self.h.expected("assignment", assignment["assignment_id"]),
            "formal_scope": assignment["formal_scope"], "instructions": "Review the exact claim.", "reason": "Repair."}})
        self.assertTrue(revision["result"]["holder_ended"])
        self.assertEqual(revision["result"]["formal_scope"], assignment["formal_scope"])
        self.h.apply("set_work_state", {"target_kind": "assignment", "target_id": assignment["assignment_id"],
            **self.h.expected("assignment", assignment["assignment_id"]), "state": "suspended",
            "reason": "Preserve an intentional hold."}, self.lead)
        self.refused(self.commission(1, key="held"), "review_assigned")
        self.h.apply("set_work_state", {"target_kind": "assignment", "target_id": assignment["assignment_id"],
            **self.h.expected("assignment", assignment["assignment_id"]), "state": "withdrawn",
            "reason": "Replace the ended execution."}, self.lead)
        fresh, = self.execute(self.commission(1, key="fresh"))["result"]["assignments"]
        self.assertNotEqual(fresh["participant_id"], reviewer["participant_id"])
