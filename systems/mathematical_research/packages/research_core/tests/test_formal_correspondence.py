"""Role1 succession uses only the original formal worker's exact committed case."""
from datetime import datetime, timezone
import json
import os
import unittest
from unittest.mock import patch

import test_bsd_mission_genesis_cli as genesis
import test_bsd_opening_science as opening
from current_participant_admission_fixture import _evidence_ref
from research_core.mission_operation_contract import MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION
from research_core.mission_organization import role1_responsibility_id
from research_core.scientific_target import BSD
from test_current_intermediate_admission import IntermediateAdmissionHarness


@unittest.skipUnless(os.environ.get("RH_NATIVE_INDEX_LIBRARY") and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the staging-admitted native Store")
class FormalCorrespondenceTests(unittest.TestCase):
    run_genesis = genesis.BSDMissionGenesisCliTests.run_genesis
    candidate = IntermediateAdmissionHarness.candidate

    def setUp(self):
        genesis.BSDMissionGenesisCliTests.setUp(self)
        self.interface, self.h = genesis.BSDMissionGenesisCliTests.open_organization(self)
        opening.BSDOpeningScienceTests.initialize(self)
        self.interface.admit_participant_runtime()
        self.h.lease = self.interface._writer_lease()
        self.h.role1 = self.h.bootstrap()
        self.h.investigation(self.h.role1, identity="investigation.admission-fixture")
        self.author = self.h.assignment(self.h.role1, responsibility_id="investigation.admission-fixture",
                                        identity="assignment.correspondence-author", role="researcher")
        context = self.h.store.read_context_revision("context.bsd.scientific")
        self.context = {"id": "context:context.bsd.scientific", "revision": context["revision"],
                        "payload_sha256": context["payload_digest"]}
        self.role1 = role1_responsibility_id(self.h.mission_id)

    def case(self, label):
        candidate = self.candidate(label, "Each real square is strictly positive.", "Apply multiplication in an ordered field.")
        opened = self.interface.open_participant_admission_case({"candidate_ref": candidate, "intermediate": {
            "claim_id": "claim.square-" + label, "expected_head": None, "dependencies": [],
            "change_basis": "Check the strict inequality."}}, binding=self.h.role1, operation_id="open-" + label)
        ref = _evidence_ref(opened["case_ref"])
        return {"kind": "evidence", "identity": ref.evidence_id, "revision": ref.revision, "payload_sha256": ref.payload_sha256}

    def assignment(self, role, target, name):
        return self.h.assignment(self.h.role1, identity="assignment.correspondence-" + name,
            responsibility_id="investigation.admission-fixture", role=role,
            formal_scope={"role": role, "target": target, "context": self.context})

    def send(self, sender):
        return self.interface.read_organization({"mode": "authorize_communication", "kind": "responsibility",
            "id": self.role1, "effect": "communicate", "include_formal_correspondence": True}, binding=sender)

    def committed(self, sender, scope, mode, label):
        grant = self.interface.issue_participant_formal_grant({"participant_id": sender["participant_id"],
            "assignment_revision": scope["assignment_revision"]}, binding=self.h.role1)
        return self.interface.execute_participant_formal({"mode": "submit", **mode}, grant=grant,
            binding=sender, operation_id="correspondence-submit-" + label)

    def read(self, sender, stamp, **scope):
        return self.interface.read_organization({"mode": "formal_correspondence_outcome",
            "correspondence": {"sender": sender, "sent_at": stamp, **scope}})["outcome"]

    def test_access_precedes_grant_and_only_the_original_exact_outcome_is_presented(self):
        first = self.case("first")
        other = self.case("other")
        a = self.assignment("admission_reviewer", first, "first")
        b = self.assignment("admission_reviewer", other, "other")
        stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        scope = self.send(a)["formal_correspondence"]
        self.assertEqual(scope["addressed_holder_id"], self.h.role1["participant_id"])
        self.assertNotIn("formal_correspondence", self.send(self.author))
        self.assertIsNone(self.read(a, stamp, scope=scope))
        self.assertIsNone(self.read(a, stamp))
        with patch.object(self.h.store, "read_intermediate_case", side_effect=RuntimeError("unavailable")):
            still_authorized = self.send(a)
        self.assertEqual(still_authorized["authorization"]["participant_id"], a["participant_id"])
        self.assertNotIn("formal_correspondence", still_authorized)
        valid = {"disposition": "no_material_objection", "review_finding": "Assumed for the independent fixture case."}
        other_scope = self.send(b)["formal_correspondence"]
        other_review = self.committed(b, other_scope, valid, "other")
        self.assertIsNone(self.read(a, stamp))
        raised = {"exact_objection": "Zero is a counterexample.", "materiality_basis": "Its square is zero.",
                  "affected_scope": "The asserted strict inequality on all reals."}
        review = self.committed(a, scope, {"disposition": "material_objection", "review_finding": raised["exact_objection"],
                                          "objections": [raised]}, "original")
        self.h.successor(self.h.role1, "assignment", scope["assignment_id"], suffix="new-author")
        self.h.role1 = self.h.successor(self.h.role1, "responsibility", self.role1, suffix="new-role1")
        judgment = self.read(a, stamp, scope=scope)
        self.assertEqual(judgment, self.read(a, stamp))
        self.assertEqual(judgment["kind"], "review")
        self.assertEqual(judgment["disposition"], "material_objection")
        self.assertEqual(judgment["objections"], ["Zero is a counterexample."])
        self.assertEqual(judgment["record_handle"], review["retrieval_handle"])
        self.assertNotEqual(judgment["record_handle"], other_review["retrieval_handle"])
        self.assertEqual(judgment["addressed_holder_id"], scope["addressed_holder_id"])
        self.assertEqual(judgment["assignment_revision"], scope["assignment_revision"])
        item, = self.interface.execute_participant_research_read({"mode": "retrieve", "selection": {
            "mode": "read", "purpose": "Read the original objection on succession.", "ids": [judgment["record_handle"]]}},
            binding=self.h.role1, participant_query_context={"cursor_mac_key": "9a" * 32})["result"]["items"]
        self.assertEqual(json.loads(item["readable_content"])["subject"]["objections"][0], raised)
        self.assertIsNone(self.read({**a, "native_thread_id": b["native_thread_id"]}, stamp))
        self.assertIsNone(self.read(a, stamp, scope=other_scope))
        self.assertIsNone(self.read(a, stamp, scope={**scope, "candidate_ref": other_scope["candidate_ref"]}))
        self.assertIsNone(self.read(a, datetime.now(timezone.utc).isoformat(timespec="milliseconds")))
        with self.assertRaises(ValueError):
            self.interface.read_organization({"mode": "formal_correspondence_outcome",
                "correspondence": {"sender": a, "sent_at": stamp}}, binding=self.h.role1)

    def test_decision_is_distinct_from_the_review_of_the_same_case(self):
        case = self.case("decision")
        reviewer = self.assignment("admission_reviewer", case, "r")
        stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        review_scope = self.send(reviewer)["formal_correspondence"]
        review = self.committed(reviewer, review_scope, {"disposition": "no_material_objection",
            "review_finding": "No objection raised in this fixture review.",
            "second_judgment_reason": "Determine whether the strict sign also holds at the boundary."}, "r")
        admitter = self.assignment("admitter", case, "d")
        scope = self.send(admitter)["formal_correspondence"]
        stamp_d = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        self.assertIsNone(self.read(admitter, stamp_d, scope=scope))
        citation = {"kind": "candidate", "identity": scope["candidate_ref"]["candidate_id"],
                    "revision": scope["candidate_ref"]["revision"], "payload_sha256": scope["candidate_ref"]["digest_sha256"]}
        decision = self.committed(admitter, scope, {"disposition": "reject", "decision_basis": "Counterexample at zero.",
            "objections": [{"exact_objection": "At zero the strict inequality fails.",
                "affected_scope": "The real domain.", "materiality_basis": "Zero squared is zero."}],
            "cited_basis": [citation]}, "d")
        resolved = self.read(admitter, stamp_d, scope=scope)
        self.assertEqual(resolved["kind"], "decision")
        self.assertEqual(resolved["disposition"], "reject")
        self.assertEqual(resolved["record_handle"], decision["retrieval_handle"])
        self.assertEqual(self.read(reviewer, stamp, scope=review_scope)["record_handle"], review["retrieval_handle"])

    def test_a1_triage_and_complete_case_each_keep_their_own_actor_and_scientific_handle(self):
        from current_participant_admission_fixture import open_complete_case
        from test_complete_claim_admission import FINITE_SUM_RECONSTRUCTION

        original = self.interface.execute_participant_formal
        observations = {}

        def capture_before_commit(request, *, binding, grant, **kwargs):
            role = grant["role"]
            if request.get("mode") == "submit":
                stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
                scope = self.send(binding)["formal_correspondence"]
                self.assertIsNone(self.read(binding, stamp, scope=scope))
                observations[role] = (binding, stamp, scope)
            return original(request, binding=binding, grant=grant, **kwargs)

        with patch.object(self.interface, "execute_participant_formal", side_effect=capture_before_commit):
            case = open_complete_case(self, self.h, self.interface, self.context, label="complete-correspondence")
            actor, grant = case.assign("admission_reviewer")
            review = self.interface.execute_participant_formal({"mode": "submit",
                "disposition": "no_material_objection", "review_finding": "The fixture finite sum covers every term.",
                "reconstruction": FINITE_SUM_RECONSTRUCTION}, grant=grant, binding=actor, operation_id="complete-review")
            review_ref = _evidence_ref(review["record_ref"])
            actor, grant = case.assign("admitter")
            decision = self.interface.execute_participant_formal({"mode": "submit",
                "disposition": "authorize_exact_delta", "decision_basis": "The fixture sum includes every term.",
                "verified_reconstruction": review_ref.payload_sha256}, grant=grant, binding=actor,
                operation_id="complete-decision")
            decision_ref = _evidence_ref(decision["record_ref"])

        checks = (("candidate_a1_reviewer", "triage", "admission_ready", case.triage_ref),
                  ("admission_reviewer", "review", "no_material_objection", review_ref),
                  ("admitter", "decision", "authorize_exact_delta", decision_ref))
        for role, kind, disposition, ref in checks:
            with self.subTest(role=role):
                sender, stamp, scope = observations[role]
                result = self.read(sender, stamp, scope=scope)
                self.assertEqual(result, self.read(sender, stamp))
                self.assertEqual(result["kind"], kind)
                self.assertEqual(result["disposition"], disposition)
                self.assertEqual(result["record_handle"], ref.retrieval_handle)
                self.assertEqual(result["case_handle"], None if kind == "triage" else case.case_ref.retrieval_handle)
                self.assertIsNone(self.read(self.author, stamp, scope=scope))
                self.assertIsNone(self.read(sender, datetime.now(timezone.utc).isoformat(timespec="milliseconds"), scope=scope))

    def test_invalidated_a1_supplies_its_actual_defect_without_an_admission_case(self):
        candidate_id = "candidate.correspondence-invalidated"
        saved = self.interface.execute_participant_semantic_operation({
            "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION, "operation": "record_candidate",
            "input": {"candidate_id": "candidate:" + candidate_id, "proposal_kind": "proof_architecture",
                "exact_statement": BSD.statement, "mechanism": "Synthetic attempted argument for the fixture.",
                "scope_and_reach": "A claimed complete proof.", "complete_target_claim": {
                    "target": BSD.selector, "disposition": "proof"},
                "standing": {"status": "open", "basis": "Exercise formal triage."},
                "non_inferences": ["No mathematical conclusion follows from the engineering fixture."]}},
            binding=self.author, operation_id="invalidated-candidate")
        self.assertEqual(saved["status"], "completed")
        row = self.h.store.read_candidate_revision(mission_id=self.h.mission_id, candidate_id=candidate_id)
        author = self.assignment("candidate_a1_reviewer", {"kind": "candidate", "identity": candidate_id,
            "revision": row["revision"], "payload_sha256": row["payload_digest"]}, "triage-defect")
        stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        scope = self.send(author)["formal_correspondence"]
        defect = "The calculation assumes equality of the two ranks."
        outcome = self.committed(author, scope, {"disposition": "invalidated", "review_finding": defect,
            "no_remaining_material_objection": False, "concrete_defects": [{"exact_defect": defect,
                "affected_scope": "The claim for every curve.", "sufficiency_basis": "The required implication is circular."}]},
            "invalidated")
        found = self.read(author, stamp, scope=scope)
        self.assertEqual(found["kind"], "triage")
        self.assertEqual(found["disposition"], "invalidated")
        self.assertIsNone(found["case_handle"])
        self.assertEqual(found["objections"], [defect])
        self.assertEqual(found["record_handle"], "evidence:" + outcome["triage_evidence_ref"]["evidence_id"] + "@1")
