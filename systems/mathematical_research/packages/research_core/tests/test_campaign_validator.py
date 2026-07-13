from __future__ import annotations

import copy
import hashlib
import json
import sys
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.campaign_validator import (  # noqa: E402
    extract_campaign_control,
    validate_campaign,
    validate_campaign_file,
)


STATE_REPO_PATH = (
    "systems/mathematical_research/projects/riemann_hypothesis/research_state.json"
)
PROTOCOL_REPO_PATH = (
    "docs/systems/mathematical_research/Operations/Research_Protocol.md"
)
CAMPAIGN_REPO_PATH = (
    "docs/systems/mathematical_research/Operations/RH_Active_Research_Campaign.md"
)
STATE_PATH = REPO_ROOT / STATE_REPO_PATH
PROTOCOL_PATH = REPO_ROOT / PROTOCOL_REPO_PATH
CAMPAIGN_PATH = REPO_ROOT / CAMPAIGN_REPO_PATH


class CampaignValidatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.markdown = CAMPAIGN_PATH.read_text(encoding="utf-8")
        control, findings = extract_campaign_control(cls.markdown)
        if control is None:
            raise AssertionError([item.to_dict() for item in findings])
        cls.control = control
        cls.state_bytes = STATE_PATH.read_bytes()
        cls.state = json.loads(cls.state_bytes.decode("utf-8"))
        cls.state_sha256 = hashlib.sha256(cls.state_bytes).hexdigest()
        cls.protocol_sha256 = hashlib.sha256(PROTOCOL_PATH.read_bytes()).hexdigest()

    def errors(self, control: dict, markdown: str | None = None) -> list[str]:
        result = validate_campaign(
            control,
            self.state,
            state_sha256=self.state_sha256,
            protocol_sha256=self.protocol_sha256,
            markdown_text=markdown or self.markdown,
            expected_state_path=STATE_REPO_PATH,
            expected_protocol_path=PROTOCOL_REPO_PATH,
        )
        return [item.message for item in result.errors]

    def test_canonical_campaign_is_valid(self) -> None:
        result = validate_campaign_file(
            CAMPAIGN_PATH,
            STATE_PATH,
            PROTOCOL_PATH,
            state_repo_path=STATE_REPO_PATH,
            protocol_repo_path=PROTOCOL_REPO_PATH,
        )
        self.assertTrue(result.ok, [item.to_dict() for item in result.errors])
        self.assertEqual(result.counts["campaign_lanes"], 4)
        self.assertEqual(result.counts["campaign_revision"], 1)

    def test_target_gap_and_hash_drift_fail(self) -> None:
        control = copy.deepcopy(self.control)
        control["immediate_target_ref"] = "claim.C-23"
        control["first_dependency_gap_ref"] = "edge.not_real"
        control["baseline_state_sha256"] = "0" * 64
        messages = self.errors(control)
        self.assertTrue(any("canonical state value" in item for item in messages))
        self.assertTrue(any("canonical state bytes" in item for item in messages))

    def test_protocol_hash_drift_fails_while_frozen(self) -> None:
        control = copy.deepcopy(self.control)
        control["baseline_protocol_sha256"] = "0" * 64
        self.assertTrue(
            any("research protocol bytes" in item for item in self.errors(control))
        )

    def test_unresolved_reference_and_active_counterexample_closure_fail(self) -> None:
        control = copy.deepcopy(self.control)
        control["supporting_claim_refs"].append("claim.not_real")
        control["required_counterexample_refs"].remove("counterexample.CE-018")
        messages = self.errors(control)
        self.assertTrue(
            any("unresolved canonical reference" in item for item in messages)
        )
        self.assertTrue(
            any("every active canonical counterexample" in item for item in messages)
        )

    def test_control_fence_and_duplicate_json_key_fail(self) -> None:
        duplicate = """# RH Active Research Campaign
```campaign-control
{"kind": "one", "kind": "two"}
```
"""
        _, duplicate_findings = extract_campaign_control(duplicate)
        self.assertTrue(
            any("duplicate JSON key" in item.message for item in duplicate_findings)
        )
        _, missing_findings = extract_campaign_control(
            "# RH Active Research Campaign\n"
        )
        self.assertTrue(any("exactly one" in item.message for item in missing_findings))

    def test_required_heading_order_fails(self) -> None:
        markdown = (
            self.markdown.replace("## Campaign objective", "## TEMP HEADING", 1)
            .replace("## Frozen mathematical baseline", "## Campaign objective", 1)
            .replace("## TEMP HEADING", "## Frozen mathematical baseline", 1)
        )
        self.assertTrue(
            any("out of order" in item for item in self.errors(self.control, markdown))
        )

    def test_lane_path_escape_and_duplicate_method_fail(self) -> None:
        control = copy.deepcopy(self.control)
        control["lanes"][0]["output_path"] = "../escape.md"
        control["lanes"][1]["method_class"] = control["lanes"][0]["method_class"]
        messages = self.errors(control)
        self.assertTrue(
            any(
                "escape" in item or "beneath artifact_root" in item for item in messages
            )
        )
        self.assertTrue(
            any("method_class values must be unique" in item for item in messages)
        )

    def test_proof_authority_key_and_contract_mutation_fail(self) -> None:
        control = copy.deepcopy(self.control)
        control["claims"] = []
        control["outcome_classes"].remove("no_result_within_budget")
        control["discovery_card_fields"].remove("b1_effect")
        messages = self.errors(control)
        self.assertTrue(
            any("proof-state authority is forbidden" in item for item in messages)
        )
        self.assertTrue(any("outcome vocabulary" in item for item in messages))
        self.assertTrue(any("discovery-card contract" in item for item in messages))

    def test_search_failure_and_obstruction_semantics_are_fixed(self) -> None:
        control = copy.deepcopy(self.control)
        control["outcome_semantics"]["no_result_within_budget"] = "route_false"
        control["outcome_semantics"]["structural_obstruction"] = "search_failed"
        messages = self.errors(control)
        self.assertTrue(any("no mathematical inference" in item for item in messages))
        self.assertTrue(any("quantified no-go proof" in item for item in messages))

    def test_complete_is_not_a_persistent_campaign_status(self) -> None:
        control = copy.deepcopy(self.control)
        control["campaign_status"] = "complete"
        self.assertTrue(
            any("unsupported lifecycle" in item for item in self.errors(control))
        )

    def test_portfolio_heading_must_match_control_lane_title(self) -> None:
        lane_a = next(
            lane for lane in self.control["lanes"] if lane["lane_id"] == "lane.A"
        )
        expected_heading = f"### Lane A: {lane_a['title']}"
        markdown = self.markdown.replace(
            expected_heading,
            "### Lane A: Contradictory title",
            1,
        )
        self.assertTrue(
            any(
                "matching portfolio heading" in item
                for item in self.errors(self.control, markdown)
            )
        )


if __name__ == "__main__":
    unittest.main()
