from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.campaign_compatibility import (  # noqa: E402
    compare_campaign_observations,
    observe_campaign,
    observe_synthetic_campaign_control,
    replay_campaign_observation,
)
from research_core.canonical_snapshot import load_legacy_campaign_snapshot  # noqa: E402
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.research_model import deep_thaw  # noqa: E402


def leaf_count(value):
    if isinstance(value, dict):
        return sum(leaf_count(item) for item in value.values()) if value else 1
    if isinstance(value, (list, tuple)):
        return sum(leaf_count(item) for item in value) if value else 1
    return 1


class CampaignCompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        loaded = load_legacy_campaign_snapshot(REPO_ROOT)
        if not loaded.ok:
            raise AssertionError(loaded.failure)
        cls.snapshot = loaded.value

    def test_observation_is_complete_repeatable_and_source_immutable(self) -> None:
        before_control = canonical_json_bytes(self.snapshot.control)
        before_campaign = self.snapshot.campaign_path.read_bytes()
        first = observe_campaign(self.snapshot)
        second = replay_campaign_observation(self.snapshot)
        self.assertTrue(first.ok, first.failure)
        self.assertEqual(first.value.digest_sha256, second.value.digest_sha256)
        self.assertEqual(len(first.value.field_mappings), leaf_count(dict(self.snapshot.control)))
        self.assertEqual(first.metrics["unmapped_leaf_count"], 0)
        self.assertEqual(canonical_json_bytes(self.snapshot.control), before_control)
        self.assertEqual(self.snapshot.campaign_path.read_bytes(), before_campaign)

    def test_shadow_is_explicitly_inert_and_never_infers_a_branch(self) -> None:
        observation = observe_campaign(self.snapshot).value
        shadow = observation.shadow_mission
        self.assertFalse(shadow["effective"])
        self.assertFalse(shadow["launch_allowed"])
        self.assertFalse(shadow["mutation_allowed"])
        self.assertFalse(shadow["branch_inference"])
        self.assertEqual(tuple(shadow["branch_refs"]), ())
        self.assertIsNone(shadow["authorization_ref"])
        self.assertEqual(shadow["coordination_owner"], "campaign_v4")

    def test_divergence_is_exact_and_proof_neutral(self) -> None:
        base_control = deep_thaw(self.snapshot.control)
        left_result = observe_synthetic_campaign_control(
            base_control,
            source_class="synthetic_fixture",
            campaign_sha256=self.snapshot.campaign_sha256,
            protocol_sha256=self.snapshot.protocol_sha256,
            canonical_state_sha256=self.snapshot.canonical_snapshot.raw_sha256,
        )
        self.assertTrue(left_result.ok, left_result.failure)
        left = left_result.value
        changed_control = copy.deepcopy(base_control)
        changed_control["idle_reason"] = f"{changed_control['idle_reason']} changed"
        right_result = observe_synthetic_campaign_control(
            changed_control,
            source_class="synthetic_fixture",
            campaign_sha256=self.snapshot.campaign_sha256,
            protocol_sha256=self.snapshot.protocol_sha256,
            canonical_state_sha256=self.snapshot.canonical_snapshot.raw_sha256,
        )
        self.assertTrue(right_result.ok, right_result.failure)
        divergence = compare_campaign_observations(left, right_result.value)
        self.assertFalse(divergence.equal)
        self.assertEqual(divergence.changed_pointers, ("/idle_reason",))
        self.assertEqual(left.to_mapping()["mathematical_effect"], "none")

    def test_source_binding_divergence_is_visible(self) -> None:
        control = deep_thaw(self.snapshot.control)
        left = observe_synthetic_campaign_control(
            control,
            source_class="synthetic_fixture",
            campaign_sha256="1" * 64,
            protocol_sha256="2" * 64,
            canonical_state_sha256="3" * 64,
        ).value
        right = observe_synthetic_campaign_control(
            control,
            source_class="synthetic_fixture",
            campaign_sha256="4" * 64,
            protocol_sha256="2" * 64,
            canonical_state_sha256="3" * 64,
        ).value
        divergence = compare_campaign_observations(left, right)
        self.assertEqual(
            divergence.changed_pointers,
            ("/source_binding/campaign_sha256",),
        )

    def test_raw_live_campaign_observation_is_rejected(self) -> None:
        result = observe_synthetic_campaign_control(
            deep_thaw(self.snapshot.control),
            source_class="live_canonical",
            campaign_sha256=self.snapshot.campaign_sha256,
            protocol_sha256=self.snapshot.protocol_sha256,
            canonical_state_sha256=self.snapshot.canonical_snapshot.raw_sha256,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "campaign_compatibility_authority")

    def test_non_v4_or_unknown_status_is_rejected(self) -> None:
        control = copy.deepcopy(dict(self.snapshot.control))
        control["campaign_schema_version"] = 3
        result = observe_synthetic_campaign_control(
            control,
            source_class="synthetic_fixture",
            campaign_sha256="1" * 64,
            protocol_sha256="2" * 64,
            canonical_state_sha256="3" * 64,
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "campaign_compatibility_invalid")


if __name__ == "__main__":
    unittest.main()
