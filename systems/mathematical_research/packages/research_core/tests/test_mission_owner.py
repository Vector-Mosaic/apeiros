from __future__ import annotations

import sys
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.mission_owner import (  # noqa: E402
    MissionFenceReason,
    MissionOwnerError,
    direct_mission_astra_successor,
    direct_mission_fence_successor,
    direct_mission_reauthorization_successor,
    successor_mission_contract,
)
from research_core.research_model import deep_thaw  # noqa: E402


class MissionOwnerTests(unittest.TestCase):
    def test_contract_has_fixed_model_and_no_repository_research_ceiling(self) -> None:
        contract = deep_thaw(successor_mission_contract())

        self.assertEqual(contract["execution_policy"]["model"], "gpt-6-astra")
        self.assertEqual(contract["execution_policy"]["reasoning_effort"], "ultra")
        self.assertFalse(contract["execution_policy"]["model_fallback"])
        self.assertEqual(
            contract["execution_policy"]["baseline_capabilities"],
            ["rh_mission", "shell", "web_search", "native_delegation"],
        )
        serialized = repr(contract).lower()
        for forbidden in (
            "token_budget",
            "timeout_seconds",
            "max_attempts",
            "max_concurrent",
            "resource_ceiling",
        ):
            self.assertNotIn(forbidden, serialized)

    def test_selected_capabilities_are_exact_and_secretless(self) -> None:
        contract = successor_mission_contract(
            selected_capabilities={
                "local_roots": [
                    {
                        "kind": "skill",
                        "id": "proof-library",
                        "release_relative_path": "skills/proof-library",
                    }
                ],
                "mcp_servers": [
                    {"server_id": "arxiv", "enabled_tools": ["search", "read"]}
                ],
                "apps": [{"app_id": "wolfram", "enabled_tools": ["evaluate"]}],
                "browser": "isolated_ephemeral_unauthenticated",
            }
        )

        self.assertEqual(successor_mission_contract(contract), contract)
        self.assertTrue(contract["execution_policy"]["network"]["secretless"])
        self.assertFalse(
            contract["execution_policy"]["network"]["credential_inheritance"]
        )
        with self.assertRaises(MissionOwnerError):
            successor_mission_contract(
                selected_capabilities={
                    "local_roots": [],
                    "mcp_servers": [],
                    "apps": [],
                    "browser": "signed_in_personal_profile",
                }
            )

    def test_historical_contract_is_validated_without_rewriting_it(self) -> None:
        historical = deep_thaw(successor_mission_contract())
        historical["execution_policy"]["model"] = "gpt-5.6-sol"
        self.assertEqual(deep_thaw(successor_mission_contract(historical)), historical)
        for field, value in (
            ("model", "latest"),
            ("reasoning_effort", "high"),
            ("model_fallback", True),
            ("automatic_installation", True),
        ):
            with self.subTest(field=field):
                invalid = deep_thaw(historical)
                invalid["execution_policy"][field] = value
                with self.assertRaises(MissionOwnerError):
                    successor_mission_contract(invalid)

    def test_astra_successor_changes_only_model_and_control_revision(self) -> None:
        mission = {
            "mission_id": "mission.rh",
            "revision": 1,
            "project_id": "project.rh",
            "coordination_epoch": "epoch.rh",
            "authorization_id": "authorization.rh",
            "control_revision": 3,
            "lifecycle": "active",
            "fence_reason": None,
            "fenced_at": None,
            "autonomous": True,
            "effective": True,
            "strategy_ids": ["strategy.rh"],
            **deep_thaw(successor_mission_contract()),
        }
        mission["execution_policy"]["model"] = "gpt-5.6-sol"
        migrated = deep_thaw(direct_mission_astra_successor(mission))
        expected = deep_thaw(mission)
        expected["execution_policy"]["model"] = "gpt-6-astra"
        expected["control_revision"] += 1
        self.assertEqual(migrated, expected)
        self.assertEqual(mission["execution_policy"]["model"], "gpt-5.6-sol")
        with self.assertRaises(MissionOwnerError):
            direct_mission_astra_successor(migrated)
        with self.assertRaises(MissionOwnerError):
            direct_mission_astra_successor(
                direct_mission_fence_successor(mission, fenced_at="2026-09-04T12:00:00Z")
            )

    def test_fence_is_one_field_only_direct_successor(self) -> None:
        mission = {
            "mission_id": "mission.rh",
            "revision": 1,
            "project_id": "project.rh",
            "coordination_epoch": "epoch.rh",
            "authorization_id": "authorization.rh",
            "control_revision": 3,
            "lifecycle": "active",
            "fence_reason": None,
            "fenced_at": None,
            "autonomous": True,
            "effective": True,
            "strategy_ids": ["strategy.rh"],
            **deep_thaw(successor_mission_contract()),
        }

        fenced = deep_thaw(
            direct_mission_fence_successor(
                mission, fenced_at="2026-08-24T12:00:00+00:00"
            )
        )

        self.assertEqual(fenced["fence_reason"], MissionFenceReason.REVOKED.value)
        self.assertEqual(fenced["lifecycle"], "held")
        self.assertFalse(fenced["effective"])
        self.assertEqual(fenced["control_revision"], 4)
        self.assertEqual(fenced["purpose"], mission["purpose"])
        self.assertEqual(fenced["execution_policy"], mission["execution_policy"])

        historical = {**mission, "unresolved_decision_bundle_ceiling": 16}
        historical["execution_policy"] = {
            **historical["execution_policy"], "model": "gpt-5.6-sol"
        }
        historical_fence = direct_mission_fence_successor(
            historical, fenced_at="2026-08-24T12:00:00+00:00"
        )
        reauthorized = direct_mission_reauthorization_successor(historical_fence)
        migrated = direct_mission_astra_successor(reauthorized)
        for successor in (historical_fence, reauthorized, migrated):
            self.assertEqual(successor["unresolved_decision_bundle_ceiling"], 16)
            self.assertNotIn("unresolved_decision_bundle_ceiling", successor["execution_policy"])
            self.assertNotIn("unresolved_decision_bundle_ceiling", successor["purpose"])
        self.assertEqual(historical["execution_policy"]["model"], "gpt-5.6-sol")

        for derive, source in (
            (lambda value: direct_mission_fence_successor(value, fenced_at="2026-08-24T12:00:00Z"), historical),
            (direct_mission_reauthorization_successor, historical_fence),
            (direct_mission_astra_successor, reauthorized),
        ):
            with self.subTest(derive=derive.__name__), self.assertRaises(MissionOwnerError):
                derive({**source, "unrecognized_history": 16})


if __name__ == "__main__":
    unittest.main()
