from __future__ import annotations

import hashlib
import json
import sys
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.research_model import (  # noqa: E402
    AuthorityVector,
    CanonicalStateSnapshot,
    SourceClass,
)
from research_core.canonical_snapshot import (  # noqa: E402
    load_canonical_snapshot,
    load_legacy_campaign_snapshot,
)
from research_core.research_projections import (  # noqa: E402
    build_projection_bundle,
    build_refutation_view,
    build_theta_program_compatibility,
    build_universal_proof_kernel,
    project_reference_model,
    serialize_view,
)


STATE_PATH = (
    REPO_ROOT
    / "systems"
    / "mathematical_research"
    / "projects"
    / "riemann_hypothesis"
    / "research_state.json"
)


class ResearchProjectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        raw = STATE_PATH.read_bytes()
        cls.state = json.loads(raw.decode("utf-8"))
        raw_hash = hashlib.sha256(raw).hexdigest()
        vector = AuthorityVector(
            source_class=SourceClass.LIVE_CANONICAL,
            canonical_state_path=STATE_PATH.relative_to(REPO_ROOT).as_posix(),
            canonical_state_sha256=raw_hash,
            canonical_schema_version=2,
            validation_contract_sha256="0" * 64,
        )
        cls.snapshot = CanonicalStateSnapshot(
            authority_vector=vector,
            authorized_path=STATE_PATH,
            raw_sha256=raw_hash,
            schema_version=2,
            validation_contract_sha256="0" * 64,
            state=cls.state,
            validation=None,
            normalized_digest=raw_hash,
        )

    def test_bundle_has_all_plane_separated_views(self) -> None:
        bundle = build_projection_bundle(self.snapshot)
        self.assertEqual(
            set(bundle.views),
            {
                "universal_proof_kernel",
                "theta_program_compatibility",
                "certified_frontier",
                "strategy_workbench_view",
                "refutation_view",
                "legacy_admission_view",
                "preservation_parity",
                "compact_current_view",
            },
        )
        self.assertTrue(all(view.authority_class == "derived_read_only" for view in bundle.views.values()))
        self.assertEqual(bundle.views["strategy_workbench_view"].payload["status"], "not_activated")
        self.assertNotIn("branches", bundle.views["certified_frontier"].payload["dag"])

        result = project_reference_model(self.snapshot)
        self.assertTrue(result.ok, result.failure)
        self.assertEqual(result.mathematical_effect, "none")
        self.assertEqual(result.metrics["view_count"], 8)

    def test_live_authority_load_drives_campaign_compatibility_parity(self) -> None:
        canonical = load_canonical_snapshot(REPO_ROOT)
        campaign = load_legacy_campaign_snapshot(REPO_ROOT)
        self.assertTrue(canonical.ok, canonical.failure)
        self.assertTrue(campaign.ok, campaign.failure)
        bundle = build_projection_bundle(
            canonical.value,
            campaign_snapshot=campaign.value,
        )
        parity_ids = {
            row["current_identity"]
            for row in bundle.views["preservation_parity"].payload["rows"]
        }
        self.assertIn("campaign.campaign_schema_version", parity_ids)
        self.assertIn("campaign.kind", parity_ids)
        self.assertIn("campaign.campaign_status", parity_ids)
        self.assertNotEqual(
            canonical.value.raw_sha256,
            campaign.value.campaign_sha256,
            "Campaign coordination bytes must remain outside canonical math digest",
        )

    def test_universal_kernel_excludes_theta_route(self) -> None:
        universal = build_universal_proof_kernel(self.snapshot)
        encoded = serialize_view(universal).decode("utf-8")
        self.assertNotIn('"claim.T-001"', encoded)
        self.assertNotIn('"obligation.B0"', encoded)
        self.assertNotIn('"obligation.B1"', encoded)
        self.assertNotIn("edge.theta_source_to_stieltjes", encoded)

        theta = build_theta_program_compatibility(self.snapshot)
        theta_encoded = serialize_view(theta).decode("utf-8")
        self.assertIn("claim.T-001", theta_encoded)
        self.assertIn("obligation.B0", theta_encoded)
        self.assertIn("obligation.B1", theta_encoded)

    def test_refutations_copy_scope_and_never_infer_applicability(self) -> None:
        view = build_refutation_view(self.snapshot)
        entries = {entry["id"]: entry for entry in view.payload["entries"]}
        canonical = {entry["id"]: entry for entry in self.state["counterexamples"]}
        for record_id in (
            "counterexample.CE-001",
            "counterexample.CE-003",
            "counterexample.CE-004",
            "counterexample.CE-006",
            "counterexample.CE-007",
            "counterexample.CE-008",
        ):
            self.assertEqual(entries[record_id]["exact_scope"], canonical[record_id].get("exact_scope"))
            self.assertEqual(entries[record_id]["does_not_exclude"], tuple(canonical[record_id].get("does_not_exclude", ())))
            self.assertEqual(entries[record_id]["applicability"]["status"], "unknown")
        self.assertEqual(view.payload["inferred_applicability_count"], 0)

    def test_parity_accounts_for_all_incumbent_families(self) -> None:
        parity = build_projection_bundle(self.snapshot).views["preservation_parity"].payload
        self.assertTrue(parity["zero_unexplained_loss"])
        self.assertEqual(parity["unexplained_rows"], ())
        self.assertEqual(
            dict(parity["source_family_counts"]),
            {
                "canonical_objects": 8,
                "obligations": 3,
                "dag_nodes": 6,
                "dag_edges": 5,
                "claims": 163,
                "counterexamples": 142,
                "sources": 98,
                "audit_receipts": 126,
            },
        )
        identities = {row["current_identity"] for row in parity["rows"]}
        for family in ("canonical_objects", "obligations", "claims", "counterexamples", "sources", "audit_receipts"):
            self.assertTrue({item["id"] for item in self.state[family]}.issubset(identities))
        self.assertTrue({item["id"] for item in self.state["dag"]["nodes"]}.issubset(identities))
        self.assertTrue({item["id"] for item in self.state["dag"]["edges"]}.issubset(identities))

    def test_views_are_deeply_immutable_and_repeat_deterministic(self) -> None:
        first = build_projection_bundle(self.snapshot)
        second = build_projection_bundle(self.snapshot)
        self.assertEqual(first.digest_sha256, second.digest_sha256)
        self.assertEqual(
            serialize_view(first.views["compact_current_view"]),
            serialize_view(second.views["compact_current_view"]),
        )
        with self.assertRaises(TypeError):
            first.views["compact_current_view"].payload["project"] = {}  # type: ignore[index]
        with self.assertRaises(TypeError):
            build_projection_bundle(first.views["compact_current_view"])  # type: ignore[arg-type]

    def test_compact_view_is_explicitly_not_a_public_proof_claim(self) -> None:
        compact = build_projection_bundle(self.snapshot).views["compact_current_view"]
        self.assertFalse(compact.payload["project"]["public_proof_claim_allowed"])
        self.assertIsNone(compact.payload["project"]["proof_progress_percentage"])
        self.assertEqual(compact.payload["strategy"]["canonical_effect"], "none")


if __name__ == "__main__":
    unittest.main()
