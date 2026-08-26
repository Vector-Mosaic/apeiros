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
    MISSION_MODEL_USAGE_OPERATION,
    MISSION_OPERATION_CONTRACT_SCHEMA_VERSION,
    MISSION_OPERATION_ORDER,
    MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
    MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
    MissionOperationContractError,
    ORIENT,
    RECORD_BRANCH,
    RECORD_CANDIDATE,
    RECORD_CONTEXT,
    RECORD_STRATEGY,
    RETRIEVE,
    SYNTHESIZE,
    mission_operation,
    mission_operation_contract,
    parse_semantic_request_bytes,
    project_cli_operations,
    project_model_operations,
    project_model_usage,
    project_operation_capabilities,
    semantic_request_schema,
    validate_semantic_request,
    validate_semantic_result,
)
from research_core.research_model import deep_thaw  # noqa: E402


def _request(operation: str, input_value: dict[str, object]) -> dict[str, object]:
    return {
        "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
        "operation": operation,
        "input": input_value,
    }


class MissionOperationContractTests(unittest.TestCase):
    def test_one_owner_has_exactly_nine_distinct_capabilities(self) -> None:
        self.assertEqual(
            MISSION_OPERATION_ORDER,
            (
                ORIENT,
                RETRIEVE,
                RECORD_CONTEXT,
                INTERPRET_MATERIAL,
                RECORD_CANDIDATE,
                RECORD_BRANCH,
                SYNTHESIZE,
                RECORD_STRATEGY,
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

    def test_model_cli_and_capability_projections_share_exact_branches(self) -> None:
        model = deep_thaw(project_model_operations())
        cli = deep_thaw(project_cli_operations())
        capabilities = deep_thaw(project_operation_capabilities())
        self.assertEqual(model["allowed_operations"], list(MISSION_OPERATION_ORDER))
        self.assertEqual(
            [item["operation"] for item in cli["verbs"]], list(MISSION_OPERATION_ORDER)
        )
        front_door = model["input_schema"]
        self.assertNotIn("oneOf", front_door)
        self.assertEqual(
            set(front_door["properties"]), {"operation", "input"}
        )
        self.assertNotIn("schema_version", front_door["properties"])
        self.assertEqual(
            front_door["properties"]["operation"]["enum"],
            [MISSION_MODEL_USAGE_OPERATION, *MISSION_OPERATION_ORDER],
        )
        self.assertEqual(
            model["semantic_request_schema_version"],
            MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
        )
        usage = model["usage"]
        self.assertEqual(usage["index"], deep_thaw(project_model_usage()))
        self.assertEqual(
            list(usage["operation_guides"]), list(MISSION_OPERATION_ORDER)
        )
        for operation in MISSION_OPERATION_ORDER:
            guide = usage["operation_guides"][operation]
            owner_schema = deep_thaw(semantic_request_schema(operation))
            self.assertEqual(
                guide["input_schema"], owner_schema["properties"]["input"]
            )
            self.assertEqual(guide["purpose"], mission_operation(operation)["purpose"])
            self.assertGreaterEqual(len(guide["examples"]), 1)
            for example in guide["examples"]:
                model_call = example["call"]
                accepted = validate_semantic_request(
                    {
                        "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
                        **model_call,
                    }
                )
                self.assertEqual(
                    deep_thaw(accepted)["operation"], operation
                )
            self.assertEqual(
                capabilities["operations"][operation]["effect_class"],
                mission_operation(operation)["effect"]["class"],
            )
        self.assertIn("zero-effect usage", front_door["description"])
        self.assertIn("Every non-usage operation", front_door["description"])
        self.assertIn(
            "exact returned child-thread id", mission_operation(RETRIEVE)["purpose"]
        )
        self.assertIn(
            "question-shaped Context may ground several workers",
            mission_operation(RECORD_CONTEXT)["purpose"],
        )
        self.assertIn(
            "One Evidence meaning may cite several capture scopes",
            mission_operation(INTERPRET_MATERIAL)["purpose"],
        )
        self.assertIn(
            "owner material changes the decision",
            mission_operation(RECORD_STRATEGY)["purpose"],
        )

    def test_record_strategy_projection_carries_executive_semantics_only(self) -> None:
        branch = deep_thaw(semantic_request_schema(RECORD_STRATEGY))
        strategy = branch["properties"]["input"]
        self.assertEqual(
            set(strategy["properties"]),
            {
                "mission_continuation",
                "integrated_comparison",
                "causal_inputs",
                "serious_opportunities",
                "selected_bets",
                "attention_actions",
                "context_treatment",
                "creativity_treatment",
                "reconsideration_conditions",
                "reversal_conditions",
                "revival_conditions",
                "owner_refs",
            },
        )
        self.assertEqual(
            set(strategy["required"]),
            {
                "mission_continuation",
                "integrated_comparison",
                "reconsideration_conditions",
            },
        )
        selected_bet = strategy["properties"]["selected_bets"]["items"]
        self.assertNotIn("formal_request", selected_bet["required"])
        formal_request = selected_bet["properties"]["formal_request"]
        self.assertEqual(
            set(formal_request["properties"]), {"purpose", "context"}
        )
        self.assertEqual(
            set(formal_request["required"]), {"purpose", "context"}
        )
        serialized = json.dumps(strategy, sort_keys=True)
        for owner_fact in (
            "strategy_id",
            "branch_revision",
            "output_contract_sha256",
            "resolution_requirement_ref",
            "issued_at",
        ):
            self.assertNotIn(owner_fact, serialized)

        semantic_input = {
            "mission_continuation": "continue",
            "integrated_comparison": (
                "The obstruction branch has a sharper discriminator than the "
                "available contour-transfer branch."
            ),
            "reconsideration_conditions": [
                {
                    "condition": (
                        "Reconsider when the obstruction survives the normalized test."
                    )
                }
            ],
            "selected_bets": [
                {
                    "bet": "falsify the normalized local-kernel route",
                    "discriminator": "find one exact sign-changing input",
                    "formal_request": {
                        "purpose": "targeted_falsification",
                        "context": {
                            "id": "context:normalized-local-kernel",
                            "role": "formal_attempt_context",
                        },
                    },
                }
            ],
        }
        request = _request(RECORD_STRATEGY, semantic_input)
        self.assertEqual(deep_thaw(validate_semantic_request(request)), request)
        without_formal_request = json.loads(json.dumps(semantic_input))
        del without_formal_request["selected_bets"][0]["formal_request"]
        self.assertEqual(
            deep_thaw(
                validate_semantic_request(
                    _request(RECORD_STRATEGY, without_formal_request)
                )
            ),
            _request(RECORD_STRATEGY, without_formal_request),
        )
        for invalid_request in (
            {
                "purpose": "open_ended_research",
                "context": {
                    "id": "context:normalized-local-kernel",
                    "role": "formal_attempt_context",
                },
            },
            {
                "purpose": "targeted_verification",
                "context": {
                    "id": "context:normalized-local-kernel",
                    "role": "formal_attempt_context",
                },
                "timeout": 60,
            },
        ):
            invalid = json.loads(json.dumps(semantic_input))
            invalid["selected_bets"][0]["formal_request"] = invalid_request
            with self.subTest(formal_request=invalid_request):
                with self.assertRaises(MissionOperationContractError) as rejected:
                    validate_semantic_request(_request(RECORD_STRATEGY, invalid))
                self.assertEqual(
                    rejected.exception.code, "mission_operation_request_invalid"
                )
        semantic_input["mission_continuation"] = "later"
        with self.assertRaises(MissionOperationContractError) as continuation:
            validate_semantic_request(_request(RECORD_STRATEGY, semantic_input))
        self.assertEqual(
            continuation.exception.code, "mission_operation_request_invalid"
        )
        semantic_input["mission_continuation"] = "continue"
        del semantic_input["integrated_comparison"]
        with self.assertRaises(MissionOperationContractError) as missing:
            validate_semantic_request(_request(RECORD_STRATEGY, semantic_input))
        self.assertEqual(missing.exception.code, "mission_operation_request_invalid")

    def test_productive_owner_inputs_are_sparse_and_have_no_research_budgets(self) -> None:
        candidate = {
            "candidate_id": "candidate:local-obstruction",
            "proposal_kind": "lemma",
            "exact_statement": "The normalized obstruction is positive at n=3.",
            "standing": {
                "status": "open",
                "basis": "The exact finite calculation has not been generalized.",
            },
        }
        branch = {
            "branch_id": "branch:normalized-obstruction",
            "question": "Does the sign obstruction persist after normalization?",
            "leverage_fingerprint": "A surviving sign defect rules out this route.",
            "target_hook": "candidate:local-obstruction",
        }
        self.assertEqual(
            deep_thaw(
                validate_semantic_request(_request(RECORD_CANDIDATE, candidate))
            ),
            _request(RECORD_CANDIDATE, candidate),
        )
        self.assertEqual(
            deep_thaw(validate_semantic_request(_request(RECORD_BRANCH, branch))),
            _request(RECORD_BRANCH, branch),
        )

        serialized = json.dumps(
            {
                operation: deep_thaw(semantic_request_schema(operation))
                for operation in MISSION_OPERATION_ORDER
            },
            sort_keys=True,
        )
        for arbitrary_limit in (
            "token_budget",
            "time_budget",
            "max_workers",
            "worker_quota",
            "tool_cap",
            "objective_cap",
            "payload_cap",
            "timeout",
            "deadline",
            '"score"',
            '"rank"',
        ):
            self.assertNotIn(arbitrary_limit, serialized)

    def test_synthesis_can_record_zero_or_partially_accepted_consequences(self) -> None:
        semantic_input = {
            "relation_question": "Do these two obstructions compose?",
            "inputs": [
                {"id": "evidence:first", "role": "premise"},
                {"id": "candidate:second", "role": "comparison"},
            ],
            "compatibility_analysis": "They share the same normalization.",
            "derivation_or_incompatibility": "No further consequence is justified yet.",
            "scope": "The two exact interpreted inputs only.",
            "strength": "heuristic",
            "edge_survival": "The shared normalization edge survives.",
            "consequences": [],
        }
        request = _request(SYNTHESIZE, semantic_input)
        self.assertEqual(deep_thaw(validate_semantic_request(request)), request)

        one_input = json.loads(json.dumps(request))
        one_input["input"]["inputs"] = one_input["input"]["inputs"][:1]
        with self.assertRaises(MissionOperationContractError) as caught:
            validate_semantic_request(one_input)
        self.assertEqual(caught.exception.code, "mission_operation_request_invalid")

        result = {
            "schema_version": MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
            "operation": SYNTHESIZE,
            "status": "completed",
            "result": {
                "records": [
                    {
                        "record_id": "evidence:derived",
                        "revision": 1,
                        "semantic_summary": "One consequence survived.",
                    }
                ],
                "rejections": [
                    {
                        "consequence_index": 1,
                        "message": "The candidate consequence overclaimed its scope.",
                    }
                ],
                "semantic_summary": "Each stated consequence was handled independently.",
            },
            "error": None,
        }
        self.assertEqual(deep_thaw(validate_semantic_result(SYNTHESIZE, result)), result)

    def test_checkpoint_has_no_model_authored_disposition(self) -> None:
        request = _request(CHECKPOINT, {})
        self.assertEqual(deep_thaw(validate_semantic_request(request)), request)
        for removed_field in ("disposition", "summary", "carried", "next_focus"):
            with self.subTest(removed_field=removed_field):
                with self.assertRaises(MissionOperationContractError) as caught:
                    validate_semantic_request(
                        _request(CHECKPOINT, {removed_field: "model-authored control"})
                    )
                self.assertEqual(
                    caught.exception.code, "mission_operation_request_invalid"
                )

    def test_checkpoint_result_is_only_identity_and_factual_epoch_closure(self) -> None:
        result = {
            "schema_version": MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
            "operation": CHECKPOINT,
            "status": "completed",
            "result": {
                "checkpoint_id": "checkpoint:abc",
                "executive_epoch_id": "epoch:abc",
                "state": "checkpointed",
            },
            "error": None,
        }
        self.assertEqual(
            deep_thaw(validate_semantic_result(CHECKPOINT, result)), result
        )
        copied_meaning = deep_thaw(result)
        copied_meaning["result"]["semantic_summary"] = "receipt prose"
        with self.assertRaises(MissionOperationContractError):
            validate_semantic_result(CHECKPOINT, copied_meaning)

    def test_subset_can_omit_but_cannot_redefine_or_reorder_branches(self) -> None:
        selected = (CHECKPOINT, ORIENT, RECORD_CONTEXT)
        subset_model = deep_thaw(project_model_operations(selected))
        full_model = deep_thaw(project_model_operations())
        self.assertEqual(
            subset_model["allowed_operations"], [ORIENT, RECORD_CONTEXT, CHECKPOINT]
        )
        self.assertEqual(
            subset_model["input_schema"]["properties"]["operation"]["enum"],
            [MISSION_MODEL_USAGE_OPERATION, ORIENT, RECORD_CONTEXT, CHECKPOINT],
        )
        self.assertEqual(
            list(subset_model["usage"]["operation_guides"]),
            [ORIENT, RECORD_CONTEXT, CHECKPOINT],
        )
        for operation in subset_model["allowed_operations"]:
            self.assertEqual(
                subset_model["usage"]["operation_guides"][operation],
                full_model["usage"]["operation_guides"][operation],
            )
        with self.assertRaises(MissionOperationContractError) as caught:
            project_model_usage(selected, for_operation=RETRIEVE)
        self.assertEqual(caught.exception.location, "$.input.for_operation")
        with self.assertRaisesRegex(MissionOperationContractError, "duplicate-free"):
            project_model_operations((ORIENT, ORIENT))
        with self.assertRaisesRegex(MissionOperationContractError, "Unsupported"):
            project_cli_operations(("invented",))

    def test_strict_json_rejects_duplicate_keys_and_nonfinite_values(self) -> None:
        duplicate = (
            '{"schema_version":"%s","operation":"orient",'
            '"input":{"unexpected":null,"unexpected":"x"}}'
            % MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION
        ).encode()
        with self.assertRaisesRegex(MissionOperationContractError, "duplicate JSON key"):
            parse_semantic_request_bytes(duplicate)
        nonfinite = duplicate.replace(
            b'{"unexpected":null,"unexpected":"x"}', b'{"unexpected":NaN}'
        )
        with self.assertRaisesRegex(MissionOperationContractError, "non-finite"):
            parse_semantic_request_bytes(nonfinite)

    def test_closed_request_and_recursive_owner_fact_rejection_precede_effect(self) -> None:
        valid = _request(ORIENT, {})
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
                request = _request(ORIENT, {})
                request["input"] = forbidden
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
                        "id": "evidence:evidence.1",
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

    def test_interpretation_owns_one_retryable_evidence_head_over_ordered_capture_scopes(
        self,
    ) -> None:
        schema = deep_thaw(semantic_request_schema(INTERPRET_MATERIAL))
        variants = schema["properties"]["input"]["oneOf"]
        properties = variants[0]["properties"]
        self.assertIn("evidence_id", properties)
        self.assertIn("capture_scopes", properties)
        self.assertNotIn("captured_material_id", properties)
        self.assertNotIn("captured_material_ids", properties)
        scope_variants = properties["capture_scopes"]["items"]["oneOf"]
        self.assertEqual(len(scope_variants), 2)
        self.assertIn(
            "captured_material_id",
            scope_variants[0]["properties"],
        )
        adopted_properties = scope_variants[1]["properties"]
        self.assertIn("adopted_root_material", adopted_properties)
        self.assertEqual(
            adopted_properties["adopted_root_material"]["properties"]["channel"],
            {"type": "string", "minLength": 1},
        )
        annotation_properties = variants[1]["properties"]
        self.assertEqual(
            annotation_properties["judgment"]["const"],
            "reviewed_no_current_semantic_delta",
        )
        self.assertEqual(
            annotation_properties["coverage"]["const"],
            "complete_artifact",
        )
        request = _request(
            INTERPRET_MATERIAL,
            {
                "evidence_id": "evidence:evidence.obstruction",
                "capture_scopes": [
                    {
                        "captured_material_id": "capture:capture.first",
                        "artifact_ordinal": 0,
                        "exact_scope": "the complete first artifact",
                        "coverage": "complete_artifact",
                    },
                    {
                        "adopted_root_material": {
                            "channel": "web_search",
                            "content": "The exact source passage used by the root.",
                        },
                        "exact_scope": "the complete adopted source passage",
                        "coverage": "partial_artifact",
                    },
                ],
                "interpretation": "The worker isolated a usable obstruction.",
                "scope": "the stated obstruction in the ordered source scopes",
                "strength": "heuristic",
                "limitations": ["The general case remains open."],
                "significance": "This changes the next experiment.",
            },
        )
        self.assertEqual(deep_thaw(validate_semantic_request(request)), request)
        annotation = _request(
            INTERPRET_MATERIAL,
            {
                "judgment": "reviewed_no_current_semantic_delta",
                "annotation_id": "capture-annotation:neutral-output",
                "captured_material_id": "capture:capture.first",
                "artifact_ordinal": 0,
                "exact_scope": "The complete first artifact.",
                "coverage": "complete_artifact",
                "lifecycle": "active",
            },
        )
        self.assertEqual(
            deep_thaw(validate_semantic_request(annotation)), annotation
        )
        plural = _request(
            INTERPRET_MATERIAL,
            {
                "evidence_id": "evidence:evidence.obstruction",
                "capture_scopes": [
                    {
                        "captured_material_id": "capture:capture.first",
                        "artifact_ordinal": 0,
                        "exact_scope": "the complete first artifact",
                        "coverage": "complete_artifact",
                    }
                ],
                "captured_material_ids": [
                    "capture:capture.first",
                    "capture:capture.second",
                ],
                "interpretation": "Reject a cross-lineage interpretation request.",
                "scope": "the complete captured artifacts",
                "strength": "heuristic",
                "limitations": [],
                "significance": "No partial semantic write is allowed.",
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
