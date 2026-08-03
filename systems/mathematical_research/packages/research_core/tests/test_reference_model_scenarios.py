from __future__ import annotations

import copy
import hashlib
import sys
import unittest
from pathlib import Path
from typing import Any, Mapping


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.canonical_snapshot import load_legacy_campaign_snapshot  # noqa: E402
from research_core.context_projection import render_context  # noqa: E402
from research_core.historical_replay import replay_historical_fixtures  # noqa: E402
from research_core.json_support import (  # noqa: E402
    canonical_json_bytes,
    loads_strict_json_object,
)
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.research_projections import project_reference_model  # noqa: E402
from research_core.research_workbench import (  # noqa: E402
    bind_synthetic_workbench,
    load_synthetic_workbench_fixture,
    merge_literal_workbench_duplicate,
    transition_workbench_record,
    validate_workbench_document,
)


FIXTURE_DIR = (
    REPO_ROOT
    / "systems"
    / "mathematical_research"
    / "packages"
    / "research_core"
    / "tests"
    / "fixtures"
    / "reference_model"
)
WORKBENCH_FIXTURE = FIXTURE_DIR / "research_workbench.synthetic.json"
SCENARIO_FIXTURE = FIXTURE_DIR / "qualification_scenarios.json"
STATE_PATH = (
    REPO_ROOT
    / "systems"
    / "mathematical_research"
    / "projects"
    / "riemann_hypothesis"
    / "research_state.json"
)
CONTEXT_ID = "context.synthetic_full_proof"
ALL_PLANES = {"M", "I", "P", "R", "A", "E", "W", "S", "D", "C", "Q", "V"}


def _typed_reference_ids(value: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, Mapping):
        kind = value.get("kind")
        record_id = value.get("id")
        if isinstance(kind, str) and isinstance(record_id, str):
            found.add(record_id)
        for item in value.values():
            found.update(_typed_reference_ids(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            found.update(_typed_reference_ids(item))
    return found


class ReferenceModelScenarioQualificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        campaign = load_legacy_campaign_snapshot(REPO_ROOT)
        if not campaign.ok:
            raise AssertionError(campaign.failure)
        cls.campaign = campaign.value
        cls.canonical = campaign.value.canonical_snapshot
        workbench = load_synthetic_workbench_fixture(
            REPO_ROOT, WORKBENCH_FIXTURE, cls.canonical
        )
        if not workbench.ok:
            raise AssertionError(workbench.failure)
        cls.workbench = workbench.value
        cls.scenario_ledger = loads_strict_json_object(SCENARIO_FIXTURE.read_bytes())
        cls.state_bytes = STATE_PATH.read_bytes()
        cls._history_result = None

    @classmethod
    def history(cls):
        if cls._history_result is None:
            cls._history_result = replay_historical_fixtures(REPO_ROOT)
        return cls._history_result

    def validated(self, document):
        result = validate_workbench_document(
            bind_synthetic_workbench(document, self.canonical), self.canonical
        )
        self.assertTrue(result.ok, result.failure)
        return result.value

    def projections_for(self, workbench):
        result = project_reference_model(
            self.canonical,
            campaign_snapshot=self.campaign,
            workbench=workbench,
        )
        self.assertTrue(result.ok, result.failure)
        return result.value

    def assert_canonical_unchanged(self) -> None:
        self.assertEqual(self.state_bytes, STATE_PATH.read_bytes())
        self.assertEqual(
            self.canonical.raw_sha256,
            hashlib.sha256(STATE_PATH.read_bytes()).hexdigest(),
        )

    def test_ledger_covers_a_through_l_without_claiming_full_pass(self) -> None:
        ledger = self.scenario_ledger
        self.assertEqual(ledger["kind"], "reference_model_gate_a_scenario_qualification")
        self.assertEqual(ledger["authority_class"], "qualification_evidence_only")
        self.assertEqual(ledger["mathematical_effect"], "none")
        rows = ledger["scenarios"]
        self.assertEqual([row["scenario_id"] for row in rows], list("ABCDEFGHIJKL"))

        assertion_ids: set[str] = set()
        for row in rows:
            self.assertEqual(set(row["applicable_planes"]), ALL_PLANES)
            self.assertEqual(row["gate_a_status"], "passed")
            self.assertEqual(row["overall_status"], "partial_deferred")
            self.assertTrue(row["authoritative_write_deferrals"])
            self.assertTrue(row["preserved_non_inferences"])
            self.assertNotIn("fully_passed", canonical_json_bytes(row).decode("utf-8"))
            for portion in row["executed_gate_a_portions"]:
                self.assertTrue(set(portion["planes"]).issubset(ALL_PLANES))
                self.assertTrue(hasattr(self, portion["test_method"]))
                self.assertNotIn(portion["assertion_id"], assertion_ids)
                assertion_ids.add(portion["assertion_id"])

        self.assertEqual(
            assertion_ids,
            {
                "A.historical_scoped_refutation",
                "A.candidate_falsification_context_invalidation",
                "B.invalid_derivation_workbench_state",
                "C.no_result_dormancy",
                "C.historical_no_truth_effect",
                "D.c05_lemma_survives_parent_falsification",
                "E.orthogonal_node_rh_candidate",
                "F.deterministic_diagnostic_only",
                "G.shadow_admission_exact_delta",
                "G.context_staleness",
                "H.eligibility_and_planned_construction",
                "I.full_proof_candidate_canonically_inert",
                "J.revival_context_session",
                "K.literal_alias_merge",
                "L.stale_packet_rejected_and_regenerated",
            },
        )

    def test_a_and_d_false_parent_and_surviving_lemma(self) -> None:
        history = self.history()
        self.assertTrue(history.ok, history.failure)
        gates = history.value.cases["scoped_counterexample_gates"].projection[
            "classifications"
        ]
        self.assertEqual(
            gates["counterexample.CE-006"]["record_kind"], "mechanism_exclusion"
        )
        self.assertEqual(
            gates["counterexample.CE-006"]["route_effect"], "exclude_within_scope"
        )
        self.assertTrue(gates["counterexample.CE-006"]["does_not_exclude"])

        document = deep_thaw(self.workbench.document)
        document["strategies"][0].update(
            {
                "allocation": "parked",
                "cursor_status": "closed",
                "attention_lifecycle": "dormant",
                "decision": "pause",
            }
        )
        document["sessions"][0]["disposition"] = "discard"
        prepared = self.validated(document)
        resources_before = canonical_json_bytes(
            prepared.document["sessions"][0]["actual_resources"]
        )
        evidence_before = canonical_json_bytes(
            prepared.document["sessions"][0]["evidence_refs"]
        )
        replacement = deep_thaw(prepared.document["candidates"][0])
        replacement["revision"] = 2
        replacement["previous_revision"] = 1
        replacement["lifecycle"] = "falsified"
        replacement["gaps"] = [
            "The synthetic parent has an exact candidate-local falsifier."
        ]
        transitioned = transition_workbench_record(
            prepared,
            record_ref={"kind": "candidate", "id": replacement["id"]},
            expected_document_revision=1,
            expected_record_revision=1,
            replacement=replacement,
        )
        self.assertTrue(transitioned.ok, transitioned.failure)
        self.assertEqual(
            transitioned.value.document["candidates"][0]["lifecycle"], "falsified"
        )
        self.assertEqual(
            transitioned.value.document["contexts"][0]["approval_state"], "revoked"
        )
        self.assertEqual(
            transitioned.value.document["strategies"][0]["decision"], "pause"
        )
        self.assertEqual(
            transitioned.value.document["strategies"][0]["attention_lifecycle"],
            "dormant",
        )
        self.assertEqual(
            transitioned.value.document["sessions"][0]["lifecycle"], "completed"
        )
        self.assertEqual(
            transitioned.value.document["sessions"][0]["disposition"], "discard"
        )
        self.assertEqual(
            canonical_json_bytes(
                transitioned.value.document["sessions"][0]["actual_resources"]
            ),
            resources_before,
        )
        self.assertEqual(
            canonical_json_bytes(
                transitioned.value.document["sessions"][0]["evidence_refs"]
            ),
            evidence_before,
        )
        compact = self.projections_for(transitioned.value).views[
            "compact_current_view"
        ].payload
        self.assertEqual(compact["strategy"]["strategies"][0]["decision"], "pause")
        self.assertEqual(
            compact["strategy"]["contexts"][0]["staleness"], "stale_or_revoked"
        )
        self.assertEqual(compact["strategy"]["canonical_effect"], "none")

        c05 = history.value.cases["claim_c05_supporting_lemma"].projection
        self.assertEqual(c05["audit_verdict"], "verified_with_conditions")
        self.assertEqual(
            c05["conditional_composition_refs"], ("obligation.B0", "obligation.B1")
        )
        self.assertTrue(c05["missing_theta_feature_construction"])
        self.assertTrue(c05["required_hypotheses"])
        parity_rows = self.projections_for(transitioned.value).views[
            "preservation_parity"
        ].payload["rows"]
        c05_row = next(
            item for item in parity_rows if item["current_identity"] == "claim.C-05"
        )
        self.assertEqual(c05_row["target_logical_identity"], "canonical_item:claim.C-05")
        self.assertEqual(c05_row["owning_plane"], "canonical_mathematics")
        self.assertTrue(c05_row["explained"])
        self.assert_canonical_unchanged()

    def test_b_invalid_derivation_is_non_refuting(self) -> None:
        document = deep_thaw(self.workbench.document)
        strategy = document["strategies"][0]
        strategy.update(
            {
                "allocation": "parked",
                "cursor_status": "closed",
                "attention_lifecycle": "dormant",
                "decision": "pause",
                "opportunity_cost_basis": "The invalid candidate-local derivation is paused without any route-wide truth inference.",
            }
        )
        session = document["sessions"][0]
        session.update(
            {
                "lifecycle": "completed",
                "outcome": "invalid",
                "disposition": "discard",
            }
        )
        candidate = document["candidates"][0]
        candidate["lifecycle"] = "withdrawn"
        candidate["construction_eligibility"] = {
            "status": "ineligible",
            "reviewer": "reviewer.synthetic_invalid_derivation",
            "basis": "The derivation contains a candidate-local invalid implication.",
            "evidence_refs": [],
            "non_inferences": [
                "Invalidity of this derivation does not falsify its conclusion or the broad route."
            ],
        }
        document["contexts"][0]["approval_state"] = "revoked"
        workbench = self.validated(document)
        self.assertEqual(workbench.document["sessions"][0]["outcome"], "invalid")
        self.assertEqual(workbench.document["candidates"][0]["lifecycle"], "withdrawn")
        self.assertEqual(
            workbench.document["strategies"][0]["attention_lifecycle"], "dormant"
        )
        self.assertEqual(workbench.document["contexts"][0]["approval_state"], "revoked")
        self.assertEqual(
            workbench.document["sessions"][0]["actual_resources"],
            self.workbench.document["sessions"][0]["actual_resources"],
        )
        self.assertEqual(
            workbench.document["sessions"][0]["evidence_refs"],
            self.workbench.document["sessions"][0]["evidence_refs"],
        )
        self.assertEqual(workbench.document["candidates"][0]["canonical_effect"], "none")
        compact = self.projections_for(workbench).views["compact_current_view"].payload
        self.assertEqual(compact["strategy"]["sessions"][0]["outcome"], "invalid")
        self.assertEqual(
            compact["strategy"]["contexts"][0]["staleness"], "stale_or_revoked"
        )
        self.assertEqual(compact["strategy"]["canonical_effect"], "none")
        self.assert_canonical_unchanged()

    def test_c_no_result_is_neutral_and_dormant(self) -> None:
        document = deep_thaw(self.workbench.document)
        context = copy.deepcopy(document["contexts"][0])
        context.update(
            {
                "id": "context.synthetic_no_result",
                "role": "discovery_worker",
                "phase": "discovery",
                "exact_question": "Does one bounded successor attempt produce any qualifying new residue?",
                "approval_state": "revoked",
                "session_ref": {
                    "kind": "session",
                    "id": "session.synthetic_no_result",
                },
            }
        )
        session = copy.deepcopy(document["sessions"][0])
        session.update(
            {
                "id": "session.synthetic_no_result",
                "role": context["role"],
                "exact_question": context["exact_question"],
                "lifecycle": "completed",
                "outcome": "no_result",
                "disposition": "retain",
                "output_refs": [],
                "context_ref": {"kind": "context", "id": context["id"]},
            }
        )
        strategy = document["strategies"][0]
        strategy.update(
            {
                "allocation": "parked",
                "cursor_status": "closed",
                "attention_lifecycle": "dormant",
                "decision": "pause",
            }
        )
        document["contexts"][0]["approval_state"] = "revoked"
        document["contexts"].append(context)
        document["sessions"].append(session)
        workbench = self.validated(document)
        no_result = next(
            item
            for item in workbench.document["sessions"]
            if item["id"] == "session.synthetic_no_result"
        )
        self.assertEqual(no_result["outcome"], "no_result")
        self.assertEqual(no_result["output_refs"], ())
        self.assertEqual(
            no_result["actual_resources"],
            self.workbench.document["sessions"][0]["actual_resources"],
        )
        self.assertEqual(
            no_result["evidence_refs"],
            self.workbench.document["sessions"][0]["evidence_refs"],
        )
        self.assertEqual(len(workbench.document["candidates"]), 1)
        compact = self.projections_for(workbench).views["compact_current_view"].payload
        no_result_view = next(
            item
            for item in compact["strategy"]["sessions"]
            if item["id"] == "session.synthetic_no_result"
        )
        self.assertEqual(no_result_view["outcome"], "no_result")
        self.assertEqual(compact["strategy"]["strategies"][0]["decision"], "pause")
        self.assertEqual(compact["strategy"]["canonical_effect"], "none")

        history = self.history()
        self.assertTrue(history.ok, history.failure)
        campaign = history.value.cases["campaign_020_no_result_pause"].projection
        self.assertEqual(campaign["truth_effect"], "none")
        self.assertEqual(campaign["subtree_decision"], "pause")
        self.assertEqual(campaign["dag_effect"], "unchanged")
        self.assertEqual(
            deep_thaw(campaign["obligation_effect"]),
            {
                "obligation.B0": "unchanged_unproved",
                "obligation.B1": "unchanged_unproved",
            },
        )
        self.assert_canonical_unchanged()

    def test_e_and_i_orthogonal_and_full_proof_candidates_are_inert(self) -> None:
        full_candidate = self.workbench.document["candidates"][0]
        self.assertEqual(full_candidate["conclusion"]["target_ref"]["id"], "node.rh")
        self.assertEqual(full_candidate["authority_class"], "candidate_only")
        self.assertEqual(full_candidate["canonical_effect"], "none")
        self.assertEqual(full_candidate["admission_state"], "not_admitted")
        for collection in (
            "candidate_local_domains",
            "candidate_local_objects",
            "candidate_local_hypotheses",
            "candidate_local_statements",
            "proposed_edges",
            "candidate_local_obligations",
        ):
            for component in full_candidate[collection]:
                self.assertEqual(component["authority_class"], "candidate_only")
                self.assertEqual(component["canonical_effect"], "none")
                self.assertEqual(component["admission_state"], "not_admitted")
        self.assertEqual(
            self.workbench.document["sessions"][0]["outcome"], "candidate_produced"
        )
        self.assertEqual(
            self.workbench.document["contexts"][0]["approval_state"], "approved"
        )
        self.assertGreaterEqual(
            self.workbench.document["sessions"][0]["actual_resources"]["consumed"], 0
        )
        full_compact = self.projections_for(self.workbench).views[
            "compact_current_view"
        ].payload
        self.assertEqual(
            full_compact["strategy"]["candidates"][0]["admission_state"],
            "not_admitted",
        )
        self.assertEqual(full_compact["strategy"]["canonical_effect"], "none")

        document = deep_thaw(self.workbench.document)
        document["branches"][0]["target_hook"] = {
            "kind": "canonical_dag_node",
            "id": "node.rh",
        }
        document["branches"][0]["bounded_question"] = (
            "Can an independently defined Weil-form allocation criterion imply node.rh?"
        )
        document["branches"][0]["distinct_leverage"] = (
            "Use an explicit-formula spectral allocation independent of incumbent route-specific objects."
        )
        document["branches"][0]["representation"] = (
            "An orthogonal synthetic Weil/spectral architecture with its own objects, assumptions, and chain."
        )
        document["branches"][0]["recombination_hooks"] = []
        context = document["contexts"][0]
        context["program_ref"] = None
        context["inclusions"] = [
            item
            for item in context["inclusions"]
            if item["ref"]["kind"] in {"branch", "strategy", "canonical_dag_node"}
        ]
        context["omissions"] = []
        context["complete_applicable_universe"] = copy.deepcopy(context["inclusions"])
        context["target_strength_restrictions"] = [
            item
            for item in context["target_strength_restrictions"]
            if item["ref"]["id"] == "node.rh"
        ]
        context["complete_applicable_attestation"] = (
            "For this bounded orthogonal synthetic question, the three listed references "
            "are the complete potentially material universe considered; this is not an "
            "archive-wide completeness claim."
        )
        document["sessions"][0]["actual_disclosures"] = []
        document["sessions"][0]["actual_omissions"] = []
        document["sessions"][0]["evidence_refs"] = []
        candidate = document["candidates"][0]
        domain_id = candidate["candidate_local_domains"][0]["id"]
        hypothesis_id = candidate["candidate_local_hypotheses"][0]["id"]
        lemma_id = candidate["candidate_local_statements"][0]["id"]
        bridge_id = candidate["candidate_local_statements"][1]["id"]
        candidate["candidate_local_domains"][0]["definition"] = (
            "A candidate-only real test-function space for an independent explicit-formula criterion."
        )
        candidate["candidate_local_objects"][0].update(
            {
                "symbol": "W_mu",
                "definition": "A candidate-only Weil quadratic form induced by a proposed positive spectral allocation measure.",
                "domain_refs": [{"kind": "candidate_domain", "id": domain_id}],
            }
        )
        candidate["candidate_local_hypotheses"][0].update(
            {
                "statement": "Assume the proposed source-defined spectral allocation identity holds on the full candidate test-function domain.",
                "domain_refs": [{"kind": "candidate_domain", "id": domain_id}],
            }
        )
        candidate["candidate_local_statements"][0].update(
            {
                "statement": "The candidate spectral allocation identity would make the independent Weil quadratic form nonnegative on the full domain.",
                "hypothesis_refs": [{"kind": "candidate_hypothesis", "id": hypothesis_id}],
                "domain_refs": [{"kind": "candidate_domain", "id": domain_id}],
            }
        )
        candidate["candidate_local_statements"][1].update(
            {
                "statement": "The full-domain nonnegativity criterion would imply the Riemann Hypothesis through this candidate-local explicit-formula chain.",
                "hypothesis_refs": [{"kind": "candidate_hypothesis", "id": hypothesis_id}],
                "domain_refs": [{"kind": "candidate_domain", "id": domain_id}],
            }
        )
        candidate["proposed_edges"] = [
            {
                **deep_thaw(candidate["proposed_edges"][0]),
                "from_ref": {"kind": "candidate_hypothesis", "id": hypothesis_id},
                "to_ref": {"kind": "candidate_statement", "id": lemma_id},
            },
            {
                **deep_thaw(candidate["proposed_edges"][1]),
                "from_ref": {"kind": "candidate_statement", "id": lemma_id},
                "to_ref": {"kind": "candidate_statement", "id": bridge_id},
            },
            {
                **deep_thaw(candidate["proposed_edges"][2]),
                "from_ref": {"kind": "candidate_statement", "id": bridge_id},
                "to_ref": {
                    "kind": "candidate_conclusion",
                    "id": candidate["conclusion"]["id"],
                },
            },
        ]
        candidate["canonical_inputs"] = [
            item
            for item in candidate["canonical_inputs"]
            if item["ref"]["id"] == "node.rh"
        ]
        for component in candidate["component_evidence"]:
            component["evidence_refs"] = []
        candidate["intended_composition"] = [
            {"kind": "candidate_edge", "id": item["id"]}
            for item in candidate["proposed_edges"]
        ]
        candidate["gaps"] = [
            "The spectral allocation identity and both candidate-local implications remain unproved."
        ]
        candidate["circularity_risks"] = [
            "Independent review must exclude a hidden use of the target criterion as a premise."
        ]
        candidate["smallest_falsifier"] = {
            "statement": "Find one test function for which the proposed allocation identity or its nonnegativity implication fails.",
            "method": "Evaluate the candidate-local identity on the smallest admissible explicit-formula test family.",
            "expected_effect": "Falsify this orthogonal candidate only, with no incumbent-program or canonical effect.",
        }
        orthogonal = self.validated(document)
        typed_ids = _typed_reference_ids(orthogonal.document)
        self.assertNotIn("claim.T-001", typed_ids)
        self.assertNotIn("obligation.B0", typed_ids)
        self.assertNotIn("obligation.B1", typed_ids)
        self.assertEqual(
            orthogonal.document["branches"][0]["target_hook"]["id"], "node.rh"
        )
        self.assertEqual(
            orthogonal.document["candidates"][0]["canonical_effect"], "none"
        )
        self.assertEqual(
            orthogonal.document["sessions"][0]["output_refs"][0]["id"],
            orthogonal.document["candidates"][0]["id"],
        )
        self.assertEqual(orthogonal.document["sessions"][0]["evidence_refs"], ())
        self.assertGreaterEqual(
            orthogonal.document["sessions"][0]["actual_resources"]["consumed"], 0
        )
        self.assertEqual(
            orthogonal.document["contexts"][0]["approval_state"], "approved"
        )
        authored = canonical_json_bytes(orthogonal.document).decode("utf-8")
        for forbidden in ("T-001", "obligation.B0", "obligation.B1", "theta/Stieltjes"):
            self.assertNotIn(forbidden, authored)
        compact = self.projections_for(orthogonal).views["compact_current_view"].payload
        self.assertEqual(compact["strategy"]["candidates"][0]["admission_state"], "not_admitted")
        self.assertEqual(compact["strategy"]["canonical_effect"], "none")
        self.assert_canonical_unchanged()

    def test_f_diagnostic_evidence_is_deterministic_and_proof_neutral(self) -> None:
        workbench_before = canonical_json_bytes(self.workbench.document)
        strategy_before = canonical_json_bytes(self.workbench.document["strategies"][0])
        session_before = canonical_json_bytes(self.workbench.document["sessions"][0])
        context_before = canonical_json_bytes(self.workbench.document["contexts"][0])
        row = next(
            row for row in self.scenario_ledger["scenarios"] if row["scenario_id"] == "F"
        )
        evidence = row["diagnostic_evidence"]
        first = hashlib.sha256(canonical_json_bytes(evidence["payload"])).hexdigest()
        second = hashlib.sha256(canonical_json_bytes(evidence["payload"])).hexdigest()
        self.assertEqual(first, second)
        self.assertEqual(first, evidence["payload_sha256"])
        matrix = evidence["payload"]["input"]["entries"]
        self.assertEqual(
            evidence["payload"]["observed_result"]["principal_minors"],
            [matrix[0][0], matrix[0][0] * matrix[1][1] - matrix[0][1] * matrix[1][0]],
        )
        self.assertEqual(evidence["authority_class"], "diagnostic_only")
        self.assertEqual(evidence["strength"], "diagnostic_only")
        self.assertEqual(evidence["theorem_effect"], "none")
        self.assertEqual(evidence["claim_effect"], "none")
        self.assertEqual(
            set(evidence),
            {
                "evidence_id",
                "authority_class",
                "payload",
                "payload_sha256",
                "strength",
                "theorem_effect",
                "claim_effect",
            },
        )
        self.assertEqual(len(self.workbench.document["candidates"]), 1)
        self.assertEqual(canonical_json_bytes(self.workbench.document), workbench_before)
        self.assertEqual(
            canonical_json_bytes(self.workbench.document["strategies"][0]),
            strategy_before,
        )
        self.assertEqual(
            canonical_json_bytes(self.workbench.document["sessions"][0]),
            session_before,
        )
        self.assertEqual(
            canonical_json_bytes(self.workbench.document["contexts"][0]),
            context_before,
        )
        self.assert_canonical_unchanged()

    def test_g_shadow_correction_and_context_staleness_are_exact(self) -> None:
        history = self.history()
        self.assertTrue(history.ok, history.failure)
        shadow = history.value.shadow_admission
        self.assertEqual(
            shadow.changed_pointers,
            (
                "/audit_receipts/@id=receipt.native_campaign_015_2026_07_15",
                "/claims/@id=claim.C-44",
                "/claims/@id=claim.T-001/hypotheses",
                "/claims/@id=claim.T-001/statement",
                "/project/as_of",
            ),
        )
        self.assertEqual(shadow.required_unchanged_pointers, ("/obligations", "/dag"))
        self.assertEqual(history.mathematical_effect, "none")

        strategy_before = canonical_json_bytes(self.workbench.document["strategies"][0])
        session_before = canonical_json_bytes(self.workbench.document["sessions"][0])
        replacement = deep_thaw(self.workbench.document["candidates"][0])
        replacement["revision"] = 2
        replacement["previous_revision"] = 1
        replacement["gaps"] = ["A correction-relevant candidate revision."]
        transitioned = transition_workbench_record(
            self.workbench,
            record_ref={"kind": "candidate", "id": replacement["id"]},
            expected_document_revision=1,
            expected_record_revision=1,
            replacement=replacement,
        )
        self.assertTrue(transitioned.ok, transitioned.failure)
        self.assertEqual(
            transitioned.value.document["contexts"][0]["approval_state"], "revoked"
        )
        self.assertEqual(
            canonical_json_bytes(transitioned.value.document["strategies"][0]),
            strategy_before,
        )
        self.assertEqual(
            canonical_json_bytes(transitioned.value.document["sessions"][0]),
            session_before,
        )
        compact = self.projections_for(transitioned.value).views[
            "compact_current_view"
        ].payload
        self.assertEqual(
            compact["strategy"]["contexts"][0]["staleness"], "stale_or_revoked"
        )
        self.assertEqual(compact["strategy"]["canonical_effect"], "none")
        self.assert_canonical_unchanged()

    def test_h_construction_eligibility_opens_only_non_authoritative_planning(self) -> None:
        document = deep_thaw(self.workbench.document)
        candidate = document["candidates"][0]
        candidate["construction_eligibility"] = {
            "status": "eligible",
            "reviewer": "reviewer.synthetic_construction_gate",
            "basis": "The candidate has an explicit finite lemma ladder suitable for construction work.",
            "evidence_refs": [
                {"kind": "canonical_receipt", "id": "receipt.audit_2026_07_10"}
            ],
            "non_inferences": [
                "Eligibility authorizes construction attention only, not mathematical admission."
            ],
        }

        context = copy.deepcopy(document["contexts"][0])
        context["id"] = "context.synthetic_construction"
        context["session_ref"] = {
            "kind": "session",
            "id": "session.synthetic_construction",
        }
        context["role"] = "construction_worker"
        context["phase"] = "composition"
        context["exact_question"] = "Can the eligible synthetic candidate be built into its declared finite lemma ladder?"
        candidate_selection = {
            "ref": {"kind": "candidate", "id": candidate["id"]},
            "reason": "Expose the reviewed candidate as the non-authoritative construction target.",
        }
        context["inclusions"].append(copy.deepcopy(candidate_selection))
        context["complete_applicable_universe"].append(copy.deepcopy(candidate_selection))
        context["invalidation_conditions"].append(
            {
                "kind": "record_revision_changed",
                "ref": {"kind": "candidate", "id": candidate["id"]},
                "expected_revision": 1,
                "reason": "A candidate revision requires a newly authored construction context.",
            }
        )

        session = copy.deepcopy(document["sessions"][0])
        session.update(
            {
                "id": "session.synthetic_construction",
                "role": "construction_worker",
                "exact_question": context["exact_question"],
                "lifecycle": "planned",
                "outcome": "pending",
                "context_ref": {"kind": "context", "id": context["id"]},
                "actual_resources": {"unit": "operations", "consumed": 0},
                "actual_disclosures": [],
                "actual_omissions": [],
                "output_refs": [],
                "disposition": "retain",
            }
        )
        document["contexts"].append(context)
        document["sessions"].append(session)
        workbench = self.validated(document)
        planned = next(
            item
            for item in workbench.document["sessions"]
            if item["id"] == "session.synthetic_construction"
        )
        eligibility = workbench.document["candidates"][0]["construction_eligibility"]
        self.assertEqual(eligibility["status"], "eligible")
        self.assertEqual(planned["lifecycle"], "planned")
        self.assertEqual(planned["outcome"], "pending")
        self.assertEqual(planned["output_refs"], ())
        self.assertEqual(planned["actual_resources"], {"unit": "operations", "consumed": 0})
        self.assertTrue(eligibility["reviewer"])
        self.assertTrue(eligibility["evidence_refs"])
        self.assertTrue(eligibility["non_inferences"])
        self.assertEqual(workbench.document["strategies"][0]["cursor_status"], "selected")
        self.assertEqual(workbench.document["candidates"][0]["canonical_effect"], "none")
        self.assertTrue(
            all(
                edge["admission_state"] == "not_admitted"
                and edge["canonical_effect"] == "none"
                for edge in workbench.document["candidates"][0]["proposed_edges"]
            )
        )
        compact = self.projections_for(workbench).views["compact_current_view"].payload
        construction_view = next(
            item
            for item in compact["strategy"]["sessions"]
            if item["id"] == "session.synthetic_construction"
        )
        self.assertEqual(construction_view["lifecycle"], "planned")
        self.assertEqual(compact["strategy"]["canonical_effect"], "none")
        self.assert_canonical_unchanged()

    def test_j_revival_requires_context_regeneration_and_keeps_session_planned(self) -> None:
        document = deep_thaw(self.workbench.document)
        novelty_review = {
            "status": "eligible",
            "reviewer": "reviewer.synthetic_revival_gate",
            "basis": "Independent synthetic review found the proposed leverage distinct in identity, non-duplicative in mechanism, and applicable to the bounded revival question.",
            "evidence_refs": [
                {"kind": "canonical_receipt", "id": "receipt.audit_2026_07_10"}
            ],
            "non_inferences": [
                "Novelty review authorizes only bounded non-authoritative revival attention.",
                "It does not establish mathematical validity, admission, or proof progress.",
            ],
        }
        document["candidates"][0]["construction_eligibility"] = novelty_review
        document["contexts"][0]["approval_state"] = "revoked"
        context = copy.deepcopy(document["contexts"][0])
        context.update(
            {
                "id": "context.synthetic_revival",
                "role": "revival_scout",
                "phase": "discovery",
                "exact_question": "Does unforeseen leverage justify reviving the dormant synthetic branch?",
                "approval_state": "approved",
                "session_ref": {
                    "kind": "session",
                    "id": "session.synthetic_revival",
                },
            }
        )
        session = copy.deepcopy(document["sessions"][0])
        session.update(
            {
                "id": "session.synthetic_revival",
                "role": context["role"],
                "exact_question": context["exact_question"],
                "lifecycle": "planned",
                "outcome": "pending",
                "output_refs": [],
                "actual_resources": {"unit": "operations", "consumed": 0},
                "context_ref": {"kind": "context", "id": context["id"]},
            }
        )
        strategy = document["strategies"][0]
        strategy.update(
            {
                "allocation": "parked",
                "cursor_status": "waiting",
                "attention_lifecycle": "dormant",
                "decision": "pause",
                "opportunity_cost_basis": "Revival remains paused until the explicit novelty, identity, and applicability review is recorded.",
            }
        )
        document["contexts"].append(context)
        document["sessions"].append(session)
        dormant = self.validated(document)

        replacement = deep_thaw(dormant.document["strategies"][0])
        replacement.update(
            {
                "revision": 2,
                "previous_revision": 1,
                "allocation": "secondary",
                "cursor_status": "selected",
                "attention_lifecycle": "active",
                "decision": "revive",
            }
        )
        revived = transition_workbench_record(
            dormant,
            record_ref={"kind": "strategy", "id": replacement["id"]},
            expected_document_revision=1,
            expected_record_revision=1,
            replacement=replacement,
        )
        self.assertTrue(revived.ok, revived.failure)
        self.assertEqual(revived.value.document["strategies"][0]["decision"], "revive")
        reviewed = revived.value.document["candidates"][0][
            "construction_eligibility"
        ]
        self.assertEqual(reviewed["status"], "eligible")
        self.assertEqual(reviewed["reviewer"], novelty_review["reviewer"])
        self.assertNotEqual(
            reviewed["reviewer"],
            revived.value.document["candidates"][0]["producing_session_ref"]["id"],
        )
        self.assertIn("identity", reviewed["basis"])
        self.assertIn("applicable", reviewed["basis"])
        self.assertTrue(reviewed["evidence_refs"])
        self.assertEqual(tuple(reviewed["non_inferences"]), tuple(novelty_review["non_inferences"]))
        stale_context = next(
            item
            for item in revived.value.document["contexts"]
            if item["id"] == "context.synthetic_revival"
        )
        self.assertEqual(stale_context["approval_state"], "revoked")

        context = deep_thaw(stale_context)
        context.update(
            {
                "revision": 3,
                "previous_revision": 2,
                "approval_state": "approved",
            }
        )
        regenerated = transition_workbench_record(
            revived.value,
            record_ref={"kind": "context", "id": "context.synthetic_revival"},
            expected_document_revision=3,
            expected_record_revision=2,
            replacement=context,
        )
        self.assertTrue(regenerated.ok, regenerated.failure)
        regenerated_context = next(
            item
            for item in regenerated.value.document["contexts"]
            if item["id"] == "context.synthetic_revival"
        )
        revived_session = next(
            item
            for item in regenerated.value.document["sessions"]
            if item["id"] == "session.synthetic_revival"
        )
        self.assertEqual(regenerated_context["revision"], 3)
        self.assertEqual(
            regenerated_context["approval_state"], "approved"
        )
        self.assertEqual(revived_session["lifecycle"], "planned")
        self.assertEqual(revived_session["outcome"], "pending")
        self.assertEqual(
            revived_session["actual_resources"], {"unit": "operations", "consumed": 0}
        )
        self.assertTrue(revived_session["evidence_refs"])
        compact = self.projections_for(regenerated.value).views[
            "compact_current_view"
        ].payload
        self.assertEqual(compact["strategy"]["strategies"][0]["decision"], "revive")
        self.assertEqual(compact["strategy"]["canonical_effect"], "none")
        self.assert_canonical_unchanged()

    def test_k_literal_duplicate_merge_preserves_provenance_and_authority(self) -> None:
        document = deep_thaw(self.workbench.document)
        duplicate = copy.deepcopy(document["strategies"][0])
        duplicate["id"] = "strategy.synthetic_duplicate"
        document["strategies"].append(duplicate)
        document["contexts"][0]["strategy_ref"]["id"] = duplicate["id"]
        document["sessions"][0]["strategy_ref"]["id"] = duplicate["id"]
        for field in ("inclusions", "complete_applicable_universe"):
            for item in document["contexts"][0][field]:
                if item["ref"]["kind"] == "strategy":
                    item["ref"]["id"] = duplicate["id"]
        prepared = self.validated(document)
        historical_vector = deep_thaw(
            prepared.document["contexts"][0]["authority_vector"]
        )
        session_before = canonical_json_bytes(prepared.document["sessions"][0])
        merged = merge_literal_workbench_duplicate(
            prepared,
            duplicate_ref={"kind": "strategy", "id": duplicate["id"]},
            survivor_ref={
                "kind": "strategy",
                "id": "strategy.synthetic_full_proof",
            },
            expected_document_revision=1,
            reason="Exact identity-normalized duplicate in the Gate A scenario.",
        )
        self.assertTrue(merged.ok, merged.failure)
        self.assertEqual(len(merged.value.document["strategies"]), 1)
        self.assertEqual(len(merged.value.document["aliases"]), 1)
        alias = merged.value.document["aliases"][0]
        self.assertEqual(alias["relation"], "literal_duplicate")
        self.assertEqual(alias["provenance_session_refs"][0]["id"], "session.synthetic_full_proof")
        self.assertEqual(merged.value.document["contexts"][0]["approval_state"], "revoked")
        self.assertEqual(merged.value.document["contexts"][0]["revision"], 2)
        self.assertEqual(
            deep_thaw(merged.value.document["contexts"][0]["authority_vector"]),
            historical_vector,
        )
        self.assertEqual(
            canonical_json_bytes(merged.value.document["sessions"][0]), session_before
        )
        self.assertEqual(len(merged.value.document["revision_history"]), 2)

        replacement = deep_thaw(merged.value.document["contexts"][0])
        replacement.update(
            {"revision": 3, "previous_revision": 2, "approval_state": "approved"}
        )
        regenerated = transition_workbench_record(
            merged.value,
            record_ref={"kind": "context", "id": replacement["id"]},
            expected_document_revision=3,
            expected_record_revision=2,
            replacement=replacement,
        )
        self.assertTrue(regenerated.ok, regenerated.failure)
        packet = render_context(
            self.canonical,
            self.projections_for(regenerated.value),
            regenerated.value,
            context_id=CONTEXT_ID,
            profile="minimal",
        )
        self.assertTrue(packet.ok, packet.failure)
        selected_strategy = next(
            item
            for item in packet.value.sections["selected_records"]
            if item["ref"]["kind"] == "strategy"
        )
        self.assertEqual(selected_strategy["ref"]["id"], duplicate["id"])
        self.assertEqual(
            selected_strategy["record"]["id"], "strategy.synthetic_full_proof"
        )
        self.assert_canonical_unchanged()

    def test_l_stale_context_blocks_render_until_explicit_regeneration(self) -> None:
        original = render_context(
            self.canonical,
            self.projections_for(self.workbench),
            self.workbench,
            context_id=CONTEXT_ID,
            profile="complete_applicable",
        )
        self.assertTrue(original.ok, original.failure)
        original_bytes = bytes(original.value.utf8_bytes)
        strategy_before = canonical_json_bytes(self.workbench.document["strategies"][0])
        session_before = canonical_json_bytes(self.workbench.document["sessions"][0])
        replacement = deep_thaw(self.workbench.document["candidates"][0])
        replacement["revision"] = 2
        replacement["previous_revision"] = 1
        replacement["gaps"] = ["A material candidate revision makes the old context stale."]
        transitioned = transition_workbench_record(
            self.workbench,
            record_ref={"kind": "candidate", "id": replacement["id"]},
            expected_document_revision=1,
            expected_record_revision=1,
            replacement=replacement,
        )
        self.assertTrue(transitioned.ok, transitioned.failure)
        stale_workbench = transitioned.value
        self.assertEqual(
            canonical_json_bytes(stale_workbench.document["strategies"][0]),
            strategy_before,
        )
        self.assertEqual(
            canonical_json_bytes(stale_workbench.document["sessions"][0]),
            session_before,
        )
        self.assertEqual(original.value.utf8_bytes, original_bytes)
        stale_compact = self.projections_for(stale_workbench).views[
            "compact_current_view"
        ].payload
        self.assertEqual(
            stale_compact["strategy"]["contexts"][0]["staleness"],
            "stale_or_revoked",
        )
        self.assertEqual(stale_compact["strategy"]["canonical_effect"], "none")
        stale = render_context(
            self.canonical,
            self.projections_for(stale_workbench),
            stale_workbench,
            context_id=CONTEXT_ID,
            profile="minimal",
        )
        self.assertFalse(stale.ok)
        self.assertEqual(stale.failure.code, "context_manifest_stale")

        context = deep_thaw(stale_workbench.document["contexts"][0])
        context.update(
            {
                "revision": 3,
                "previous_revision": 2,
                "approval_state": "approved",
            }
        )
        regenerated = transition_workbench_record(
            stale_workbench,
            record_ref={"kind": "context", "id": CONTEXT_ID},
            expected_document_revision=3,
            expected_record_revision=2,
            replacement=context,
        )
        self.assertTrue(regenerated.ok, regenerated.failure)
        first = render_context(
            self.canonical,
            self.projections_for(regenerated.value),
            regenerated.value,
            context_id=CONTEXT_ID,
            profile="complete_applicable",
        )
        second = render_context(
            self.canonical,
            self.projections_for(regenerated.value),
            regenerated.value,
            context_id=CONTEXT_ID,
            profile="complete_applicable",
        )
        self.assertTrue(first.ok, first.failure)
        self.assertTrue(second.ok, second.failure)
        self.assertEqual(first.value.manifest_revision, 3)
        self.assertEqual(first.value.utf8_bytes, second.value.utf8_bytes)
        self.assertNotEqual(first.value.utf8_bytes, original_bytes)
        self.assertEqual(first.value.mathematical_effect, "none")
        self.assert_canonical_unchanged()


if __name__ == "__main__":
    unittest.main()
