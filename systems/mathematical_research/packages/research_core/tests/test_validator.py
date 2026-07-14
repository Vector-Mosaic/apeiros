from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.validator import validate_file, validate_state  # noqa: E402


STATE_PATH = (
    REPO_ROOT
    / "systems"
    / "mathematical_research"
    / "projects"
    / "riemann_hypothesis"
    / "research_state.json"
)


class ResearchStateValidatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.state = json.loads(STATE_PATH.read_text(encoding="utf-8"))

    def error_messages(self, state: dict) -> list[str]:
        return [item.message for item in validate_state(state).errors]

    def test_canonical_state_is_valid(self) -> None:
        result = validate_file(STATE_PATH)
        self.assertTrue(result.ok, [item.to_dict() for item in result.errors])
        self.assertEqual(result.counts["claims"], 30)
        self.assertEqual(result.counts["counterexamples"], 24)

    def test_both_hankel_obligations_are_permanent_gates(self) -> None:
        state = copy.deepcopy(self.state)
        state["obligations"] = [
            item for item in state["obligations"] if item["id"] != "obligation.B0"
        ]
        messages = self.error_messages(state)
        self.assertTrue(any("missing required obligation: obligation.B0" in item for item in messages))

    def test_immediate_target_must_imply_both_channels(self) -> None:
        state = copy.deepcopy(self.state)
        target = next(item for item in state["claims"] if item["id"] == "claim.T-001")
        target["implies"].remove("obligation.B0")
        messages = self.error_messages(state)
        self.assertTrue(any("both B0 and B1" in item for item in messages))

    def test_finite_or_numerical_claim_requires_all_order_exclusion(self) -> None:
        state = copy.deepcopy(self.state)
        claim = next(item for item in state["claims"] if item["id"] == "claim.C-17")
        claim["claim_type"] = "finite_certificate"
        messages = self.error_messages(state)
        self.assertTrue(any("all_order_exclusion" in item for item in messages))

    def test_blocking_verdict_cannot_propagate_in_rh_chain(self) -> None:
        state = copy.deepcopy(self.state)
        claim = next(item for item in state["claims"] if item["id"] == "claim.C-10")
        claim["rh_chain_status"] = "usable"
        messages = self.error_messages(state)
        self.assertTrue(any("blocking verdict" in item for item in messages))

    def test_prohibited_source_side_inputs_are_required(self) -> None:
        state = copy.deepcopy(self.state)
        state["status_model"]["prohibited_inputs"].remove("zeta_zero_expansion")
        messages = self.error_messages(state)
        self.assertTrue(any("source-side prohibitions" in item for item in messages))

    def test_counterexample_evidence_must_resolve(self) -> None:
        state = copy.deepcopy(self.state)
        state["counterexamples"][0]["evidence_refs"].append("receipt.missing")
        messages = self.error_messages(state)
        self.assertTrue(any("unresolved reference: receipt.missing" in item for item in messages))


if __name__ == "__main__":
    unittest.main()
