from __future__ import annotations

import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

from research_core.cognitive_execution_policy import (
    RH_CODEX_APP_SERVER_VERSION,
    RH_COGNITIVE_EXECUTION_POLICY_ID,
    RH_MODEL,
    RH_MODEL_PROVIDER,
    RH_NATIVE_MULTI_AGENT_VERSION,
    RH_PROVIDER_WIRE_REASONING_EFFORT,
    RH_SESSION_REASONING_EFFORT,
    load_rh_cognitive_execution_policy,
    require_rh_cognitive_execution,
    rh_cognitive_execution_policy_sha256,
)


ROOT = Path(__file__).resolve().parents[5]
POLICY_PATH = (
    ROOT
    / "systems"
    / "mathematical_research"
    / "contracts"
    / "rh_cognitive_execution_policy.v1.json"
)
SCHEMA_PATH = POLICY_PATH.parent / "schemas" / "rh_cognitive_execution_policy.v1.schema.json"


class RhCognitiveExecutionPolicyTests(unittest.TestCase):
    def test_contract_is_closed_valid_and_matches_exported_identity(self) -> None:
        policy = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        Draft202012Validator(schema).validate(policy)

        loaded_policy = load_rh_cognitive_execution_policy()
        loaded = json.loads(
            json.dumps(dict(loaded_policy), separators=(",", ":"), sort_keys=True)
        )
        self.assertEqual(loaded, policy)
        self.assertEqual(loaded["policy_id"], RH_COGNITIVE_EXECUTION_POLICY_ID)
        self.assertEqual(loaded["provider_id"], RH_MODEL_PROVIDER)
        self.assertEqual(loaded["model"], RH_MODEL)
        self.assertEqual(loaded["session_reasoning_effort"], RH_SESSION_REASONING_EFFORT)
        self.assertEqual(
            loaded["provider_wire_reasoning_effort"],
            RH_PROVIDER_WIRE_REASONING_EFFORT,
        )
        self.assertEqual(loaded["codex_app_server_version"], RH_CODEX_APP_SERVER_VERSION)
        self.assertEqual(loaded["native_multi_agent_version"], RH_NATIVE_MULTI_AGENT_VERSION)
        self.assertRegex(rh_cognitive_execution_policy_sha256(), r"^[0-9a-f]{64}$")
        with self.assertRaises(TypeError):
            loaded_policy["model"] = "gpt-5.6-terra"
        with self.assertRaises(AttributeError):
            loaded_policy["applies_to"].append("unattested_agent")

    def test_exact_sol_ultra_is_the_only_model_bearing_rh_execution(self) -> None:
        require_rh_cognitive_execution(
            provider_id="openai",
            model="gpt-5.6-sol",
            reasoning_effort="ultra",
        )
        for changed in (
            {"provider_id": "other"},
            {"model": "gpt-5.6-terra"},
            {"reasoning_effort": "high"},
            {"reasoning_effort": "max"},
        ):
            values = {
                "provider_id": "openai",
                "model": "gpt-5.6-sol",
                "reasoning_effort": "ultra",
                **changed,
            }
            with self.assertRaisesRegex(ValueError, "openai/gpt-5.6-sol/ultra"):
                require_rh_cognitive_execution(**values)


if __name__ == "__main__":
    unittest.main()
