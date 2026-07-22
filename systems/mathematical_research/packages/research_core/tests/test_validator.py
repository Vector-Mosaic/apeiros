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
        self.assertEqual(result.counts["claims"], 141)
        self.assertEqual(result.counts["counterexamples"], 128)
        self.assertEqual(result.counts["sources"], 88)
        self.assertEqual(result.counts["receipts"], 106)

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
        self.assertTrue(any("must declare exactly" in item for item in messages))

    def test_counterexample_evidence_must_resolve(self) -> None:
        state = copy.deepcopy(self.state)
        state["counterexamples"][0]["evidence_refs"].append("receipt.missing")
        messages = self.error_messages(state)
        self.assertTrue(any("unresolved reference: receipt.missing" in item for item in messages))

    def test_schema_v2_retires_the_ambiguous_failed_route_claim_type(self) -> None:
        state = copy.deepcopy(self.state)
        state["schema_version"] = 1
        state["status_model"]["claim_types"].append(
            "counterexample_failed_route"
        )
        state["status_model"]["claim_types"].remove(
            "scoped_method_counterexample"
        )
        messages = self.error_messages(state)
        self.assertTrue(any("must equal 2" in item for item in messages))
        self.assertTrue(any("must declare exactly" in item for item in messages))

    def test_status_model_owns_exact_process_vocabularies(self) -> None:
        cases = (
            ("audit_verdicts", "verified"),
            ("claim_types", "exact_identity"),
            ("dag_roles", "supporting"),
            ("lifecycle_statuses", "active"),
            ("rh_chain_statuses", "usable"),
            ("counterexample_record_kinds", "exact_counterexample"),
            ("route_effects", "exclude_within_scope"),
            ("route_decisions", "exclude"),
            ("receipt_kinds", "campaign_closeout"),
            ("prohibited_inputs", "riemann_hypothesis"),
        )
        for field, used_value in cases:
            state = copy.deepcopy(self.state)
            state["status_model"][field].remove(used_value)
            state["status_model"][field].append("invented_parallel_label")
            messages = self.error_messages(state)
            self.assertTrue(
                any("must declare exactly" in item for item in messages), field
            )

    def test_unknown_state_and_claim_authority_aliases_are_rejected(self) -> None:
        state = copy.deepcopy(self.state)
        state["parallel_truth"] = []
        state["claims"][0]["canonical_verdict"] = "verified"
        messages = self.error_messages(state)
        self.assertTrue(any("unknown key for Research State v2" in item for item in messages))

    def test_paused_claim_requires_a_revival_trigger(self) -> None:
        state = copy.deepcopy(self.state)
        claim = next(item for item in state["claims"] if item["status"] == "paused")
        claim["revival_trigger"] = ""
        self.assertTrue(
            any("must be a non-empty string" in item for item in self.error_messages(state))
        )

    def test_failed_derivation_cannot_make_a_claim_false(self) -> None:
        state = copy.deepcopy(self.state)
        claim = next(
            item
            for item in state["claims"]
            if item["audit_verdict"] in {"verified", "verified_with_conditions"}
        )
        claim["audit_verdict"] = "false"
        claim["derivation_or_pinpointed_gap"] = "The attempted derivation failed."
        messages = self.error_messages(state)
        self.assertTrue(
            any("proof-carrying refutation object" in item for item in messages)
        )

    def test_false_claim_refutation_requires_scope_evidence_and_boundary(self) -> None:
        state = copy.deepcopy(self.state)
        claim = next(
            item
            for item in state["claims"]
            if item["audit_verdict"] in {"verified", "verified_with_conditions"}
        )
        claim["audit_verdict"] = "false"
        claim["refutation"] = {
            "kind": "failed_search",
            "exact_statement": "",
            "exact_scope": "",
            "evidence_refs": [],
            "does_not_exclude": [],
        }
        messages = self.error_messages(state)
        self.assertTrue(any("exact_counterexample or proof_of_negation" in item for item in messages))
        self.assertTrue(any("must contain proof" in item for item in messages))
        self.assertTrue(any("non-inference boundary" in item for item in messages))

    def test_false_claim_refutation_rejects_direct_self_evidence(self) -> None:
        state = copy.deepcopy(self.state)
        claim = next(
            item
            for item in state["claims"]
            if item["audit_verdict"] in {"verified", "verified_with_conditions"}
        )
        claim["audit_verdict"] = "false"
        claim["refutation"] = {
            "kind": "proof_of_negation",
            "exact_statement": claim["statement"],
            "exact_scope": "The exact recorded statement.",
            "evidence_refs": [claim["id"]],
            "does_not_exclude": ["Any distinct proposition."],
        }
        self.assertTrue(
            any("cannot cite itself" in item for item in self.error_messages(state))
        )

    def test_counterexample_gate_requires_exact_scoped_proof_carrying_fields(self) -> None:
        state = copy.deepcopy(self.state)
        gate = next(item for item in state["counterexamples"] if item["status"] == "active")
        gate["record_kind"] = "historical_non_gate"
        gate["exact_scope"] = ""
        gate["basis"] = ""
        gate["route_effect"] = "no_inference"
        gate["does_not_exclude"] = []
        gate["evidence_refs"] = []
        gate.pop("revival_trigger", None)
        messages = self.error_messages(state)
        self.assertTrue(any("active gates must be exact counterexamples" in item for item in messages))
        self.assertTrue(any("active gates must exclude only" in item for item in messages))
        self.assertTrue(any("active gates require proof-carrying evidence" in item for item in messages))
        self.assertTrue(any("non-inference boundary" in item for item in messages))
        self.assertTrue(any("is required and must be null" in item for item in messages))

    def test_active_counterexample_rejects_self_or_nonproof_evidence(self) -> None:
        state = copy.deepcopy(self.state)
        gate = next(item for item in state["counterexamples"] if item["status"] == "active")
        gate["evidence_refs"] = [gate["id"], "object.h"]
        messages = self.error_messages(state)
        self.assertTrue(any("cannot cite itself" in item for item in messages))
        self.assertTrue(any("not proof-carrying" in item for item in messages))

    def test_active_counterexample_rejects_process_receipt_bootstrap(self) -> None:
        state = copy.deepcopy(self.state)
        gate = next(item for item in state["counterexamples"] if item["status"] == "active")
        gate["evidence_refs"] = [
            "receipt.process_semantics_hardening_2026_07_14"
        ]
        self.assertTrue(
            any("not proof-carrying" in item for item in self.error_messages(state))
        )

    def test_active_counterexample_rejects_raw_artifact_as_sole_anchor(self) -> None:
        state = copy.deepcopy(self.state)
        gate = next(item for item in state["counterexamples"] if item["status"] == "active")
        gate["evidence_refs"] = ["source.bundle_zip"]
        self.assertTrue(
            any(
                "independently audited mathematical evidence anchor" in item
                for item in self.error_messages(state)
            )
        )

    def test_active_counterexamples_cannot_bootstrap_each_other(self) -> None:
        state = copy.deepcopy(self.state)
        gates = [
            item for item in state["counterexamples"] if item["status"] == "active"
        ][:2]
        gates[0]["evidence_refs"] = [gates[1]["id"]]
        gates[1]["evidence_refs"] = [gates[0]["id"]]
        messages = self.error_messages(state)
        self.assertGreaterEqual(
            sum("not proof-carrying" in item for item in messages), 2
        )

    def test_nonactive_counterexample_is_nonrefuting_and_pause_is_revivable(self) -> None:
        state = copy.deepcopy(self.state)
        record = next(
            item for item in state["counterexamples"] if item["status"] != "active"
        )
        record["route_effect"] = "exclude_within_scope"
        paused = next(
            item for item in state["counterexamples"] if item["status"] == "paused"
        )
        paused["revival_trigger"] = ""
        messages = self.error_messages(state)
        self.assertTrue(any("must have no_inference route effect" in item for item in messages))
        self.assertTrue(any("paused records require" in item for item in messages))

    def test_campaign_closeout_pause_requires_revival_and_is_nonrefuting(self) -> None:
        state = copy.deepcopy(self.state)
        receipt = next(
            item
            for item in state["audit_receipts"]
            if item.get("receipt_kind") == "campaign_closeout"
        )
        disposition = receipt["route_dispositions"][0]
        disposition.update(
            {
                "decision": "pause",
                "truth_effect": "scoped_exclusion",
                "revival_trigger": None,
            }
        )
        messages = self.error_messages(state)
        self.assertTrue(any("pause is non-refuting" in item for item in messages))
        self.assertTrue(any("pause requires a non-empty revival trigger" in item for item in messages))

    def test_campaign_closeout_exclusion_requires_scoped_truth_effect(self) -> None:
        state = copy.deepcopy(self.state)
        receipt = next(
            item
            for item in state["audit_receipts"]
            if item.get("receipt_kind") == "campaign_closeout"
        )
        disposition = receipt["route_dispositions"][0]
        disposition["decision"] = "exclude"
        disposition["truth_effect"] = "none"
        self.assertTrue(
            any(
                "exclude requires a proof-carrying scoped_exclusion" in item
                for item in self.error_messages(state)
            )
        )

    def test_campaign_closeout_disposition_requires_canonical_evidence(self) -> None:
        state = copy.deepcopy(self.state)
        receipt = next(
            item
            for item in state["audit_receipts"]
            if item.get("receipt_kind") == "campaign_closeout"
        )
        disposition = receipt["route_dispositions"][0]
        disposition["evidence_refs"] = []
        messages = self.error_messages(state)
        self.assertTrue(any("must cite canonical evidence" in item for item in messages))

    def test_no_result_cannot_supply_exclusion_evidence(self) -> None:
        state = copy.deepcopy(self.state)
        receipt = next(
            item
            for item in state["audit_receipts"]
            if item.get("receipt_kind") == "campaign_closeout"
        )
        disposition = receipt["route_dispositions"][0]
        disposition["decision"] = "exclude"
        disposition["truth_effect"] = "scoped_exclusion"
        disposition["basis"] = "No result within budget."
        disposition["evidence_refs"] = ["claim.C-01"]
        self.assertTrue(
            any(
                "must cite an active scoped gate or a refuted claim" in item
                for item in self.error_messages(state)
            )
        )


if __name__ == "__main__":
    unittest.main()
