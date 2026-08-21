from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.mission_model import validate_mission_bundle  # noqa: E402


CONTRACT_ROOT = ROOT / "systems" / "mathematical_research" / "contracts"
RUNTIME_PATH = CONTRACT_ROOT / "rh_autonomous_mission_runtime.v1.json"
RUNTIME_SCHEMA_PATH = (
    CONTRACT_ROOT / "schemas" / "rh_autonomous_mission_runtime.v1.schema.json"
)
SEED_PATH = CONTRACT_ROOT / "rh_autonomous_mission_seed.v1.json"


class RhAutonomousMissionRuntimeContractTests(unittest.TestCase):
    def test_runtime_contract_is_closed_to_objective_and_operational_limits(self) -> None:
        runtime = json.loads(RUNTIME_PATH.read_text(encoding="utf-8"))
        schema = json.loads(RUNTIME_SCHEMA_PATH.read_text(encoding="utf-8"))
        Draft202012Validator(schema).validate(runtime)

        self.assertEqual(runtime["project_id"], "project.riemann_hypothesis")
        self.assertEqual(runtime["runtime_settings"], {"poll_interval_ms": 2000})
        self.assertNotIn("resource_limits", runtime)
        self.assertIn("Advance the Riemann Hypothesis frontier", runtime["objective"])

    def test_owner_seed_is_one_active_valid_mission_with_a_productive_frontier(self) -> None:
        seed = json.loads(SEED_PATH.read_text(encoding="utf-8"))
        validated = validate_mission_bundle(seed)
        self.assertTrue(validated.ok, validated.failure)
        bundle = validated.value
        assert bundle is not None

        self.assertEqual(bundle.document["project_id"], "project.riemann_hypothesis")
        self.assertEqual(len(bundle.document["missions"]), 1)
        mission = bundle.document["missions"][0]
        self.assertEqual(mission["mission_id"], "mission.example.rh.fixture6")
        self.assertEqual(mission["lifecycle"], "active")
        self.assertTrue(mission["effective"])
        self.assertTrue(mission["autonomous"])
        self.assertNotIn("unresolved_decision_bundle_ceiling", mission)
        self.assertEqual(bundle.document["contexts"], ())
        self.assertEqual(bundle.document["sessions"], ())
        self.assertEqual(bundle.document["candidates"], ())
        self.assertEqual(bundle.document["reservations"], ())
        strategy = bundle.document["strategies"][0]
        self.assertEqual(
            strategy["decision_capsule"]["selected_ready_unit"]["unit_kind"],
            "source_work",
        )
        self.assertEqual(
            bundle.document["authorizations"][0]["authority_source_ref"],
            "owner.authorization.research operator.rh.autonomous.20260819",
        )
        for authorization in bundle.document["authorizations"]:
            self.assertEqual(authorization["resource_ceilings"], {})
            self.assertIsNone(authorization["expires_at"])
            self.assertEqual(
                authorization["allowed_network_scopes"], ("public_internet",)
            )


if __name__ == "__main__":
    unittest.main()
