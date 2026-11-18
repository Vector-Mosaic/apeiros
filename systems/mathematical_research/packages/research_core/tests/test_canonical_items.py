"""Cut, provenance and local reliance semantics for admitted mathematical claims."""

from __future__ import annotations

import hashlib
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core import canonical_items as items
from research_core.intermediate_admission import ClaimRevisionRef, published_claim_id
from research_core.json_support import canonical_json_bytes
from research_core.workspace_store import WorkspaceIntegrityError


class CanonicalItemsTests(unittest.TestCase):
    def setUp(self):
        records = (
            ("claim.A", ["claim.B"]), ("claim.B", ["claim.C"]), ("claim.C", []), ("claim.U", []),
        )
        authority = {"canonical_state_sha256": "a" * 64}
        self.seed = SimpleNamespace(
            state={"claims": [
                {"id": name, "title": name, "statement": f"Seed {name}", "depends_on": deps}
                for name, deps in records]},
            authority_vector=Mock(to_mapping=Mock(return_value=authority)),
        )
        self.service = SimpleNamespace(_mission_id="mission.rh", _store=Mock())
        self.service._store.read_observation_cut.return_value = {
            "canonical_authority_digest": hashlib.sha256(canonical_json_bytes(authority)).hexdigest()
        }
        self.seed_patch = patch.object(items, "canonical_snapshot_in_snapshot", return_value=self.seed)
        self.load_seed = self.seed_patch.start()
        self.addCleanup(self.seed_patch.stop)
        before = items.seed_item(self.seed, family="claims", identity="claim.C")
        self.publication = SimpleNamespace(
            claim_id="claim.C", claim={"exact_statement": "Corrected C"},
            claim_ref=ClaimRevisionRef("claims", "claim.C", 1, "d" * 64),
            expected_head=ClaimRevisionRef("claims", "claim.C", 0, before["payload_sha256"]),
            decision_ref=Mock(to_payload=Mock(return_value={"evidence_id": "decision", "revision": 1})),
            change_basis="The original implication needs a narrower domain.", baseline_authority_digest="e" * 64,
            ref=Mock(to_payload=Mock(return_value={"evidence_id": "publication", "revision": 1})),
            case_ref=Mock(to_payload=Mock(return_value={"evidence_id": "case", "revision": 1})),
            review_ref=Mock(to_payload=Mock(return_value={"evidence_id": "review", "revision": 1})),
            candidate_ref=Mock(to_payload=Mock(return_value={"candidate_id": "candidate", "revision": 1})),
            review_limitations=("Only the stated domain.",), review_non_inferences=(),
            decision_limitations=(), decision_non_inferences=(), dependencies=[],
        )

        def committed(_mission_id, claim_id, revision, *, project_commit):
            if claim_id == "claim.C" and revision in (1, None) and project_commit >= 20:
                return self.publication, 20
            return None

        self.service._store.read_intermediate_publication_with_origin.side_effect = committed

    def _read(self, handle, cut):
        outcome = items.canonical_item_read(self.service, handle, cut=cut)
        self.assertEqual(outcome["trust_class"], "authenticated_canonical_item")
        return json.loads(outcome["readable_content"])

    def test_current_and_historical_meaning_at_the_selected_cut(self):
        self.assertEqual(self._read("canonical:claims/claim.C", 19)["revision"], 0)
        current = self._read("canonical:claims/claim.C", 20)
        self.assertEqual(current["document"], {"exact_statement": "Corrected C"})
        self.assertEqual(current["review_limitations"], ["Only the stated domain."])
        self.assertEqual(current["origin_project_commit"], 20)
        old = self._read("canonical:claims/claim.C@0", 20)
        self.assertEqual(old["document"]["statement"], "Seed claim.C")
        self.assertEqual(old["temporal_status"], "superseded_at_cut")
        self.assertEqual(old["current_ref"], self.publication.claim_ref.to_payload())
        self.assertEqual(
            items.canonical_item_read(self.service, "canonical:claims/claim.C@1", cut=19)["status"],
            "not_found",
        )

    def test_changed_premise_affects_a_declared_transitive_reliance_only(self):
        self.assertEqual(self._read("canonical:claims/claim.A", 19)["premise_conflicts"], [])
        affected = self._read("canonical:claims/claim.A", 20)
        self.assertEqual(affected["temporal_status"], "current_at_cut")
        conflict, = affected["premise_conflicts"]
        self.assertEqual((conflict["reason"], conflict["via"]), ("stale", "claim.B"))
        self.assertEqual(conflict["current"], self.publication.claim_ref.to_payload())
        self.assertEqual(self._read("canonical:claims/claim.U", 20)["premise_conflicts"], [])

    def test_publication_evidence_must_match_the_cut_and_exact_digest(self):
        evidence_id = published_claim_id("mission.rh", "claim.C")
        ref = {"kind": "evidence", "identity": evidence_id, "revision": 1, "payload_sha256": "d" * 64}
        self.assertEqual(items.publication_conflicts(self.service, [ref], cut=20), ())
        for mismatched, cut in ((ref, 19), ({**ref, "payload_sha256": "0" * 64}, 20)):
            with self.assertRaises(WorkspaceIntegrityError):
                items.publication_conflicts(self.service, [mismatched], cut=cut)
        self.assertIsNone(items.publication_status_for_evidence(
            self.service, evidence_id="other-evidence", revision=1, payload_sha256="c" * 64, cut=20))

    def test_exact_seed_must_be_authenticated_at_its_observation_cut(self):
        self.service._store.read_observation_cut.return_value = {"canonical_authority_digest": "0" * 64}
        with self.assertRaises(WorkspaceIntegrityError):
            self._read("canonical:claims/claim.C@0", 19)


if __name__ == "__main__":
    unittest.main()
