from __future__ import annotations

import copy
import sys
import unittest
from dataclasses import replace
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.campaign_compatibility import (  # noqa: E402
    CARD11_CAMPAIGN_COMPATIBILITY_VERSION,
    compare_campaign_observations,
    observe_campaign,
    observe_card11_campaign,
)
from research_core.canonical_snapshot import load_legacy_campaign_snapshot  # noqa: E402
from research_core.json_support import canonical_json_bytes  # noqa: E402


COMMIT = "1" * 40
CLOSURE_SHA256 = "2" * 64


class Card11CampaignCompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        loaded = load_legacy_campaign_snapshot(REPO_ROOT)
        if not loaded.ok or loaded.value is None:
            raise AssertionError(loaded.failure)
        cls.snapshot = loaded.value

    def observe(self, **overrides):
        arguments = {
            "pushed_commit": COMMIT,
            "source_blob_sha256": self.snapshot.campaign_sha256,
            "administrative_evidence_ref": "evidence.card11.campaign@1",
            "administrative_closure_ref": "closure.card11.campaign",
            "administrative_closure_sha256": CLOSURE_SHA256,
        }
        arguments.update(overrides)
        return observe_card11_campaign(self.snapshot, **arguments)

    def test_v1_mapping_and_leaf_shape_remain_unchanged(self) -> None:
        observation = observe_campaign(self.snapshot).value
        self.assertEqual(observation.compatibility_version, 1)
        self.assertNotIn("card11_binding", observation.to_mapping())
        self.assertNotIn("canonical_effect", observation.to_mapping())
        self.assertNotIn("coordination_effect", observation.to_mapping())
        self.assertTrue(
            all("disposition" not in item.to_mapping() for item in observation.field_mappings)
        )

    def test_v2_binds_exact_sources_and_disposes_every_leaf(self) -> None:
        before_control = canonical_json_bytes(self.snapshot.control)
        before_campaign = self.snapshot.campaign_path.read_bytes()
        first = self.observe()
        second = self.observe()

        self.assertTrue(first.ok, first.failure)
        self.assertEqual(first.value.digest_sha256, second.value.digest_sha256)
        observation = first.value
        self.assertEqual(
            observation.compatibility_version,
            CARD11_CAMPAIGN_COMPATIBILITY_VERSION,
        )
        binding = observation.card11_binding
        self.assertEqual(binding["campaign_source_path"], self.snapshot.authority_vector.campaign_path)
        self.assertEqual(binding["protocol_source_path"], self.snapshot.authority_vector.protocol_path)
        self.assertEqual(binding["pushed_commit"], COMMIT)
        self.assertEqual(binding["campaign_schema_version"], 4)
        self.assertEqual(binding["campaign_status"], "idle")
        self.assertEqual(binding["source_blob_sha256"], self.snapshot.campaign_sha256)
        self.assertEqual(binding["canonical_project_ref"], binding["campaign_project_ref"])
        self.assertEqual(first.metrics["undisposed_leaf_count"], 0)
        self.assertEqual(
            len({item.source_pointer for item in observation.field_mappings}),
            len(observation.field_mappings),
        )
        self.assertTrue(
            all(
                item.disposition
                in {"projected", "reference_only", "inapplicable_idle"}
                for item in observation.field_mappings
            )
        )
        self.assertEqual(
            next(
                item.disposition
                for item in observation.field_mappings
                if item.source_pointer == "/immediate_target_ref"
            ),
            "reference_only",
        )
        mapping = observation.to_mapping()
        self.assertEqual(mapping["canonical_effect"], "none")
        self.assertEqual(mapping["coordination_effect"], "none")
        self.assertEqual(mapping["mathematical_effect"], "none")
        self.assertFalse(observation.shadow_mission["effective"])
        self.assertEqual(canonical_json_bytes(self.snapshot.control), before_control)
        self.assertEqual(self.snapshot.campaign_path.read_bytes(), before_campaign)

    def test_v2_rejects_misbound_commit_blob_and_closure(self) -> None:
        cases = (
            {"pushed_commit": "short"},
            {"source_blob_sha256": "3" * 64},
            {"administrative_closure_sha256": "bad"},
            {"administrative_evidence_ref": "not a typed ref"},
        )
        for override in cases:
            with self.subTest(override=override):
                result = self.observe(**override)
                self.assertFalse(result.ok)
                self.assertEqual(result.failure.code, "campaign_compatibility_invalid")

    def test_v2_binding_divergence_is_not_hidden(self) -> None:
        left = self.observe().value
        right = self.observe(
            administrative_closure_ref="closure.card11.campaign.second"
        ).value
        divergence = compare_campaign_observations(left, right)
        self.assertFalse(divergence.equal)
        self.assertIn(
            "/source_binding/card11_binding/administrative_closure_ref",
            divergence.changed_pointers,
        )

    def test_card11_observation_does_not_accept_a_mutated_project_reference(self) -> None:
        original = self.snapshot.control
        with self.assertRaises(TypeError):
            original["project_ref"] = "project.other"
        copied = copy.deepcopy(dict(original))
        copied["project_ref"] = "project.other"
        result = observe_card11_campaign(
            replace(self.snapshot, control=copied),
            pushed_commit=COMMIT,
            source_blob_sha256=self.snapshot.campaign_sha256,
            administrative_evidence_ref="evidence.card11.campaign@1",
            administrative_closure_ref="closure.card11.campaign",
            administrative_closure_sha256=CLOSURE_SHA256,
        )
        self.assertFalse(result.ok)
        self.assertIn("project references differ", result.failure.message)


if __name__ == "__main__":
    unittest.main()
