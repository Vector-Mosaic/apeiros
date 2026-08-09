from __future__ import annotations

import hashlib
import sys
import unittest
from dataclasses import replace
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.research_collision import (  # noqa: E402
    CollisionIdentity,
    CollisionMergePermit,
    TargetRestatementFinding,
    build_collision_evidence,
    issue_literal_duplicate_merge_permit,
)


def _digest(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


class ResearchCollisionTests(unittest.TestCase):
    def test_only_exact_literal_duplicates_receive_merge_permits(self) -> None:
        evidence = build_collision_evidence(
            left_candidate_id="candidate.left",
            right_candidate_id="candidate.right",
            declared_horizon_digest=_digest("horizon"),
            identity=CollisionIdentity.LITERAL_DUPLICATE,
            target_restatement=TargetRestatementFinding.PRESENT,
        )
        permit = issue_literal_duplicate_merge_permit(
            evidence,
            survivor_candidate_id="candidate.left",
            alias_candidate_id="candidate.right",
        )
        permit.verify_issued()
        self.assertTrue(evidence.merge_eligible)
        self.assertEqual(permit.collision_evidence_digest, evidence.evidence_digest)

        with self.assertRaisesRegex(ValueError, "process-issued"):
            CollisionMergePermit(
                collision_id=evidence.collision_id,
                collision_evidence_digest=evidence.evidence_digest,
                survivor_candidate_id="candidate.left",
                alias_candidate_id="candidate.right",
            )
        with self.assertRaisesRegex(ValueError, "issuer binding is stale"):
            replace(
                permit,
                survivor_candidate_id="candidate.right",
                alias_candidate_id="candidate.left",
            )

        nonliteral = build_collision_evidence(
            left_candidate_id="candidate.left",
            right_candidate_id="candidate.right",
            declared_horizon_digest=_digest("horizon"),
            identity=CollisionIdentity.SUSPECTED_NONTRIVIAL_EQUIVALENCE,
            target_restatement=TargetRestatementFinding.ABSENT,
        )
        with self.assertRaisesRegex(ValueError, "literal_duplicate"):
            issue_literal_duplicate_merge_permit(
                nonliteral,
                survivor_candidate_id="candidate.left",
                alias_candidate_id="candidate.right",
            )

    def test_collision_finding_is_proof_neutral_and_digest_bound(self) -> None:
        evidence = build_collision_evidence(
            left_candidate_id="candidate.alpha",
            right_candidate_id="candidate.beta",
            declared_horizon_digest=_digest("declared-horizon"),
            identity=CollisionIdentity.UNRESOLVED,
            target_restatement=TargetRestatementFinding.UNRESOLVED,
        )
        self.assertFalse(evidence.merge_eligible)
        self.assertEqual(evidence.canonical_effect, "none")
        with self.assertRaisesRegex(ValueError, "digest is stale"):
            replace(evidence, evidence_digest="f" * 64)


if __name__ == "__main__":
    unittest.main()
