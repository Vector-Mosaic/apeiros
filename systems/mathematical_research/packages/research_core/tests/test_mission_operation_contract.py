from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.mission_operation_contract import (  # noqa: E402
    CHECKPOINT,
    INTERPRET_MATERIAL,
    MISSION_OPERATION_CONTRACT_SCHEMA_VERSION,
    MISSION_OPERATION_ORDER,
    MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
    MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
    MissionOperationContractError,
    ORIENT,
    RECORD_CONTEXT,
    RECORD_STRATEGY,
    RETRIEVE,
    mission_operation,
    mission_operation_contract,
    mission_operation_contract_sha256,
    parse_semantic_request_bytes,
    project_cli_operations,
    project_model_operations,
    project_operation_capabilities,
    semantic_request_schema,
    validate_semantic_request,
    validate_semantic_result,
)
from research_core.mission_model import STRATEGY_READY_SESSION_FUNCTIONS  # noqa: E402
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.research_semantics import (  # noqa: E402
    AttentionTransition,
    StrategyDecisionClass,
)


def _request(operation: str, input_value: dict[str, object]) -> dict[str, object]:
    return {
        "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
        "operation": operation,
        "input": input_value,
    }


class MissionOperationContractTests(unittest.TestCase):
    def test_one_owner_has_exactly_six_distinct_capabilities(self) -> None:
        self.assertEqual(
            MISSION_OPERATION_ORDER,
            (
                ORIENT,
                RETRIEVE,
                RECORD_STRATEGY,
                RECORD_CONTEXT,
                INTERPRET_MATERIAL,
                CHECKPOINT,
            ),
        )
        contract = deep_thaw(mission_operation_contract())
        self.assertEqual(
            contract["schema_version"], MISSION_OPERATION_CONTRACT_SCHEMA_VERSION
        )
        self.assertEqual(
            [item["operation"] for item in contract["operations"]],
            list(MISSION_OPERATION_ORDER),
        )
        self.assertRegex(mission_operation_contract_sha256(), r"^[0-9a-f]{64}$")

    def test_model_cli_and_capability_projections_share_exact_branches(self) -> None:
        model = deep_thaw(project_model_operations())
        cli = deep_thaw(project_cli_operations())
        capabilities = deep_thaw(project_operation_capabilities())
        self.assertEqual(model["contract_sha256"], cli["contract_sha256"])
        self.assertEqual(model["contract_sha256"], capabilities["contract_sha256"])
        self.assertEqual(model["allowed_operations"], list(MISSION_OPERATION_ORDER))
        self.assertEqual(
            [item["operation"] for item in cli["verbs"]], list(MISSION_OPERATION_ORDER)
        )
        for operation, model_branch in zip(
            MISSION_OPERATION_ORDER, model["input_schema"]["oneOf"], strict=True
        ):
            self.assertEqual(model_branch, deep_thaw(semantic_request_schema(operation)))
            self.assertEqual(
                capabilities["operations"][operation]["effect_class"],
                mission_operation(operation)["effect"]["class"],
            )

    def test_record_strategy_projection_carries_executive_semantics_only(self) -> None:
        branch = deep_thaw(semantic_request_schema(RECORD_STRATEGY))
        strategy = branch["properties"]["input"]
        self.assertEqual(
            set(strategy["properties"]),
            {
                "strategy_handle",
                "decision_class",
                "attention_transition",
                "attention_state",
                "selected_action",
                "selected_ready_unit",
                "exact_no_unit_reason",
                "concise_rationale",
                "evidence_basis",
                "eligibility_frontier",
                "successor_mapping",
            },
        )
        self.assertEqual(
            set(strategy["required"]), set(strategy["properties"])
        )
        self.assertEqual(
            strategy["properties"]["decision_class"]["enum"],
            [item.value for item in StrategyDecisionClass],
        )
        self.assertEqual(
            strategy["properties"]["attention_transition"]["enum"],
            [item.value for item in AttentionTransition],
        )
        selected = strategy["properties"]["selected_ready_unit"]["oneOf"][0]
        self.assertEqual(
            set(selected["properties"]),
            {
                "unit_kind",
                "exact_reference",
                "question",
                "decisive_discriminator",
                "expected_decision_consequence",
                "stop_or_reconsideration_condition",
            },
        )
        self.assertEqual(
            set(selected["properties"]["unit_kind"]["enum"]),
            {item.value for item in STRATEGY_READY_SESSION_FUNCTIONS},
        )
        serialized = json.dumps(strategy, sort_keys=True)
        for owner_fact in (
            "strategy_id",
            "branch_revision",
            "branch_fingerprint_sha256",
            "output_contract_sha256",
            "resolution_requirement_ref",
            "issued_at",
        ):
            self.assertNotIn(owner_fact, serialized)

        semantic_input = {
            "strategy_handle": "strategy:main-line",
            "decision_class": "ordinary_continuation",
            "attention_transition": "continue",
            "attention_state": "active",
            "selected_action": "test the next discriminating implication",
            "selected_ready_unit": {
                "unit_kind": "branch_generation",
                "exact_reference": "ready-unit:next-discriminator",
                "question": "Does the implication survive the normalized case?",
                "decisive_discriminator": "the normalized case either closes or fails",
                "expected_decision_consequence": "continue or reject this line",
                "stop_or_reconsideration_condition": "stop if normalization fails",
            },
            "exact_no_unit_reason": None,
            "concise_rationale": "This is the current decision frontier.",
            "evidence_basis": [],
            "eligibility_frontier": [],
            "successor_mapping": None,
        }
        request = _request(RECORD_STRATEGY, semantic_input)
        self.assertEqual(deep_thaw(validate_semantic_request(request)), request)
        del semantic_input["strategy_handle"]
        with self.assertRaises(MissionOperationContractError) as missing:
            validate_semantic_request(_request(RECORD_STRATEGY, semantic_input))
        self.assertEqual(missing.exception.code, "mission_operation_request_invalid")

    def test_subset_can_omit_but_cannot_redefine_or_reorder_branches(self) -> None:
        selected = (CHECKPOINT, ORIENT, RECORD_CONTEXT)
        subset_model = deep_thaw(project_model_operations(selected))
        full_model = deep_thaw(project_model_operations())
        self.assertEqual(
            subset_model["allowed_operations"], [ORIENT, RECORD_CONTEXT, CHECKPOINT]
        )
        full = dict(
            zip(
                full_model["allowed_operations"],
                full_model["input_schema"]["oneOf"],
                strict=True,
            )
        )
        for operation, branch in zip(
            subset_model["allowed_operations"],
            subset_model["input_schema"]["oneOf"],
            strict=True,
        ):
            self.assertEqual(branch, full[operation])
        with self.assertRaisesRegex(MissionOperationContractError, "duplicate-free"):
            project_model_operations((ORIENT, ORIENT))
        with self.assertRaisesRegex(MissionOperationContractError, "Unsupported"):
            project_cli_operations(("invented",))

    def test_strict_json_rejects_duplicate_keys_and_nonfinite_values(self) -> None:
        duplicate = (
            '{"schema_version":"%s","operation":"orient",'
            '"input":{"focus_question":null,"focus_question":"x"}}'
            % MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION
        ).encode()
        with self.assertRaisesRegex(MissionOperationContractError, "duplicate JSON key"):
            parse_semantic_request_bytes(duplicate)
        nonfinite = duplicate.replace(
            b'{"focus_question":null,"focus_question":"x"}', b'{"focus_question":NaN}'
        )
        with self.assertRaisesRegex(MissionOperationContractError, "non-finite"):
            parse_semantic_request_bytes(nonfinite)

    def test_closed_request_and_recursive_owner_fact_rejection_precede_effect(self) -> None:
        valid = _request(ORIENT, {"focus_question": None})
        self.assertEqual(deep_thaw(validate_semantic_request(valid)), valid)
        with self.assertRaises(MissionOperationContractError) as unknown:
            validate_semantic_request({**valid, "extra": "not allowed"})
        self.assertEqual(unknown.exception.code, "mission_operation_request_invalid")

        forbidden_values = [
            {"command_id": "caller-command"},
            {"nested": {"goal_thread_id": "thread.1"}},
            {"nested": [{"output_sha256": "0" * 64}]},
            {"content_base64": "QQ=="},
            {"observed_at": "2026-08-13T00:00:00Z"},
        ]
        for forbidden in forbidden_values:
            with self.subTest(forbidden=forbidden):
                request = _request(ORIENT, {"focus_question": None})
                request["input"] = {"focus_question": None, **forbidden}
                with self.assertRaises(MissionOperationContractError) as caught:
                    validate_semantic_request(request)
                self.assertEqual(
                    caught.exception.code, "mission_operation_owner_fact_forbidden"
                )

    def test_effect_error_and_owner_fact_metadata_are_exact(self) -> None:
        for operation in MISSION_OPERATION_ORDER:
            item = mission_operation(operation)
            self.assertEqual(item["effect"]["canonical"], "none")
            self.assertEqual(item["effect"]["public"], "none")
            self.assertEqual(item["effect"]["provider"], "none")
            self.assertTrue(item["owner_fact_injection"])
            self.assertNotIn("semantic_input", item["owner_fact_injection"])
            self.assertEqual(
                {entry["failure_scope"] for entry in item["errors"]}.intersection(
                    {"call", "operation", "goal", "mission"}
                ),
                {entry["failure_scope"] for entry in item["errors"]},
            )

    def test_readable_results_accept_text_and_reject_encoded_mechanics(self) -> None:
        result = {
            "schema_version": MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
            "operation": RETRIEVE,
            "status": "completed",
            "result": {
                "purpose": "Read exact material.",
                "items": [
                    {
                        "handle": "evidence.1",
                        "kind": "worker_output",
                        "title": "Exact obstruction",
                        "readable_content": "The proposed inequality fails at n=3.",
                        "completeness": "complete",
                    }
                ],
            },
            "error": None,
        }
        self.assertEqual(deep_thaw(validate_semantic_result(RETRIEVE, result)), result)
        encoded = json.loads(json.dumps(result))
        encoded["result"]["items"][0]["content_base64"] = "QQ=="
        with self.assertRaises(MissionOperationContractError) as caught:
            validate_semantic_result(RETRIEVE, encoded)
        self.assertEqual(caught.exception.code, "mission_operation_result_invalid")

        empty_search = json.loads(json.dumps(result))
        empty_search["result"]["purpose"] = "No authorized material matched."
        empty_search["result"]["items"] = []
        self.assertEqual(
            deep_thaw(validate_semantic_result(RETRIEVE, empty_search)),
            empty_search,
        )

    def test_interpretation_is_one_retryable_evidence_lineage_per_call(self) -> None:
        schema = deep_thaw(semantic_request_schema(INTERPRET_MATERIAL))
        handles = schema["properties"]["input"]["properties"][
            "captured_material_handles"
        ]
        self.assertEqual(handles["minItems"], 1)
        self.assertEqual(handles["maxItems"], 1)
        plural = _request(
            INTERPRET_MATERIAL,
            {
                "captured_material_handles": ["capture:first", "capture:second"],
                "subject": "Reject a cross-lineage interpretation request.",
                "scope": "Two unrelated captured outputs.",
                "strength": "heuristic",
                "limitations": [],
                "non_inferences": [],
                "dependencies": [],
                "mission_significance": "No partial semantic write is allowed.",
                "resulting_decision": None,
            },
        )
        with self.assertRaises(MissionOperationContractError) as caught:
            validate_semantic_request(plural)
        self.assertEqual(caught.exception.code, "mission_operation_request_invalid")
        errors = {
            item["code"]: item
            for item in mission_operation(INTERPRET_MATERIAL)["errors"]
        }
        self.assertEqual(
            errors["mission_authorization_expired"]["failure_scope"],
            "operation",
        )

if __name__ == "__main__":
    unittest.main()
