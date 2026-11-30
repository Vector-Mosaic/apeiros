"""Exact intermediate mathematical scope and versioned publication semantics."""
from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.candidate_a1_triage import CandidateA1Ref
from research_core.complete_claim_admission import (
    ADMISSION_ADMITTER_ROLE, ADMISSION_REVIEWER_ROLE, AdmissionActorProvenance,
    AdmissionMaterialObjection, AdmissionObjectionResolution, AdmissionOwnerRevisionRef,
)
from research_core.intermediate_admission import (
    ClaimRevisionRef, IntermediateCase, IntermediateDecision, IntermediateReview, PublishedClaim,
    candidate_claim, intermediate_from_evidence, published_claim_prefix,
)
from research_core.proof_criteria import THETA_CRITERION_ID, THETA_CRITERION_SUBJECTS
from research_core.scientific_target import BSD


def actor(role, name):
    binding = {"participant_id": name, "execution_id": "execution." + name, "native_thread_id": "thread." + name,
               "responsibility_id": "investigation.1", "assignment_id": "assignment." + name,
               "assignment_revision": 1}
    return AdmissionActorProvenance(role=role, identity="actor." + name, thread_id=binding["native_thread_id"],
        root_thread_id=None, parent_thread_id=None, assignment_id=binding["assignment_id"],
        context_id="context.review", context_revision=1, context_digest_sha256="9" * 64,
        grant_id="grant." + name, grant_digest_sha256="8" * 64, participant_binding=binding)


class IntermediateAdmissionDomainTests(unittest.TestCase):
    def setUp(self):
        self.prior = ClaimRevisionRef("claims", "claim.fixture", 0, "a" * 64)
        self.document = {"schema_version": 5, "exact_statement": "A uniform bound holds on the closed interval.",
                         "proposal_kind": "lemma", "domain": "[0,1]", "hypotheses": ["The derivative is bounded."],
                         "limitations": ["No conclusion for the open half-line."]}
        self.candidate = CandidateA1Ref("mission.1", "candidate.uniform_bound", 4, "c" * 64)
        self.citation = AdmissionOwnerRevisionRef("evidence", "evidence.bound", 2, "b" * 64)
        self.case = IntermediateCase(project_id="project.riemann_hypothesis", candidate_ref=self.candidate,
            opened_by={"participant_id": "role1", "execution_id": "open.1", "native_thread_id": "thread.open"},
            baseline_authority_digest="a" * 64, claim_id=self.prior.identity, expected_head=self.prior,
            dependencies=(), change_basis="The closed interval has a finite derivative bound.",
            claim=candidate_claim(self.document), source_closure=(self.citation,),
            contributors=({"participant_id": "author", "native_thread_id": "thread.author"},))
        self.review = IntermediateReview(self.candidate, self.case.ref, actor(ADMISSION_REVIEWER_ROLE, "reviewer"),
            "no_material_objection", "Recovered the uniform estimate from the specified derivative bound.",
            limitations=("The proof uses the same derivative bound throughout the interval.",))
        self.decision = IntermediateDecision(self.candidate, self.case.ref, self.review.ref,
            actor(ADMISSION_ADMITTER_ROLE, "admitter"), "authorize_exact_delta",
            "I checked the derivative and interval hypotheses.", cited_basis=(self.citation,))

    def test_exact_roundtrip_and_contiguous_item_versions(self):
        published = PublishedClaim.from_authorization(self.case, self.review, self.decision)
        for record in (self.case, self.review, self.decision, published):
            self.assertEqual(record, intermediate_from_evidence(record.evidence))
            record.verify_prepared()
        self.assertEqual(published.revision, 1)
        self.assertEqual(published.claim["domain"], "[0,1]")
        self.assertEqual(published.claim["limitations"], ("No conclusion for the open half-line.",))
        self.assertEqual(published.review_limitations, self.review.limitations)
        self.assertEqual(published.claim_ref.payload_sha256, published.ref.payload_sha256)
        self.assertTrue(published.evidence_id.startswith(published_claim_prefix("mission.1")))
        self.assertFalse(published.evidence_id.startswith(published_claim_prefix("mission.2")))
        successor_case = replace(self.case, expected_head=published.claim_ref)
        successor_review = replace(self.review, case_ref=successor_case.ref)
        successor_decision = replace(self.decision, case_ref=successor_case.ref, review_ref=successor_review.ref)
        successor = PublishedClaim.from_authorization(successor_case, successor_review, successor_decision)
        self.assertEqual(successor.revision, 2)
        self.assertEqual(successor.evidence_id, published.evidence_id)
        self.assertEqual(successor.expected_head, published.claim_ref)

    def test_contributor_separation_and_case_replay(self):
        reopened = replace(self.case, change_basis="Different wording about the same Candidate.")
        self.assertEqual(reopened.evidence_id, self.case.evidence_id)
        self.assertNotEqual(reopened.payload_digest, self.case.payload_digest)
        for participant in ("author", "role1", "reviewer"):
            decision = replace(self.decision, admitter=actor(ADMISSION_ADMITTER_ROLE, participant))
            with self.subTest(participant=participant), self.assertRaises(ValueError):
                PublishedClaim.from_authorization(self.case, self.review, decision)
        with self.assertRaises(ValueError):
            PublishedClaim.from_authorization(reopened, self.review, self.decision)

    def test_bsd_claims_and_corrections_keep_their_own_protected_target(self):
        case = replace(self.case, project_id=BSD.project_id, claim_id="claim.BSD-lemma", expected_head=None)
        with self.assertRaisesRegex(ValueError, "protected target"):
            replace(case, claim_id=BSD.claim_id)
        with self.assertRaisesRegex(ValueError, "theta proof criterion"):
            replace(case, claim_id=THETA_CRITERION_ID, proof_criterion_subjects=THETA_CRITERION_SUBJECTS)
        self.assertNotIn("target_selector", self.review.evidence.subject)
        self.assertNotIn("target_selector", self.decision.evidence.subject)
        for revision in (1, 2):
            legacy_review = replace(self.review, case_ref=case.ref)
            review = replace(self.review, case_ref=case.ref, target_selector=BSD.selector)
            decision = replace(self.decision, case_ref=case.ref, review_ref=review.ref, target_selector=BSD.selector)
            publication = PublishedClaim.from_authorization(case, review, decision)
            self.assertEqual(publication.revision, revision)
            if revision == 1:
                # Existing Case, Review, Decision and publication digests are
                # referenced by other research records. Capture their wire form
                # from the sealed pre-single-review BSD release.
                self.assertEqual([record.payload_digest for record in (case, review, decision, publication)], [
                    "2d253fbcef9f27a885a13fd9a93c4f944645f3b0ce3940c950d6400a1420812b",
                    "700f23cc93ab184d34f2a8ffd5ec6057390ffd47ed5376592de2fd234de980a2",
                    "6e15a4ffb2156bfd53d6c8d100c4d4727def593c3be787d7f07ba08654ca50e7",
                    "85b88ecbe2f56e4e7ace05dbe9962cf4b17c053b528990b62bd3889b5cb6ecbc",
                ])
            for record in (case, review, decision, publication):
                self.assertEqual(record, intermediate_from_evidence(record.evidence))
                self.assertNotIn("RH", " ".join(record.evidence.non_inferences))
            with self.assertRaisesRegex(ValueError, "favorable Review on the same frozen Candidate"):
                PublishedClaim.from_authorization(case, legacy_review, replace(decision, review_ref=legacy_review.ref))
            case = replace(case, expected_head=publication.claim_ref)

    def test_bsd_single_review_publication_identifies_its_exact_scientific_basis(self):
        case = replace(self.case, project_id=BSD.project_id)
        review = replace(self.review, case_ref=case.ref, target_selector=BSD.selector,
                         review_policy="single_review", non_inferences=("No global estimate follows.",))
        publication = PublishedClaim.from_authorization(case, review, None)
        self.assertEqual(publication.candidate_ref, case.candidate_ref)
        self.assertEqual(publication.case_ref, case.ref)
        self.assertEqual(publication.review_ref, review.ref)
        self.assertIsNone(publication.decision_ref)
        self.assertEqual(publication.claim, case.claim)
        self.assertEqual(publication.review_limitations, review.limitations)
        self.assertEqual(publication.review_non_inferences, review.non_inferences)
        self.assertEqual(publication.decision_limitations, ())
        self.assertEqual(publication.decision_non_inferences, ())
        for record in (review, publication):
            self.assertEqual(intermediate_from_evidence(record.evidence), record)

    def test_proof_criterion_retains_the_reviewed_subjects_and_legacy_bytes(self):
        # Before scoped criteria, this ordinary claim ID was syntactically valid.
        ordinary = replace(self.case, claim_id=THETA_CRITERION_ID, expected_head=None)
        self.assertNotIn("proof_criterion_subjects", ordinary.evidence.subject)
        self.assertEqual(intermediate_from_evidence(ordinary.evidence), ordinary)
        premise = ClaimRevisionRef("claims", "claim.C-163", 1, "d" * 64)
        claim = {**ordinary.claim, "objects": THETA_CRITERION_SUBJECTS,
                 "hypotheses": ["One complete channel is nonnegative."],
                 "exact_statement": "Under the hypothesis the common theta criterion follows.",
                 "gaps": ["A source proof of either complete channel is outstanding."],
                 "non_inferences": ["No channel sign or terminal result has been established."]}
        scoped = replace(ordinary, claim=claim, dependencies=(premise,),
                         proof_criterion_subjects=THETA_CRITERION_SUBJECTS)
        reviewer = replace(self.review, case_ref=scoped.ref)
        decision = replace(self.decision, case_ref=scoped.ref, review_ref=reviewer.ref)
        publication = PublishedClaim.from_authorization(scoped, reviewer, decision)
        self.assertNotEqual(ordinary.evidence_id, scoped.evidence_id)
        for record in (scoped, publication):
            restored = intermediate_from_evidence(record.evidence)
            self.assertEqual(restored, record)
            self.assertEqual(restored.proof_criterion_subjects, THETA_CRITERION_SUBJECTS)
        for missing in ("objects", "hypotheses", "gaps", "non_inferences"):
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                replace(scoped, claim={key: value for key, value in claim.items() if key != missing})
        for change in ({"dependencies": (self.prior,)}, {"proof_criterion_subjects": ("claim.T-001",)},
                       {"claim_id": "claim.some-other-method"}, {"claim": {**claim, "objects": ["unrelated"]}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                replace(scoped, **change)

    def test_scope_protection_and_integrity(self):
        with self.assertRaises(ValueError):
            candidate_claim({**self.document, "complete_target_claim": {
                "target": "riemann_hypothesis", "disposition": "proof"}})
        with self.assertRaises(ValueError):
            replace(self.case, claim_id="claim.T-001", expected_head=None)
        self.assertEqual(ClaimRevisionRef("claims", "claim.T-001", 0, "d" * 64).identity, "claim.T-001")
        with self.assertRaises(ValueError):
            replace(self.case, dependencies=(self.prior,))
        with self.assertRaises(ValueError):
            intermediate_from_evidence(replace(self.case.evidence, revision=2))
        with self.assertRaises(ValueError):
            intermediate_from_evidence(replace(self.review.evidence, security_classification="public"))
        with self.assertRaises(ValueError):
            intermediate_from_evidence(replace(self.case.evidence, subject={**self.case.subject_payload(), "effective": True}))

    def test_every_frozen_objection_must_receive_a_source_backed_answer(self):
        objection = AdmissionMaterialObjection("The bound may change with the point.",
            "The uniform conclusion on [0,1].", "A pointwise bound would not imply the conclusion.")
        original = replace(self.review, disposition="material_objection", objections=(objection,))
        resolution = AdmissionObjectionResolution(0, "The proof fixes one bound for the full interval.", (self.citation,))
        resolved = replace(self.review, prior_review_ref=original.ref, objection_resolutions=(resolution,))
        resolved.check_prior_review(original)
        self.assertEqual(resolved, intermediate_from_evidence(resolved.evidence))
        with self.assertRaisesRegex(ValueError, "must resolve"):
            replace(original, prior_review_ref=original.ref, objection_resolutions=(resolution,))
        with self.assertRaises(ValueError):
            replace(resolved, objection_resolutions=(replace(resolution, objection_index=7),)).check_prior_review(original)
        with self.assertRaises(ValueError):
            PublishedClaim.from_authorization(self.case, original, replace(self.decision, review_ref=original.ref))


if __name__ == "__main__":
    unittest.main()
