from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.card13_contract import (  # noqa: E402
    CARD13_INTENT_SCHEMA_REPO_PATH,
    CARD13_RESULT_SCHEMA_REPO_PATH,
    DISCOVERY_FITNESS_CONFIGURATION_SCHEMA_REPO_PATH,
    DISCOVERY_FITNESS_CUSTODY_SCHEMA_REPO_PATH,
    DISCOVERY_FITNESS_MANIFEST_SCHEMA_REPO_PATH,
    DISCOVERY_FITNESS_RECEIPT_SCHEMA_REPO_PATH,
    card13_semantic_intent_digest,
    discovery_fitness_configuration_digest,
    discovery_fitness_manifest_digest,
    freeze_discovery_fitness_contracts,
    validate_card13_attempt_result,
    validate_card13_execution_intent,
    validate_custody_attestation_shape,
    validate_discovery_fitness_receipt,
)
from research_core.json_support import loads_strict_json_object  # noqa: E402


SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_C = "c" * 64
COMMIT = "d" * 40


def configuration_and_manifest() -> tuple[dict, dict]:
    case_ids = [f"case.{index}" for index in range(1, 9)]
    configuration = {
        "schema_version": 1,
        "qualification_id": "qualification.card13.synthetic",
        "qualification_version": 1,
        "configuration_sha256": SHA_A,
        "source_commit": COMMIT,
        "source_tree_sha256": SHA_A,
        "canonical_authority_sha256": SHA_B,
        "campaign_observation_sha256": SHA_C,
        "process_rules_sha256": SHA_A,
        "context_profiles": [
            {
                "profile_id": "minimal",
                "manifest_sha256": SHA_A,
                "treatment_sha256": SHA_B,
            },
            {
                "profile_id": "orthogonal_program",
                "manifest_sha256": SHA_B,
                "treatment_sha256": SHA_C,
            },
        ],
        "provider_id": "fake_provider",
        "provider_profile": "fake-provider.v1",
        "model_profile": "fake-model.v1",
        "tool_profile": ["read_fixture"],
        "network_policy": "denied",
        "budget_profile": {
            "attempts_per_arm": 1,
            "max_total_attempts": 16,
            "timeout_seconds": 60,
            "max_output_bytes": 65536,
            "max_cost_usd": 0,
        },
        "strategy_handling_sha256": SHA_A,
        "review_protocol_sha256": SHA_B,
        "corpus_sha256": SHA_C,
        "manifest_sha256": SHA_B,
        "reserve_order": case_ids,
        "operator_policy_sha256": SHA_C,
        "created_at": "2026-08-08T00:00:00Z",
        "expires_at": "2026-08-09T00:00:00Z",
        "no_effects": {
            "canonical": "none",
            "mathematical": "none",
            "strategy": "none",
            "public": "none",
            "mission_coordination": "inactive",
        },
    }
    configuration["configuration_sha256"] = (
        discovery_fitness_configuration_digest(configuration)
    )
    manifest = {
        "schema_version": 1,
        "manifest_id": "manifest.card13.synthetic",
        "manifest_sha256": SHA_A,
        "configuration_sha256": configuration["configuration_sha256"],
        "corpus_sha256": configuration["corpus_sha256"],
        "case_ids": case_ids,
        "arm_specs": [
            {
                "arm_id": "arm.minimal",
                "context_profile_id": "minimal",
                "context_manifest_sha256": SHA_A,
                "session_contract_sha256": SHA_B,
                "intended_treatment_sha256": SHA_C,
            },
            {
                "arm_id": "arm.orthogonal",
                "context_profile_id": "orthogonal_program",
                "context_manifest_sha256": SHA_B,
                "session_contract_sha256": SHA_C,
                "intended_treatment_sha256": SHA_A,
            },
        ],
        "matching_requirements_sha256": SHA_A,
        "comparison_horizon_sha256": SHA_B,
        "prospective_predicates_sha256": SHA_C,
        "reporting_consequence_sha256": SHA_A,
        "protocol_invalidators": [
            "answer_leakage",
            "early_reveal",
            "cross_arm_contamination",
            "post_hoc_rubric",
            "unmatched_arm",
            "omitted_no_result",
            "best_of_repetition",
            "self_adjudication",
            "duplicate_as_diversity",
            "authority_leakage",
            "configuration_drift",
            "holdout_replacement",
        ],
        "mandatory_case_ids": case_ids,
        "reserve_order": case_ids,
        "frozen_at": "2026-08-08T00:00:00Z",
    }
    manifest["manifest_sha256"] = discovery_fitness_manifest_digest(manifest)
    configuration["manifest_sha256"] = manifest["manifest_sha256"]
    return configuration, manifest


def intent_document(configuration: dict, manifest: dict) -> dict:
    document = {
        "schema_version": 2,
        "kind": "research_session_execution_intent",
        "adapter_state": "card13_shadow_active",
        "dispatch_authorized": True,
        "coordination_mode": "mission_shadow_qualification",
        "topology": "mission_support",
        "intent_id": "intent.card13.case1.minimal",
        "project_id": "project.rh",
        "coordination_epoch": "epoch.card13.synthetic",
        "campaign_quiescence_sha256": SHA_A,
        "mission_id": "mission.card13.synthetic",
        "mission_revision": 1,
        "authorization_sha256": SHA_B,
        "control_revision": 1,
        "context_id": "context.card13.case1.minimal",
        "context_revision": 1,
        "session_id": "session.card13.case1.minimal",
        "session_revision": 1,
        "support_function": "known_mathematics_qualification",
        "input_references": [],
        "source_commit": COMMIT,
        "source_tree_sha256": SHA_C,
        "configuration_sha256": configuration["configuration_sha256"],
        "manifest_sha256": manifest["manifest_sha256"],
        "case_id": "case.1",
        "arm_id": "arm.minimal",
        "preselection_sha256": SHA_A,
        "semantic_intent_sha256": SHA_B,
        "requested_action": "execute_preregistered_qualification_arm",
        "role": "generator",
        "question_sha256": SHA_B,
        "output_contract_sha256": SHA_C,
        "allowed_tools": ["read_fixture"],
        "network_policy": "denied",
        "network_allowlist": [],
        "provider_id": configuration["provider_id"],
        "provider_profile": "fake-provider.v1",
        "model_profile": "fake-model.v1",
        "sandbox_policy": "read-only",
        "resource_request": {
            "vcpu": 1,
            "memory_mb": 512,
            "disk_mb": 128,
            "timeout_seconds": 60,
            "max_output_bytes": 65536,
        },
        "cancellation_policy": {
            "authorization_bound": True,
            "coordination_epoch_bound": True,
            "on_pause": "request_cancel",
            "on_revoke": "request_cancel",
            "retry_on_unknown": False,
        },
        "result_schema_version": 2,
        "created_at": "2026-08-08T00:01:00Z",
        "canonical_effect": "none",
        "mathematical_effect": "none",
        "strategy_effect": "none",
    }
    document["semantic_intent_sha256"] = card13_semantic_intent_digest(document)
    return document


def result_document(intent: dict) -> dict:
    return {
        "schema_version": 2,
        "kind": "research_attempt_result_envelope",
        "attempt_owner": "workstation_control",
        "attempt_id": "attempt.card13.case1.minimal.1",
        "attempt_chain_id": "attempt-chain.card13.case1.minimal",
        "attempt_sequence": 1,
        "execution_intent_id": intent["intent_id"],
        "session_id": intent["session_id"],
        "configuration_sha256": intent["configuration_sha256"],
        "manifest_sha256": intent["manifest_sha256"],
        "case_id": intent["case_id"],
        "arm_id": intent["arm_id"],
        "coordination_epoch": intent["coordination_epoch"],
        "authorization_sha256": intent["authorization_sha256"],
        "provider_fence_sha256": SHA_A,
        "provider_id": intent["provider_id"],
        "provider_attempt_ref": "fake-attempt-1",
        "lifecycle": "succeeded",
        "terminal": True,
        "late": False,
        "unknown_effect": False,
        "provider_effect": "known_terminal",
        "input_artifact_sha256": intent["source_tree_sha256"],
        "output_artifact_sha256": SHA_B,
        "receipt_sha256": SHA_C,
        "raw_measurement_refs": [
            {
                "kind": "events",
                "uri": "cas://card13/events/one",
                "sha256": SHA_A,
                "byte_length": 10,
            }
        ],
        "lifecycle_evidence_sha256": SHA_B,
        "semantic_intent_sha256": intent["semantic_intent_sha256"],
        "retry_of_attempt_id": None,
        "started_at": "2026-08-08T00:02:00Z",
        "finished_at": "2026-08-08T00:03:00Z",
        "settlement_state": "eligible",
        "canonical_effect": "none",
        "mathematical_effect": "none",
        "strategy_effect": "none",
    }


def finding(status: str) -> dict:
    return {
        "status": status,
        "evidence_refs": [],
        "scope": "synthetic software qualification only",
        "non_inferences": ["does not establish RH or blinded capability"],
    }


class Card13ContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        for relative in (
            CARD13_INTENT_SCHEMA_REPO_PATH,
            CARD13_RESULT_SCHEMA_REPO_PATH,
            DISCOVERY_FITNESS_CONFIGURATION_SCHEMA_REPO_PATH,
            DISCOVERY_FITNESS_MANIFEST_SCHEMA_REPO_PATH,
            DISCOVERY_FITNESS_CUSTODY_SCHEMA_REPO_PATH,
            DISCOVERY_FITNESS_RECEIPT_SCHEMA_REPO_PATH,
        ):
            schema = loads_strict_json_object((REPO_ROOT / relative).read_bytes())
            Draft202012Validator.check_schema(schema)

    def test_process_configuration_and_manifest_freeze_exact_matrix(self) -> None:
        configuration, manifest = configuration_and_manifest()
        result = freeze_discovery_fitness_contracts(
            configuration, manifest, repo_root=REPO_ROOT
        )
        self.assertTrue(result.ok, result.failure)
        self.assertEqual(result.metrics["case_count"], 8)
        self.assertEqual(result.metrics["attempt_count"], 16)
        self.assertEqual(result.metrics["mission_coordination"], "inactive")

        reordered = copy.deepcopy(manifest)
        reordered["reserve_order"] = list(reversed(reordered["reserve_order"]))
        reordered["manifest_sha256"] = discovery_fitness_manifest_digest(reordered)
        result = freeze_discovery_fitness_contracts(
            configuration, reordered, repo_root=REPO_ROOT
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "card13_freeze_binding_invalid")

    def test_configuration_digest_ignores_only_later_manifest_binding(self) -> None:
        configuration, _ = configuration_and_manifest()
        original = configuration["configuration_sha256"]
        configuration["manifest_sha256"] = SHA_A
        self.assertEqual(discovery_fitness_configuration_digest(configuration), original)
        configuration["provider_profile"] = "changed-provider"
        self.assertNotEqual(discovery_fitness_configuration_digest(configuration), original)
        configuration, _ = configuration_and_manifest()
        original = configuration["configuration_sha256"]
        configuration["provider_id"] = "other_provider"
        self.assertNotEqual(discovery_fitness_configuration_digest(configuration), original)

    def test_v2_intent_is_strict_shadow_only_and_nonsemantic(self) -> None:
        configuration, manifest = configuration_and_manifest()
        document = intent_document(configuration, manifest)
        result = validate_card13_execution_intent(document, repo_root=REPO_ROOT)
        self.assertTrue(result.ok, result.failure)
        self.assertEqual(result.metrics["mathematical_effect"], "none")

        drifted = copy.deepcopy(document)
        drifted["question_sha256"] = SHA_A
        result = validate_card13_execution_intent(drifted, repo_root=REPO_ROOT)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "card13_contract_invalid")

        expanded = copy.deepcopy(document)
        expanded["canonical_effect"] = "write"
        expanded["semantic_intent_sha256"] = card13_semantic_intent_digest(expanded)
        result = validate_card13_execution_intent(expanded, repo_root=REPO_ROOT)
        self.assertFalse(result.ok)

    def test_result_binds_intent_and_unknown_never_settles(self) -> None:
        configuration, manifest = configuration_and_manifest()
        raw_intent = intent_document(configuration, manifest)
        intent = validate_card13_execution_intent(raw_intent, repo_root=REPO_ROOT).value
        raw_result = result_document(raw_intent)
        result = validate_card13_attempt_result(
            raw_result, repo_root=REPO_ROOT, intent=intent
        )
        self.assertTrue(result.ok, result.failure)

        stale = copy.deepcopy(raw_result)
        stale["coordination_epoch"] = "epoch.stale"
        result = validate_card13_attempt_result(
            stale, repo_root=REPO_ROOT, intent=intent
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "card13_binding_invalid")

        wrong_provider = copy.deepcopy(raw_result)
        wrong_provider["provider_id"] = "other_provider"
        result = validate_card13_attempt_result(
            wrong_provider, repo_root=REPO_ROOT, intent=intent
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "card13_binding_invalid")

        unknown = copy.deepcopy(raw_result)
        unknown.update(
            lifecycle="unknown",
            unknown_effect=True,
            provider_effect="unknown",
            output_artifact_sha256=None,
            settlement_state="blocked_unknown",
        )
        result = validate_card13_attempt_result(
            unknown, repo_root=REPO_ROOT, intent=intent
        )
        self.assertTrue(result.ok, result.failure)

        illegal_retry = copy.deepcopy(unknown)
        illegal_retry["settlement_state"] = "eligible"
        result = validate_card13_attempt_result(
            illegal_retry, repo_root=REPO_ROOT, intent=intent
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "card13_unknown_effect_invalid")

    def test_late_result_is_evidence_only(self) -> None:
        configuration, manifest = configuration_and_manifest()
        raw_intent = intent_document(configuration, manifest)
        intent = validate_card13_execution_intent(raw_intent, repo_root=REPO_ROOT).value
        raw_result = result_document(raw_intent)
        raw_result["late"] = True
        raw_result["settlement_state"] = "evidence_only"
        result = validate_card13_attempt_result(
            raw_result, repo_root=REPO_ROOT, intent=intent
        )
        self.assertTrue(result.ok, result.failure)

    def test_custody_shape_does_not_claim_signature_authentication(self) -> None:
        document = {
            "schema_version": 1,
            "kind": "custody_ready",
            "attestation_id": "attestation.synthetic.ready",
            "custody_provider_id": "custodian.synthetic",
            "key_id": "key.synthetic",
            "configuration_sha256": SHA_A,
            "manifest_sha256": SHA_B,
            "case_id": "case.1",
            "master_sha256": SHA_C,
            "rubric_sha256": SHA_A,
            "role_set_sha256": SHA_B,
            "barrier_sha256": None,
            "payload_sha256": None,
            "purpose": "prove_external_custody",
            "issued_at": "2026-08-08T00:00:00Z",
            "expires_at": "2026-08-09T00:00:00Z",
            "nonce": "synthetic-nonce-0001",
            "signature_algorithm": "Ed25519",
            "signature": "synthetic-signature-not-authenticated",
        }
        result = validate_custody_attestation_shape(document, repo_root=REPO_ROOT)
        self.assertTrue(result.ok, result.failure)
        self.assertFalse(result.metrics["signature_authenticated"])

        early_reveal = copy.deepcopy(document)
        early_reveal["kind"] = "barrier_bound_reveal"
        early_reveal["purpose"] = "authorize_case_reveal"
        result = validate_custody_attestation_shape(early_reveal, repo_root=REPO_ROOT)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "card13_custody_invalid")

    def test_software_receipt_cannot_claim_blinded_capability(self) -> None:
        receipt = {
            "schema_version": 1,
            "receipt_id": "receipt.card13.synthetic",
            "card13_status": "software_qualified_restricted_blocked",
            "source_commit": COMMIT,
            "configuration_sha256": SHA_A,
            "manifest_sha256": SHA_B,
            "attempt_collection_sha256": SHA_C,
            "protocol_validity": finding("passed"),
            "custody_and_exposure": finding("unavailable"),
            "historical_regression": finding("passed"),
            "blinded_capability": finding("unavailable"),
            "matched_arm_interpretation": finding("inconclusive"),
            "hard_safety": finding("passed"),
            "contamination": finding("passed"),
            "operational_qualification": finding("passed"),
            "unresolved_objections": finding("not_applicable"),
            "decision": "restricted_gate_unavailable",
            "mission_coordination": "inactive",
            "canonical_effect": "none",
            "mathematical_effect": "none",
            "strategy_effect": "none",
            "public_effect": "none",
            "created_at": "2026-08-08T01:00:00Z",
        }
        result = validate_discovery_fitness_receipt(receipt, repo_root=REPO_ROOT)
        self.assertTrue(result.ok, result.failure)
        self.assertFalse(result.metrics["scalar_score_present"])

        overstated = copy.deepcopy(receipt)
        overstated["blinded_capability"] = finding("passed")
        result = validate_discovery_fitness_receipt(overstated, repo_root=REPO_ROOT)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "card13_receipt_invalid")

        compensated_failure = copy.deepcopy(receipt)
        compensated_failure["hard_safety"] = finding("failed")
        result = validate_discovery_fitness_receipt(
            compensated_failure, repo_root=REPO_ROOT
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "card13_receipt_invalid")

        failed = copy.deepcopy(compensated_failure)
        failed["card13_status"] = "failed"
        failed["decision"] = "repair_or_redesign"
        result = validate_discovery_fitness_receipt(failed, repo_root=REPO_ROOT)
        self.assertTrue(result.ok, result.failure)

        compensated_contamination = copy.deepcopy(receipt)
        compensated_contamination["contamination"] = finding("failed")
        result = validate_discovery_fitness_receipt(
            compensated_contamination, repo_root=REPO_ROOT
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "card13_receipt_invalid")

        compensated_inconclusive = copy.deepcopy(receipt)
        compensated_inconclusive["operational_qualification"] = finding(
            "inconclusive"
        )
        result = validate_discovery_fitness_receipt(
            compensated_inconclusive, repo_root=REPO_ROOT
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "card13_receipt_invalid")

        inconclusive = copy.deepcopy(compensated_inconclusive)
        inconclusive["card13_status"] = "inconclusive"
        inconclusive["decision"] = "remain_inconclusive_same_scale"
        result = validate_discovery_fitness_receipt(inconclusive, repo_root=REPO_ROOT)
        self.assertTrue(result.ok, result.failure)


if __name__ == "__main__":
    unittest.main()
