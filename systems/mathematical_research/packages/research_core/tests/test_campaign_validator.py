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
from research_core.campaign_contract import (  # noqa: E402
    EXPECTED_CARD_FIELDS,
    EXPECTED_CHEAP_GATES,
    EXPECTED_CLOSEOUT_GATE,
    EXPECTED_EVIDENCE_GRADES,
    EXPECTED_OUTCOME_CLASSES,
    EXPECTED_REVIEW_ROLES,
    EXPECTED_ROUTE_DISPOSITION_CONTRACT,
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


def _synthetic_active_control(
    state: dict, *, state_sha256: str, protocol_sha256: str
) -> dict:
    """Build a deterministic active-v4 packet for adversarial contract tests."""

    supporting = [
        "claim.C-01",
        "claim.C-22",
        "claim.C-24",
        "claim.C-27",
        "claim.C-31",
    ]
    active_counterexamples = sorted(
        item["id"]
        for item in state["counterexamples"]
        if item.get("status") == "active"
    )
    transfer_roles = {
        "claim.C-01": "mandatory_input",
        "claim.C-22": "mandatory_input",
        "claim.C-24": "suggestive_only",
        "claim.C-27": "not_applicable_to_branch",
        "claim.C-31": "mandatory_input",
    }
    transfer_audit = [
        {
            "ref": ref,
            "role": transfer_roles[ref],
            "basis": f"Synthetic active-v4 transfer basis for {ref}.",
        }
        for ref in supporting
    ]
    transfer_audit.extend(
        {
            "ref": ref,
            "role": "mandatory_gate",
            "basis": f"Synthetic active-v4 gate basis for {ref}.",
        }
        for ref in active_counterexamples
    )
    artifact_root = "artifacts/mathematical_research/campaigns/RH-NATIVE-TEST/r001"
    mandatory_refs = ["claim.C-01", "claim.C-22", "claim.C-31"] + active_counterexamples

    def lane(
        lane_id: str,
        *,
        title: str,
        method_class: str,
        required_refs: list[str],
        suggestive_refs: list[str],
    ) -> dict:
        lane_suffix = lane_id.rsplit(".", 1)[-1]
        return {
            "lane_id": lane_id,
            "lane_kind": "synthetic_contract_test",
            "title": title,
            "method_class": method_class,
            "worker_role": "Exercise one bounded validator lane.",
            "research_question": "Does the synthetic packet obey the active contract?",
            "non_overlap_boundary": "Use only this synthetic validator lane.",
            "novelty_requirement": "Return an exact contract discriminator.",
            "smallest_discriminator": "Run the semantic validator.",
            "non_goals": ["Do not promote mathematical truth."],
            "valuable_failure_outputs": ["One exact validator finding."],
            "stop_conditions": ["Stop after the bounded contract check."],
            "work_budget": "One deterministic validator pass.",
            "output_path": f"{artifact_root}/lane-{lane_suffix.lower()}/card.md",
            "required_input_refs": required_refs,
            "suggestive_input_refs": suggestive_refs,
            "prediction_role": None,
        }

    return {
        "campaign_schema_version": 4,
        "kind": "mathematical_research_campaign_slot",
        "campaign_id": "RH-NATIVE-TEST",
        "campaign_revision": 1,
        "campaign_status": "draft",
        "campaign_wave": "synthetic_active_contract",
        "research_posture": "discovery",
        "construction_program": None,
        "project_ref": state["project"]["id"],
        "canonical_state_path": STATE_REPO_PATH,
        "baseline_state_sha256": state_sha256,
        "baseline_protocol_sha256": protocol_sha256,
        "baseline_state_commit": None,
        "first_dependency_gap_ref": state["dag"]["first_dependency_gap"],
        "immediate_target_ref": state["dag"]["immediate_target"],
        "required_obligation_refs": ["obligation.B0", "obligation.B1"],
        "supporting_claim_refs": supporting,
        "required_counterexample_refs": active_counterexamples,
        "protocol_path": PROTOCOL_REPO_PATH,
        "status_path": "docs/systems/mathematical_research/Status.md",
        "prohibited_inputs": list(state["status_model"]["prohibited_inputs"]),
        "allowed_inputs": ["Synthetic audited canonical inputs."],
        "artifact_root": artifact_root,
        "worker_write_scope": "artifact_only",
        "promotion_authority": "serial_coordinator_only_after_independent_audit",
        "coordinator_lane_id": "lane.A",
        "outcome_classes": sorted(EXPECTED_OUTCOME_CLASSES),
        "evidence_grades": sorted(EXPECTED_EVIDENCE_GRADES),
        "outcome_semantics": {
            "candidate_survives_initial_gates": "review_required_not_proved",
            "structural_obstruction": "general_proof_for_predefined_mechanism_class_required",
            "no_result_within_budget": "no_mathematical_inference",
        },
        "cheap_gate_ids": sorted(EXPECTED_CHEAP_GATES),
        "aggressive_review_trigger": "candidate_survives_initial_gates",
        "required_review_roles": sorted(EXPECTED_REVIEW_ROLES),
        "research_card_fields": sorted(EXPECTED_CARD_FIELDS),
        "research_context": {
            "branch_id": "branch.synthetic_campaign_validator",
            "branch_scope": "Synthetic exact active-v4 validator branch.",
            "transfer_audit": transfer_audit,
            "prospective_predictions": [],
            "no_prediction_reason": "The synthetic contract test has no mathematical prediction.",
            "closeout_gate": dict(EXPECTED_CLOSEOUT_GATE),
            "route_disposition_contract": copy.deepcopy(
                EXPECTED_ROUTE_DISPOSITION_CONTRACT
            ),
        },
        "lanes": [
            lane(
                "lane.A",
                title="Synthetic coordinator",
                method_class="synthetic_coordinator",
                required_refs=mandatory_refs,
                suggestive_refs=[],
            ),
            lane(
                "lane.B",
                title="Synthetic sidecar",
                method_class="synthetic_sidecar",
                required_refs=[],
                suggestive_refs=["claim.C-24"],
            ),
        ],
    }


def _synthetic_active_markdown(control: dict) -> str:
    """Render the heading contract around a synthetic active-v4 control."""

    lines = [
        "# RH Active Research Campaign",
        "",
        "## Authority and relationships",
        "",
        "Synthetic validator fixture.",
        "",
        "## Campaign control",
        "",
        "```campaign-control",
        json.dumps(control, indent=2),
        "```",
        "",
        "## Campaign objective",
        "",
        "Synthetic active-contract validation only.",
        "",
        "## Frozen mathematical baseline",
        "",
        "Synthetic baseline.",
        "",
        "## Permanent guardrails",
        "",
        "Synthetic guardrails.",
        "",
        "## Research posture",
        "",
        "Discovery.",
        "",
        "## Research portfolio",
        "",
    ]
    for lane in control["lanes"]:
        label = lane["lane_id"].rsplit(".", 1)[-1]
        lines.extend(
            [
                f"### Lane {label}: {lane['title']}",
                "",
                "#### Assignment",
                "",
                "Synthetic assignment.",
                "",
                "#### Non-goals",
                "",
                "Synthetic non-goal.",
                "",
                "#### Valuable failure output",
                "",
                "Synthetic finding.",
                "",
                "#### Stop conditions",
                "",
                "Stop after validation.",
                "",
            ]
        )
    lines.extend(
        [
            "## Worker contract",
            "",
            "Synthetic worker contract.",
            "",
            "## Required research card",
            "",
            "Synthetic card contract.",
            "",
            "## Cheap initial gates",
            "",
            "Synthetic gates.",
            "",
            "## Aggressive review trigger",
            "",
            "Synthetic trigger.",
            "",
            "## Serial synthesis and promotion",
            "",
            "Synthetic synthesis boundary.",
            "",
            "## Completion and revision rules",
            "",
            "Synthetic completion boundary.",
            "",
        ]
    )
    return "\n".join(lines)


def _synthetic_idle_control(state: dict) -> dict:
    """Build a deterministic idle-v4 slot independent of canonical lifecycle."""

    return {
        "campaign_schema_version": 4,
        "kind": "mathematical_research_campaign_slot",
        "campaign_status": "idle",
        "project_ref": state["project"]["id"],
        "canonical_state_path": STATE_REPO_PATH,
        "protocol_path": PROTOCOL_REPO_PATH,
        "status_path": "docs/systems/mathematical_research/Status.md",
        "first_dependency_gap_ref": state["dag"]["first_dependency_gap"],
        "immediate_target_ref": state["dag"]["immediate_target"],
        "idle_reason": "Synthetic idle-v4 validator fixture.",
        "activation_rule": "Activate only through a valid active-v4 packet.",
    }


def _synthetic_idle_markdown(control: dict) -> str:
    """Render the heading contract around a synthetic idle-v4 control."""

    return "\n".join(
        [
            "# RH Active Research Campaign",
            "",
            "## Authority and relationships",
            "",
            "Synthetic idle validator fixture.",
            "",
            "## Campaign slot control",
            "",
            "```campaign-control",
            json.dumps(control, indent=2),
            "```",
            "",
            "## Idle boundary",
            "",
            "Synthetic idle boundary.",
            "",
        ]
    )


class CampaignValidatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.canonical_markdown = CAMPAIGN_PATH.read_text(encoding="utf-8")
        canonical_control, findings = extract_campaign_control(
            cls.canonical_markdown
        )
        if canonical_control is None:
            raise AssertionError([item.to_dict() for item in findings])
        cls.canonical_control = canonical_control
        cls.state_bytes = STATE_PATH.read_bytes()
        cls.state = json.loads(cls.state_bytes.decode("utf-8"))
        cls.state_sha256 = hashlib.sha256(cls.state_bytes).hexdigest()
        cls.protocol_sha256 = hashlib.sha256(PROTOCOL_PATH.read_bytes()).hexdigest()
        cls.idle_control = _synthetic_idle_control(cls.state)
        cls.idle_markdown = _synthetic_idle_markdown(cls.idle_control)
        cls.control = _synthetic_active_control(
            cls.state,
            state_sha256=cls.state_sha256,
            protocol_sha256=cls.protocol_sha256,
        )
        cls.markdown = _synthetic_active_markdown(cls.control)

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

    def idle_errors(self, control: dict, markdown: str | None = None) -> list[str]:
        result = validate_campaign(
            control,
            self.state,
            state_sha256=self.state_sha256,
            protocol_sha256=self.protocol_sha256,
            markdown_text=markdown or self.idle_markdown,
            expected_state_path=STATE_REPO_PATH,
            expected_protocol_path=PROTOCOL_REPO_PATH,
        )
        return [item.message for item in result.errors]

    def control_with_prediction(self) -> dict:
        """Return a valid synthetic prediction variant for mutation tests."""

        control = copy.deepcopy(self.control)
        prediction_id = (
            f"prediction.{control['campaign_id']}.synthetic_total_variation"
        )
        control["research_context"]["prospective_predictions"] = [
            {
                "prediction_id": prediction_id,
                "derived_from_refs": ["claim.C-31"],
                "statement": "The unique C-31 solution has finite total variation.",
                "discriminator": (
                    "Prove finite total variation or prove its exact negation for "
                    "the unique C-31 solution."
                ),
                "confirming_outcome": "finite total variation is proved",
                "disconfirming_outcome": "infinite total variation is proved",
                "inconclusive_outcome": "no_mathematical_inference",
            }
        ]
        control["research_context"]["no_prediction_reason"] = None
        for index, lane in enumerate(control["lanes"]):
            lane["prediction_role"] = {
                "prediction_ref": prediction_id,
                "test_role": (
                    "primary_discriminator" if index == 0 else "context_only"
                ),
                "basis": "synthetic validator-test assignment",
            }
        return control

    def control_with_construction_program(self) -> dict:
        """Return a structurally valid finite construction-ladder variant."""

        control = copy.deepcopy(self.control)
        mandatory_inputs = {
            item["ref"]
            for item in control["research_context"]["transfer_audit"]
            if item["role"] == "mandatory_input"
        }
        anchor = next(
            item
            for item in self.state["claims"]
            if item["id"] in control["supporting_claim_refs"]
            and item["id"] in mandatory_inputs
            and item.get("status") == "active"
            and item.get("audit_verdict")
            in {"verified", "verified_with_conditions"}
            and item.get("rh_chain_status") == "usable"
        )
        receipt = self.state["audit_receipts"][0]
        control["research_posture"] = "construction"
        control["construction_program"] = {
            "conditional_architecture": (
                "Compose a verified anchor with one current conditional lemma."
            ),
            "target_ref": control["immediate_target_ref"],
            "composition_derivation": (
                "The current lemma would attach to the verified anchor by the "
                "campaign's stated conditional architecture."
            ),
            "noncircularity_basis": (
                "Only canonical source-side claims and audited receipts are inputs."
            ),
            "verified_anchor_refs": [anchor["id"]],
            "entry_audit_refs": [receipt["id"]],
            "lemma_ladder": [
                {
                    "lemma_id": "lemma.synthetic.anchor",
                    "statement": "The selected canonical anchor is available.",
                    "status": "verified",
                    "depends_on": [],
                    "not_target_equivalent_basis": (
                        "This records only a previously audited proper input."
                    ),
                    "discriminator": "Resolve the canonical anchor reference.",
                    "completion_evidence": [anchor["id"]],
                },
                {
                    "lemma_id": "lemma.synthetic.current",
                    "statement": "Prove the next proper conditional lemma.",
                    "status": "current",
                    "depends_on": ["lemma.synthetic.anchor"],
                    "not_target_equivalent_basis": (
                        "The lemma is a proper conditional component, not the target."
                    ),
                    "discriminator": "Prove or refute the stated component.",
                    "completion_evidence": [],
                },
            ],
            "current_milestone_id": "lemma.synthetic.current",
        }
        return control

    def test_canonical_campaign_slot_is_valid_for_its_current_lifecycle(self) -> None:
        result = validate_campaign_file(
            CAMPAIGN_PATH,
            STATE_PATH,
            PROTOCOL_PATH,
            state_repo_path=STATE_REPO_PATH,
            protocol_repo_path=PROTOCOL_REPO_PATH,
        )
        self.assertTrue(result.ok, [item.to_dict() for item in result.errors])
        is_idle = self.canonical_control["campaign_status"] == "idle"
        expected_active = 0 if is_idle else 1
        expected_lanes = 0 if is_idle else len(self.canonical_control["lanes"])
        expected_revision = (
            0 if is_idle else self.canonical_control["campaign_revision"]
        )
        expected_transfer = (
            0
            if is_idle
            else len(
                self.canonical_control["research_context"]["transfer_audit"]
            )
        )
        expected_predictions = (
            0
            if is_idle
            else len(
                self.canonical_control["research_context"][
                    "prospective_predictions"
                ]
            )
        )
        self.assertEqual(result.counts["active_campaigns"], expected_active)
        self.assertEqual(result.counts["campaign_lanes"], expected_lanes)
        self.assertEqual(result.counts["campaign_revision"], expected_revision)
        self.assertEqual(
            result.counts["campaign_transfer_entries"], expected_transfer
        )
        self.assertEqual(result.counts["campaign_predictions"], expected_predictions)

    def test_synthetic_active_campaign_is_valid(self) -> None:
        result = validate_campaign(
            self.control,
            self.state,
            state_sha256=self.state_sha256,
            protocol_sha256=self.protocol_sha256,
            markdown_text=self.markdown,
            expected_state_path=STATE_REPO_PATH,
            expected_protocol_path=PROTOCOL_REPO_PATH,
        )
        self.assertTrue(result.ok, [item.to_dict() for item in result.errors])
        self.assertEqual(result.counts["active_campaigns"], 1)
        self.assertEqual(result.counts["campaign_lanes"], 2)

    def test_idle_slot_rejects_stale_campaign_payload(self) -> None:
        control = copy.deepcopy(self.idle_control)
        control["campaign_id"] = "RH-NATIVE-STALE"
        control["lanes"] = []
        control["research_context"] = None
        messages = self.idle_errors(control)
        self.assertGreaterEqual(
            sum(
                "forbidden while the campaign slot is idle" in item
                for item in messages
            ),
            3,
        )

    def test_idle_slot_requires_reason_and_activation_rule(self) -> None:
        control = copy.deepcopy(self.idle_control)
        control["idle_reason"] = ""
        control["activation_rule"] = ""
        messages = self.idle_errors(control)
        self.assertGreaterEqual(
            sum("non-empty string" in item for item in messages),
            2,
        )

    def test_idle_slot_rejects_stale_active_headings_and_lane_prose(self) -> None:
        markdown = self.idle_markdown + (
            "\n## Research portfolio\n\n### Lane A: Stale worker lane\n"
        )
        messages = self.idle_errors(self.idle_control, markdown)
        self.assertTrue(
            any(
                "active-campaign heading is forbidden while idle" in item
                for item in messages
            )
        )
        self.assertTrue(
            any(
                "lane heading is forbidden while idle" in item
                for item in messages
            )
        )

    def test_active_slot_rejects_idle_only_headings(self) -> None:
        markdown = self.markdown + "\n## Idle boundary\n"
        self.assertTrue(
            any(
                "idle-only heading is forbidden while active" in item
                for item in self.errors(self.control, markdown)
            )
        )

    def test_idle_slot_remains_bound_to_live_target_and_gap(self) -> None:
        control = copy.deepcopy(self.idle_control)
        control["immediate_target_ref"] = "claim.C-23"
        control["first_dependency_gap_ref"] = "edge.not_real"
        messages = self.idle_errors(control)
        self.assertGreaterEqual(
            sum("canonical state value" in item for item in messages),
            2,
        )

    def test_schema_v4_and_research_context_shape_are_fixed(self) -> None:
        control = copy.deepcopy(self.control)
        control["campaign_schema_version"] = 1
        control["research_context"]["branch_id"] = "branch.RH-NATIVE-004.bad"
        del control["research_context"]["branch_scope"]
        control["research_context"]["parallel_ledger"] = []
        messages = self.errors(control)
        self.assertTrue(any("must equal 4" in item for item in messages))
        self.assertTrue(any("stable semantic id" in item for item in messages))
        self.assertTrue(any("missing required key: branch_scope" in item for item in messages))
        self.assertTrue(any("unknown key" in item for item in messages))

    def test_transfer_audit_requires_exact_unique_coverage_and_basis(self) -> None:
        control = copy.deepcopy(self.control)
        transfer = control["research_context"]["transfer_audit"]
        removed = transfer.pop(0)
        transfer.append(copy.deepcopy(transfer[0]))
        transfer[0]["basis"] = ""
        messages = self.errors(control)
        self.assertTrue(any(removed["ref"] in item for item in messages))
        self.assertTrue(any("classified exactly once" in item for item in messages))
        self.assertTrue(any("non-empty string" in item for item in messages))

    def test_active_counterexample_cannot_be_positive_input_or_no_inference(self) -> None:
        for role in ("mandatory_input", "no_inference"):
            control = copy.deepcopy(self.control)
            entry = next(
                item
                for item in control["research_context"]["transfer_audit"]
                if item["ref"] == "counterexample.CE-003"
            )
            entry["role"] = role
            self.assertTrue(
                any(
                    "active counterexample" in item
                    for item in self.errors(control)
                )
            )

    def test_unproved_target_cannot_become_a_mandatory_claim_input(self) -> None:
        control = copy.deepcopy(self.control)
        replaced_ref = control["supporting_claim_refs"][0]
        control["supporting_claim_refs"].remove(replaced_ref)
        control["supporting_claim_refs"].append("claim.T-001")
        entry = next(
            item
            for item in control["research_context"]["transfer_audit"]
            if item["ref"] == replaced_ref
        )
        entry.update(
            {
                "ref": "claim.T-001",
                "role": "mandatory_input",
                "basis": "attempted target import",
            }
        )
        control["lanes"][0]["required_input_refs"].append("claim.T-001")
        self.assertTrue(
            any(
                "active, audited, usable canonical claim" in item
                for item in self.errors(control)
            )
        )

    def test_prediction_is_scoped_disconfirmable_and_has_neutral_third_case(self) -> None:
        control = self.control_with_prediction()
        prediction = control["research_context"]["prospective_predictions"][0]
        prediction["prediction_id"] = "prediction.other"
        prediction["derived_from_refs"] = ["claim.C-27"]
        prediction["disconfirming_outcome"] = (
            " " + prediction["confirming_outcome"] + " "
        )
        prediction["inconclusive_outcome"] = "route_false"
        control["research_context"]["no_prediction_reason"] = "also supplied"
        messages = self.errors(control)
        self.assertTrue(any("campaign-local semantic id" in item for item in messages))
        self.assertTrue(any("not an applicable transferred input" in item for item in messages))
        self.assertTrue(any("must differ" in item for item in messages))
        self.assertTrue(any("no_mathematical_inference" in item for item in messages))
        self.assertTrue(any("must be null" in item for item in messages))

    def test_prediction_id_requires_a_nonempty_semantic_suffix(self) -> None:
        campaign_id = self.control["campaign_id"]
        for suffix in ("", "bad id"):
            control = self.control_with_prediction()
            prediction = control["research_context"]["prospective_predictions"][0]
            prediction["prediction_id"] = f"prediction.{campaign_id}.{suffix}"
            for lane in control["lanes"]:
                lane["prediction_role"]["prediction_ref"] = prediction[
                    "prediction_id"
                ]
            self.assertTrue(
                any("campaign-local semantic id" in item for item in self.errors(control))
            )

    def test_prediction_confirming_and_disconfirming_outcomes_are_decisive(self) -> None:
        for field in ("confirming_outcome", "disconfirming_outcome"):
            control = self.control_with_prediction()
            prediction = control["research_context"]["prospective_predictions"][0]
            prediction[field] = " no_mathematical_inference "
            self.assertTrue(
                any(
                    "must be mathematically decisive" in item
                    for item in self.errors(control)
                )
            )

    def test_no_prediction_reason_and_lane_roles_form_an_xor(self) -> None:
        valid = copy.deepcopy(self.control)
        valid["research_context"]["prospective_predictions"] = []
        valid["research_context"]["no_prediction_reason"] = (
            "No genuinely prospective discriminator was available at draft time."
        )
        for lane in valid["lanes"]:
            lane["prediction_role"] = None
        self.assertEqual(self.errors(valid), [])

        invalid = copy.deepcopy(valid)
        invalid["research_context"]["no_prediction_reason"] = None
        invalid["lanes"][0]["prediction_role"] = {
            "prediction_ref": f"prediction.{self.control['campaign_id']}.missing",
            "test_role": "context_only",
            "basis": "invalid assignment",
        }
        messages = self.errors(invalid)
        self.assertTrue(any("must explain why" in item for item in messages))
        self.assertTrue(any("must be null" in item for item in messages))

    def test_lane_inputs_and_prediction_assignment_follow_transfer_roles(self) -> None:
        control = self.control_with_prediction()
        lane = control["lanes"][0]
        lane["required_input_refs"].append("claim.C-27")
        lane["suggestive_input_refs"].extend(["claim.C-27", "claim.C-24"])
        lane["prediction_role"]["prediction_ref"] = "prediction.not_real"
        lane["prediction_role"]["test_role"] = "vote"
        messages = self.errors(control)
        self.assertTrue(any("not a mandatory transfer item" in item for item in messages))
        self.assertTrue(any("not a suggestive-only transfer item" in item for item in messages))
        self.assertTrue(any("both required and suggestive" in item for item in messages))
        self.assertTrue(any("campaign prospective prediction" in item for item in messages))
        self.assertTrue(any("unsupported prediction test role" in item for item in messages))

    def test_mandatory_transfer_and_prediction_cannot_be_orphaned(self) -> None:
        control = self.control_with_prediction()
        for lane in control["lanes"]:
            if "claim.C-22" in lane["required_input_refs"]:
                lane["required_input_refs"].remove("claim.C-22")
            lane["prediction_role"] = None
        messages = self.errors(control)
        self.assertTrue(any("not assigned to any lane: claim.C-22" in item for item in messages))
        self.assertTrue(any("not assigned to any lane: prediction." in item for item in messages))

    def test_each_prediction_has_exactly_one_primary_discriminator(self) -> None:
        control = self.control_with_prediction()
        for lane in control["lanes"]:
            lane["prediction_role"]["test_role"] = "context_only"
        self.assertTrue(
            any(
                "exactly one primary discriminator" in item
                for item in self.errors(control)
            )
        )

        control["lanes"][0]["prediction_role"]["test_role"] = (
            "primary_discriminator"
        )
        control["lanes"][1]["prediction_role"]["test_role"] = (
            "primary_discriminator"
        )
        self.assertTrue(
            any(
                "exactly one primary discriminator" in item
                for item in self.errors(control)
            )
        )

    def test_closeout_gate_is_complete_and_no_result_stays_neutral(self) -> None:
        control = copy.deepcopy(self.control)
        del control["research_context"]["closeout_gate"]["exact_partial_result"]
        control["research_context"]["closeout_gate"][
            "no_result_within_budget"
        ] = "route_false"
        self.assertTrue(
            any(
                "outcome-to-route decision table" in item
                for item in self.errors(control)
            )
        )

    def test_invalid_derivation_and_no_result_cannot_authorize_exclusion(self) -> None:
        for outcome in ("invalid_or_circular", "no_result_within_budget"):
            control = copy.deepcopy(self.control)
            control["research_context"]["closeout_gate"][outcome] = (
                "exclude_route_as_false"
            )
            self.assertTrue(
                any(
                    "outcome-to-route decision table" in item
                    for item in self.errors(control)
                )
            )

    def test_route_disposition_contract_is_fixed_and_nonrefuting(self) -> None:
        mutations = (
            ("pause_requires_revival_trigger", False),
            ("invalid_or_circular_truth_effect", "scoped_exclusion"),
            ("duplicate_or_restatement_truth_effect", "scoped_exclusion"),
            ("no_result_truth_effect", "scoped_exclusion"),
        )
        for key, value in mutations:
            control = copy.deepcopy(self.control)
            control["research_context"]["route_disposition_contract"][key] = value
            self.assertTrue(
                any(
                    "non-refuting route-disposition contract" in item
                    for item in self.errors(control)
                )
            )

    def test_discovery_posture_rejects_a_construction_program(self) -> None:
        control = self.control_with_construction_program()
        program = control["construction_program"]
        control["research_posture"] = "discovery"
        control["construction_program"] = program
        self.assertTrue(
            any("must be null in discovery posture" in item for item in self.errors(control))
        )

    def test_construction_posture_requires_an_audited_finite_ladder(self) -> None:
        control = self.control_with_construction_program()
        self.assertEqual(self.errors(control), [])

        no_ladder = copy.deepcopy(control)
        no_ladder["construction_program"]["lemma_ladder"] = []
        self.assertTrue(
            any("non-empty finite lemma ladder" in item for item in self.errors(no_ladder))
        )

        no_verified_item = copy.deepcopy(control)
        no_verified_item["construction_program"]["lemma_ladder"][0]["status"] = (
            "planned"
        )
        self.assertTrue(
            any(
                "at least one audited verified ladder item" in item
                for item in self.errors(no_verified_item)
            )
        )

        forward_dependency = copy.deepcopy(control)
        forward_dependency["construction_program"]["lemma_ladder"][0][
            "depends_on"
        ] = ["lemma.synthetic.current"]
        self.assertTrue(
            any("earlier ladder items only" in item for item in self.errors(forward_dependency))
        )

    def test_construction_target_and_anchors_are_campaign_bound(self) -> None:
        control = self.control_with_construction_program()
        control["construction_program"]["target_ref"] = "claim.C-01"
        unselected = next(
            item
            for item in self.state["claims"]
            if item["id"] not in control["supporting_claim_refs"]
            and item.get("status") == "active"
            and item.get("audit_verdict")
            in {"verified", "verified_with_conditions"}
            and item.get("rh_chain_status") == "usable"
        )
        control["construction_program"]["verified_anchor_refs"] = [unselected["id"]]
        messages = self.errors(control)
        self.assertTrue(any("must equal the campaign immediate_target_ref" in item for item in messages))
        self.assertTrue(any("not selected in supporting_claim_refs" in item for item in messages))
        self.assertTrue(any("must be classified mandatory_input" in item for item in messages))

    def test_verified_ladder_item_requires_audited_mathematical_evidence(self) -> None:
        control = self.control_with_construction_program()
        control["construction_program"]["lemma_ladder"][0][
            "completion_evidence"
        ] = ["object.h"]
        self.assertTrue(
            any(
                "active audited mathematical result" in item
                for item in self.errors(control)
            )
        )

    def test_nested_research_verdict_is_forbidden(self) -> None:
        control = copy.deepcopy(self.control)
        control["research_context"]["verdict"] = "VERIFIED"
        self.assertTrue(
            any(
                "proof-state authority is forbidden" in item
                for item in self.errors(control)
            )
        )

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
        control["research_card_fields"].remove("knowledge_delta")
        messages = self.errors(control)
        self.assertTrue(
            any("proof-state authority is forbidden" in item for item in messages)
        )
        self.assertTrue(any("outcome vocabulary" in item for item in messages))
        self.assertTrue(any("research-card contract" in item for item in messages))

    def test_research_card_recommendations_require_scope_boundaries_and_revival(self) -> None:
        for field in (
            "recommended_exact_scope",
            "recommended_non_inferences",
            "recommended_revival_trigger",
        ):
            control = copy.deepcopy(self.control)
            control["research_card_fields"].remove(field)
            self.assertTrue(
                any(
                    "research-card contract" in item
                    for item in self.errors(control)
                ),
                field,
            )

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
        coordinator_lane = next(
            lane
            for lane in self.control["lanes"]
            if lane["lane_id"] == self.control["coordinator_lane_id"]
        )
        lane_label = coordinator_lane["lane_id"].split(".", 1)[1]
        expected_heading = f"### Lane {lane_label}: {coordinator_lane['title']}"
        markdown = self.markdown.replace(
            expected_heading,
            f"### Lane {lane_label}: Contradictory title",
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
