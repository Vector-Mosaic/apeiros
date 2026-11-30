"""Carry a checked step from a rejected intermediate Case into a corrected BSD Case."""
import os
import unittest

import test_bsd_mission_genesis_cli as genesis
from current_participant_admission_fixture import _assign_formal, _evidence_ref
from research_core.mission_interface import MissionInterfaceError
import test_bsd_opening_science as opening
import test_current_intermediate_admission as intermediate


@unittest.skipUnless(os.environ.get("RH_NATIVE_INDEX_LIBRARY") and os.environ.get("RH_NATIVE_INDEX_SHA256"),
                     "requires the staging-admitted native Store")
class IntermediateComponentReuseTests(unittest.TestCase):
    setUp = genesis.BSDMissionGenesisCliTests.setUp
    run_genesis = genesis.BSDMissionGenesisCliTests.run_genesis
    candidate = intermediate.IntermediateAdmissionHarness.candidate
    read_item = intermediate.IntermediateAdmissionHarness.read_item

    def test_checked_branch_survives_correction_to_a_different_branch(self):
        self.interface, self.h = genesis.BSDMissionGenesisCliTests.open_organization(self)
        opening.BSDOpeningScienceTests.initialize(self)
        self.interface.admit_participant_runtime()
        self.h.lease = self.interface._writer_lease()
        self.h.role1 = self.h.bootstrap()
        self.h.investigation(self.h.role1, identity="investigation.admission-fixture")
        self.author = self.h.assignment(self.h.role1, responsibility_id="investigation.admission-fixture",
                                        identity="assignment.square-author", role="researcher")
        context = self.h.store.read_context_revision("context.bsd.scientific")
        context_ref = {"id": "context:context.bsd.scientific", "revision": context["revision"],
                       "payload_sha256": context["payload_digest"]}

        def open_case(candidate, name, change):
            opened = self.interface.open_participant_admission_case({"candidate_ref": candidate, "intermediate": {
                "claim_id": "claim.positive-square", "expected_head": None, "dependencies": [], "change_basis": change}},
                binding=self.h.role1, operation_id=name)
            case = _evidence_ref(opened["case_ref"])
            return {"kind": "evidence", "identity": case.evidence_id,
                    "revision": case.revision, "payload_sha256": case.payload_sha256}

        def assign(target, role, name):
            return _assign_formal(self.h, self.interface, context_ref, role, target, name=name)

        original = self.candidate("all-positive", "Every real x has positive square.", "Square its absolute value.")
        target = open_case(original, "open-square", "Check positivity for all real inputs.")
        candidate_ref = {"kind": "candidate", "identity": original["id"].removeprefix("candidate:"),
                         "revision": original["revision"], "payload_sha256": original["payload_sha256"]}
        reviewer, grant = assign(target, "admission_reviewer", "original-square-reviewer")
        negative_branch = "For x < 0, x² = (−x)² is a product of two positive factors."
        objection = {"exact_objection": "Zero has square zero.", "affected_scope": "Strict positivity for all x.",
                     "materiality_basis": "The domain includes zero."}
        prior = self.interface.execute_participant_formal({"mode": "submit", "disposition": "material_objection",
            "review_finding": negative_branch + " At x = 0 the proposed strict inequality fails.",
            "cited_basis": [candidate_ref], "objections": [objection],
            "second_judgment_reason": "Check whether the zero counterexample defeats the full statement."},
            grant=grant, binding=reviewer, operation_id="old-square-review")
        admitter, grant = assign(target, "admitter", "original-square-admitter")
        self.interface.execute_participant_formal({"mode": "submit", "disposition": "reject",
            "decision_basis": "Setting x to zero refutes the frozen inequality.", "objections": [objection],
            "cited_basis": [candidate_ref]}, grant=grant, binding=admitter, operation_id="old-square-rejection")

        repaired = self.candidate("nonzero-positive", "Every nonzero real x has positive square.",
            "For x negative, square −x; for x positive, multiply two positive factors.",
            genealogy=[{"relation": "repair_of", "candidate": {"id": original["id"], "revision": original["revision"]}}])
        target = open_case(repaired, "reopen-square", "Exclude zero; the negative-input branch is unchanged.")
        reviewer, grant = assign(target, "admission_reviewer", "repaired-square-reviewer")
        checked = _evidence_ref(prior["record_ref"])
        handle = f"evidence:{checked.evidence_id}@{checked.revision}"
        source = {"kind": "evidence", "identity": checked.evidence_id,
                  "revision": checked.revision, "payload_sha256": checked.payload_sha256}
        self.assertIn(negative_branch, self.read_item(handle, binding=reviewer)["subject"]["review_finding"])
        finding = {"mode": "submit", "disposition": "no_material_objection",
            "review_finding": "The cited calculation covers the same negative reals. Positive times positive "
                              "covers the other branch. The corrected domain now excludes zero.", "cited_basis": [source],
            "second_judgment_reason": "Check that the negative branch and the positive branch exhaust the new domain."}
        with self.assertRaises(MissionInterfaceError) as stale:
            self.interface.execute_participant_formal({**finding, "cited_basis": [{**source, "payload_sha256": "f" * 64}]},
                grant=grant, binding=reviewer, operation_id="wrong-old-check")
        self.assertEqual(stale.exception.code, "review_cited_basis_invalid")
        review = self.interface.execute_participant_formal(finding, grant=grant, binding=reviewer, operation_id="new-square-review")
        admitter, grant = assign(target, "admitter", "repaired-square-admitter")
        self.assertEqual(grant["review_ref"], _evidence_ref(review["record_ref"]).to_payload())
        self.assertIn(negative_branch, self.read_item(handle, binding=admitter)["subject"]["review_finding"])
        authorization = self.interface.execute_participant_formal({"mode": "submit", "disposition": "authorize_exact_delta",
            "decision_basis": f"The negative branch at {handle} applies with the same real-domain assumption. "
                              "Trichotomy exhausts the new domain by the two strict sign cases."},
            grant=grant, binding=admitter, operation_id="new-square-authorization")
        self.assertEqual(authorization["canonical_effect"], "published_intermediate_claim")
        stored_review = self.h.store.read_intermediate_review(_evidence_ref(review["record_ref"]))
        self.assertEqual([ref.to_payload() for ref in stored_review.cited_basis], [source])
        decision = self.read_item(authorization["record_ref"]["id"] + "@1", binding=admitter)
        self.assertIn(handle, decision["subject"]["decision_basis"])
