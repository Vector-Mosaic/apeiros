from __future__ import annotations

import copy
import hashlib
import sys
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
TEST_ROOT = Path(__file__).resolve().parent
for value in (PACKAGE_ROOT, TEST_ROOT):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from research_core.admission_contract import (  # noqa: E402
    FULL_RH_REVIEW_ROLES,
    AdmissionDecision,
    AdmissionReview,
    full_rh_a1_required_for_delta,
    issue_admission_decision_from_verified_output,
    validate_admission_case,
    validate_admission_review,
    verify_admission_review,
)
from research_core.candidate_contract import (  # noqa: E402
    CANDIDATE_REVISION_SCHEMA_REPO_PATH,
    CandidateRevision,
    candidate_schema_digest,
    issue_candidate_revision_from_verified_output,
    validate_candidate_revision,
    verify_candidate_revision,
)
from research_core.canonical_snapshot import load_canonical_snapshot  # noqa: E402
from research_core.evidence_store import EvidenceCAS  # noqa: E402
from research_core.mission_semantic_output import (  # noqa: E402
    load_verified_session_semantic_output,
    validate_research_admission_decision_outcome,
)
from research_core.research_model import deep_thaw  # noqa: E402
import research_core_test_support as test_support  # noqa: E402
from research_core_test_support import (  # noqa: E402
    autonomous_loop_admission_case_fixture as admission_case_fixture,
    autonomous_loop_admission_decision_document as admission_decision_document,
    autonomous_loop_issue_candidate_fixture as issue_candidate_fixture,
    autonomous_loop_issue_admission_case_for_successor as issue_case_for_successor,
    autonomous_loop_issued_admission_fixture as issued_admission_fixture,
    autonomous_loop_issued_review_fixture as issued_review_fixture,
    autonomous_loop_verified_output_variant as verified_output_variant,
)


def _schema_digest(relative_path: str, *, root: Path = REPO_ROOT) -> str:
    return hashlib.sha256((root / relative_path).read_bytes()).hexdigest()


def _issue_full_rh_candidate_fixture(
    test_case: unittest.TestCase,
) -> tuple[CandidateRevision, object]:
    fixture = test_support.StoreBoundMissionSemanticOutputFixture(test_case)
    document = fixture.exact_output()
    candidate_update = test_support.autonomous_loop_synthesis_document(
        disposition="candidate_update"
    )
    for key in (
        "disposition",
        "candidate",
        "refutation",
        "open_questions",
        "no_result_reason",
    ):
        document[key] = copy.deepcopy(candidate_update[key])
    proposal = document["candidate"]
    proposal["proposed_lifecycle"] = "ready_for_independent_review"
    proposal["gaps"] = []
    proposal["full_rh_case"] = True
    proposal["exact_statement"] = (
        "Every nontrivial zero of the Riemann zeta function lies on the critical line."
    )
    proposal["claimed_scope"] = "complete proof of the Riemann Hypothesis"
    proposal["non_inferences"] = ["no public-disclosure authority"]
    fixture.arrange_output(document)
    fixture.execute()
    verified = load_verified_session_semantic_output(
        store=fixture.store,
        cas=EvidenceCAS(fixture.store.paths),
        mission_bundle=fixture.settled_mission,
        session_id="session.1",
        repo_root=REPO_ROOT,
        actor="full-rh-candidate-contract-test",
    )
    issued = issue_candidate_revision_from_verified_output(
        verified,
        repo_root=REPO_ROOT,
    )
    test_case.assertTrue(issued.ok, issued.failure)
    assert issued.value is not None
    return issued.value, verified


def _admission_case_document_for_successor(
    candidate: CandidateRevision,
    successor: dict,
    *,
    declared_review_roles: list[str],
    repo_root: Path = REPO_ROOT,
) -> tuple[dict, bytes]:
    case, successor_bytes, _verified = issue_case_for_successor(
        candidate,
        successor,
        declared_review_roles=declared_review_roles,
        case_id="admission.case.full-rh.1",
        repo_root=repo_root,
    )
    document = deep_thaw(case.document)
    document["declared_review_roles"] = list(declared_review_roles)
    document["full_rh_case"] = bool(candidate.document["full_rh_case"])
    return document, successor_bytes


class CandidateContractTests(unittest.TestCase):
    def test_issuance_derives_all_provenance_from_verified_output(self) -> None:
        candidate, verified = issue_candidate_fixture(self)
        author = candidate.document["author"]
        self.assertEqual(
            author["principal_id"], f"principal.attempt.{verified.attempt_id}"
        )
        self.assertEqual(author["mission_bundle_digest"], verified.mission_bundle_digest)
        self.assertEqual(author["session_plan_digest"], verified.session_plan_digest)
        self.assertEqual(author["result_digest"], verified.result_digest)
        self.assertEqual(author["context_digest"], verified.context_digest)
        self.assertEqual(
            author["context_manifest_sha256"], verified.context_manifest_sha256
        )
        self.assertEqual(
            candidate.document["evidence_closure"]["closure_digest"],
            verified.closure_digest,
        )
        self.assertEqual(candidate.document["created_at"], verified.finished_at)
        self.assertIn(
            {
                "kind": "evidence",
                "id": verified.evidence_id,
                "revision": verified.evidence_revision,
                "digest_sha256": verified.evidence_payload_digest,
            },
            deep_thaw(candidate.document["component_evidence_refs"]),
        )
        self.assertEqual(len(candidate.document["argument_steps"]), 2)
        self.assertTrue(verify_candidate_revision(candidate, repo_root=REPO_ROOT))

    def test_plain_document_validation_never_issues_candidate_authority(self) -> None:
        candidate, _ = issue_candidate_fixture(self)
        validated = validate_candidate_revision(
            deep_thaw(candidate.document), repo_root=REPO_ROOT
        )
        self.assertTrue(validated.ok, validated.failure)
        self.assertNotIsInstance(validated.value, CandidateRevision)
        with self.assertRaisesRegex(ValueError, "issued only"):
            CandidateRevision(
                document=deep_thaw(candidate.document),
                digest_sha256=candidate.digest_sha256,
            )

    def test_candidate_schema_digest_is_exact_bytes(self) -> None:
        self.assertEqual(
            candidate_schema_digest(REPO_ROOT),
            _schema_digest(CANDIDATE_REVISION_SCHEMA_REPO_PATH),
        )


class AutonomousAdmissionContractTests(unittest.TestCase):
    def test_full_rh_scope_classifier_catches_direct_claim_and_edge_bypasses(
        self,
    ) -> None:
        loaded = load_canonical_snapshot(REPO_ROOT)
        self.assertTrue(loaded.ok, loaded.failure)
        assert loaded.value is not None
        state = loaded.value.state

        supporting_claim = {
            "pointer": "/claims/@id=claim.supporting",
            "after": {
                "id": "claim.supporting",
                "rh_chain_status": "usable",
                "implies": ["node.theta_source"],
            },
        }
        self.assertFalse(
            full_rh_a1_required_for_delta(state, [supporting_claim])
        )

        direct_claim = copy.deepcopy(supporting_claim)
        direct_claim["after"]["implies"] = ["node.rh"]
        self.assertTrue(full_rh_a1_required_for_delta(state, [direct_claim]))

        direct_edge = {
            "pointer": "/dag/edges/@id=edge.supporting_to_rh",
            "after": {
                "id": "edge.supporting_to_rh",
                "from": "node.supporting",
                "to": "node.rh",
                "relation": "would_imply",
                "status": "verified_implication",
            },
        }
        self.assertTrue(full_rh_a1_required_for_delta(state, [direct_edge]))

    def test_full_rh_candidate_is_monotone_and_requires_closed_review_profile(
        self,
    ) -> None:
        candidate, _verified = _issue_full_rh_candidate_fixture(self)
        loaded = load_canonical_snapshot(REPO_ROOT)
        self.assertTrue(loaded.ok, loaded.failure)
        assert loaded.value is not None
        successor = deep_thaw(loaded.value.state)
        successor["project"]["title"] += " exact Candidate review"

        incomplete_document, _ = _admission_case_document_for_successor(
            candidate,
            successor,
            declared_review_roles=["logical_validity"],
        )
        incomplete = validate_admission_case(
            incomplete_document,
            candidate=candidate,
            repo_root=REPO_ROOT,
        )
        self.assertFalse(incomplete.ok)
        self.assertEqual(
            incomplete.failure.code,
            "admission_full_rh_review_profile_incomplete",
        )

        complete_document = copy.deepcopy(incomplete_document)
        complete_document["declared_review_roles"] = list(FULL_RH_REVIEW_ROLES)
        complete = validate_admission_case(
            complete_document,
            candidate=candidate,
            repo_root=REPO_ROOT,
        )
        self.assertTrue(complete.ok, complete.failure)

    def test_false_labeled_structural_rh_delta_is_rejected(self) -> None:
        candidate, _verified = issue_candidate_fixture(self)
        loaded = load_canonical_snapshot(REPO_ROOT)
        self.assertTrue(loaded.ok, loaded.failure)
        assert loaded.value is not None
        successor = deep_thaw(loaded.value.state)
        successor["project"]["proof_status"] = "purported_complete_proof"
        document, _ = _admission_case_document_for_successor(
            candidate,
            successor,
            declared_review_roles=["logical_validity"],
        )
        rejected = validate_admission_case(
            document,
            candidate=candidate,
            repo_root=REPO_ROOT,
        )
        self.assertFalse(rejected.ok)
        self.assertEqual(
            rejected.failure.code,
            "admission_full_rh_scope_mismatch",
        )

    def test_reviewer_may_also_admit_but_author_may_do_neither(self) -> None:
        candidate, case, review, decision, _ = issued_admission_fixture(self)
        self.assertEqual(
            review.document["reviewer"]["principal_id"],
            decision.document["admitter"]["principal_id"],
        )
        self.assertNotEqual(
            candidate.document["author"]["principal_id"],
            review.document["reviewer"]["principal_id"],
        )
        self.assertTrue(
            verify_admission_review(
                review,
                candidate=candidate,
                case=case,
                repo_root=REPO_ROOT,
            )
        )
        self.assertEqual(
            review.document["reviewer"]["evidence_closure_digest"],
            review.document["review_output_closure"]["closure_digest"],
        )
        self.assertEqual(
            decision.document["admitter"]["evidence_closure_digest"],
            decision.document["decision_output_closure"]["closure_digest"],
        )

        invalid_review = deep_thaw(review.document)
        author = candidate.document["author"]
        invalid_reviewer = deep_thaw(invalid_review["reviewer"])
        for field_name in ("principal_id", "session_id", "attempt_id"):
            invalid_reviewer[field_name] = author[field_name]
        invalid_review["reviewer"] = invalid_reviewer
        rejected_review = validate_admission_review(
            invalid_review,
            candidate=candidate,
            case=case,
            repo_root=REPO_ROOT,
        )
        self.assertFalse(rejected_review.ok)
        self.assertEqual(
            rejected_review.failure.code, "admission_role_separation_violation"
        )

    def test_author_cannot_admit_even_with_valid_decision_content(self) -> None:
        candidate, base_verified = issue_candidate_fixture(self)
        case, _ = admission_case_fixture(candidate)
        review, _ = issued_review_fixture(self, candidate, case, base_verified)
        raw = admission_decision_document(rejected=False)
        raw.update(
            {
                "mission_id": candidate.document["author"]["mission_id"],
                "session_id": "session.admission.author-collision",
                "case_ref": deep_thaw(case.to_reference()),
                "candidate_ref": deep_thaw(candidate.to_reference()),
                "review_refs": [deep_thaw(review.to_reference())],
            }
        )
        validated = validate_research_admission_decision_outcome(
            raw, repo_root=REPO_ROOT
        )
        self.assertTrue(validated.ok, validated.failure)
        assert validated.value is not None
        same_author_attempt = verified_output_variant(
            base_verified,
            validated.value,
            lane="author-collision",
            attempt_id=base_verified.attempt_id,
        )
        rejected_decision = issue_admission_decision_from_verified_output(
            same_author_attempt,
            candidate=candidate,
            case=case,
            reviews=[review],
            repo_root=REPO_ROOT,
        )
        self.assertFalse(rejected_decision.ok)
        self.assertEqual(
            rejected_decision.failure.code, "admission_role_separation_violation"
        )

    def test_authorization_requires_every_declared_supporting_role(self) -> None:
        candidate, base_verified = issue_candidate_fixture(self)
        loaded = load_canonical_snapshot(REPO_ROOT)
        self.assertTrue(loaded.ok, loaded.failure)
        assert loaded.value is not None
        successor = deep_thaw(loaded.value.state)
        successor["project"]["title"] = (
            "Riemann Hypothesis expanded autonomous Admission test"
        )
        case, _successor_bytes, _verified = issue_case_for_successor(
            candidate,
            successor,
            declared_review_roles=["logical_validity", "source_integrity"],
            base_verified=base_verified,
            case_id="admission.case.candidate.1.r2.expanded",
            repo_root=REPO_ROOT,
        )
        review, review_verified = issued_review_fixture(
            self, candidate, case, base_verified
        )
        raw = admission_decision_document(rejected=False)
        raw.update(
            {
                "mission_id": candidate.document["author"]["mission_id"],
                "session_id": "session.admission.missing-role",
                "case_ref": deep_thaw(case.to_reference()),
                "candidate_ref": deep_thaw(candidate.to_reference()),
                "review_refs": [deep_thaw(review.to_reference())],
            }
        )
        validated = validate_research_admission_decision_outcome(
            raw, repo_root=REPO_ROOT
        )
        self.assertTrue(validated.ok, validated.failure)
        assert validated.value is not None
        verified = verified_output_variant(
            base_verified,
            validated.value,
            lane="missing-role",
            attempt_id=review_verified.attempt_id,
        )
        result = issue_admission_decision_from_verified_output(
            verified,
            candidate=candidate,
            case=case,
            reviews=[review],
            repo_root=REPO_ROOT,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "admission_authorization_ineligible")

    def test_decision_cannot_be_caller_forged(self) -> None:
        candidate, case, review, decision, _ = issued_admission_fixture(self)
        with self.assertRaisesRegex(ValueError, "issued only"):
            AdmissionReview(
                document=deep_thaw(review.document),
                digest_sha256=review.digest_sha256,
            )
        with self.assertRaisesRegex(ValueError, "issued only"):
            AdmissionDecision(
                document=deep_thaw(decision.document),
                digest_sha256=decision.digest_sha256,
            )
        self.assertEqual(case.document["canonical_effect"], "none")
        self.assertEqual(review.document["canonical_effect"], "none")
        self.assertEqual(decision.document["canonical_effect"], "none")

if __name__ == "__main__":
    unittest.main()
