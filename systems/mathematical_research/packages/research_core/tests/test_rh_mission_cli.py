from __future__ import annotations

import importlib.util
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parents[5]
SCRIPT = REPO_ROOT / "scripts" / "tools" / "rh_mission.py"
SPEC = importlib.util.spec_from_file_location("rh_mission_tool", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
TOOL = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = TOOL
SPEC.loader.exec_module(TOOL)


def _request(operation: str, payload: dict[str, object]) -> dict[str, object]:
    return {
        "schema_version": TOOL.MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
        "operation": operation,
        "input": payload,
    }


def _strategy_request() -> dict[str, object]:
    return _request(
        "record_strategy",
        {
            "strategy_handle": "strategy:sign-gap",
            "decision_class": "ordinary_continuation",
            "attention_transition": "continue",
            "attention_state": "active",
            "selected_action": "localize the sign gap",
            "selected_ready_unit": {
                "unit_kind": "falsification",
                "exact_reference": "ready-unit:sign-gap-obstruction",
                "question": "Does the sign bridge survive the exact obstruction?",
                "decisive_discriminator": "the bridge closes or fails exactly",
                "expected_decision_consequence": "continue or reject the bridge",
                "stop_or_reconsideration_condition": "stop at an exact obstruction",
            },
            "exact_no_unit_reason": None,
            "concise_rationale": "It controls the current RH connection.",
            "evidence_basis": [],
            "eligibility_frontier": [],
            "successor_mapping": None,
        },
    )


def _bridge_request(
    action: str,
    payload: dict[str, object],
    *,
    qualification_id: str = "qualification.ga-r6",
    project_id: str = "project.rh",
    mission_id: str = "mission.1",
) -> dict[str, object]:
    return {
        "schema_version": TOOL.MISSION_HOST_BRIDGE_REQUEST_SCHEMA_VERSION,
        "action": action,
        "binding": {
            "qualification_id": qualification_id,
            "project_id": project_id,
            "mission_id": mission_id,
        },
        "payload": payload,
    }


def _epoch_projection(
    *, root_thread_id: str = "thread.root", successor: bool = False
) -> tuple[dict[str, object], str]:
    reference = {
        "kind": "evidence",
        "identity": "evidence.epoch",
        "revision": 1,
        "payload_sha256": "a" * 64,
    }
    handle = TOOL.render_native_context_handle(reference)
    return (
        {
            "state": "open",
            "entry": {
                "document": {
                    "opening_disposition": "revise" if successor else "initial",
                    "goal_thread_id": root_thread_id,
                },
                "evidence_id": reference["identity"],
                "evidence_revision": reference["revision"],
                "evidence_payload_digest": reference["payload_sha256"],
            },
        },
        handle,
    )


def _candidate_causal_graph() -> dict[str, object]:
    return {
        "schema_version": "mathematical_research.gate_a_candidate_causal_graph.v1",
        "qualification_id": "qualification.ga-r6",
        "predecessor": {
            "epoch_handle": "epoch.predecessor",
            "strategy_handles": ["strategy.1"],
            "context_judgment_handles": ["context.1"],
            "investigations": [
                {
                    "child_thread_handle": "thread.investigator.1",
                    "assignment_handle": "assignment.1",
                    "material_handles": ["material.1"],
                },
                {
                    "child_thread_handle": "thread.investigator.2",
                    "assignment_handle": "assignment.2",
                    "material_handles": ["material.2"],
                },
            ],
            "interpretation_handles": ["interpretation.1"],
            "decision_edges": [
                {
                    "interpretation_handle": "interpretation.1",
                    "decision_handle": "strategy.1",
                }
            ],
            "checkpoint_handle": "checkpoint.predecessor",
        },
        "successor": {
            "epoch_handle": "epoch.successor",
            "predecessor_checkpoint_handle": "checkpoint.predecessor",
            "predecessor_transcript_supplied": False,
            "predecessor_workspace_supplied": False,
            "disposition": "revise",
            "disposition_handle": "strategy.successor",
        },
    }


class RhMissionCliTests(unittest.TestCase):
    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

    def _run_bridge(
        self,
        request: dict[str, object],
        facade: object,
        *,
        project_id: str = "project.rh",
        mission_id: str = "mission.1",
    ) -> tuple[int, dict[str, object]]:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "bridge.json"
            path.write_text(json.dumps(request), encoding="utf-8")
            with patch.object(TOOL.MissionInterface, "open", return_value=facade):
                stream = io.StringIO()
                with redirect_stdout(stream):
                    exit_code = TOOL.main(
                        [
                            "host-bridge",
                            "--workspace-root",
                            "C:\\disposable\\gate-a",
                            "--project-id",
                            project_id,
                            "--mission-id",
                            mission_id,
                            "--request",
                            str(path.resolve()),
                            "--format",
                            "json",
                        ]
                    )
        return exit_code, json.loads(stream.getvalue())

    def test_safe_handshake_exposes_only_canonical_semantic_operations(self) -> None:
        no_arg = self._run()
        self.assertEqual(no_arg.returncode, 0, no_arg.stderr)
        self.assertIn("stability: experimental", no_arg.stdout)

        usage = self._run("usage", "--format", "json")
        self.assertEqual(usage.returncode, 0, usage.stderr)
        payload = json.loads(usage.stdout)
        self.assertEqual(payload["schema_version"], "tool_usage.v1")
        self.assertEqual(payload["tool_id"], TOOL.TOOL_ID)
        self.assertEqual(payload["lifecycle"], "noncanonical_runtime")
        self.assertEqual(
            [item["name"] for item in payload["verbs"]],
            [
                "usage",
                "capabilities",
                "owner-genesis",
                "host-bridge",
                "orient",
                "retrieve",
                "record-strategy",
                "record-context",
                "interpret-material",
                "checkpoint",
            ],
        )
        self.assertEqual(
            payload["mission_operation_contract_sha256"],
            TOOL.MISSION_OPERATION_CONTRACT_SHA256,
        )
        self.assertEqual(
            payload["model_projection"]["contract_sha256"],
            payload["cli_projection"]["contract_sha256"],
        )
        self.assertNotIn(
            "evidence-ingest-native",
            [item["name"] for item in payload["verbs"]],
        )
        self.assertFalse(payload["host_bridge"]["model_visible"])
        self.assertEqual(len(payload["model_projection"]["allowed_operations"]), 6)
        self.assertFalse(payload["restrictions"]["direct_semantic_mutation"])
        mutating_usage = {
            item["name"]: item["side_effects"]
            for item in payload["verbs"]
            if item["name"] in TOOL._MUTATING_COMMANDS
        }
        self.assertEqual(set(mutating_usage), set(TOOL._MUTATING_COMMANDS))
        self.assertTrue(
            all("direct execution is blocked" in value for value in mutating_usage.values())
        )

        capabilities = self._run("--format", "json", "capabilities")
        self.assertEqual(capabilities.returncode, 0, capabilities.stderr)
        result = json.loads(capabilities.stdout)
        self.assertEqual(
            list(result["data"]["operations"]),
            [
                "checkpoint",
                "interpret_material",
                "orient",
                "record_context",
                "record_strategy",
                "retrieve",
            ],
        )
        self.assertEqual(result["data"]["canonical_effect"], "none")

    def test_host_binding_maps_only_authorized_successor_dispositions(self) -> None:
        for disposition in ("adopt", "revise"):
            epoch, handle = _epoch_projection(successor=True)
            epoch["entry"]["document"]["opening_disposition"] = disposition
            binding = TOOL._current_epoch_binding(
                SimpleNamespace(current_epoch=lambda: epoch)
            )
            self.assertEqual(
                binding,
                {
                    "role": "fresh_successor",
                    "rootThreadId": "thread.root",
                    "executiveEpochHandle": handle,
                },
            )

        stopped, _handle = _epoch_projection(successor=True)
        stopped["state"] = "closed"
        stopped["entry"]["document"]["opening_disposition"] = "stop"
        with self.assertRaisesRegex(
            TOOL.MissionInterfaceError,
            "not bound to one open executive epoch",
        ):
            TOOL._current_epoch_binding(SimpleNamespace(current_epoch=lambda: stopped))

    def test_owner_genesis_creates_one_real_noncanonical_mission_from_exact_owner_input(
        self,
    ) -> None:
        seed_path = (
            REPO_ROOT
            / "systems"
            / "mathematical_research"
            / "contracts"
            / "rh_autonomous_mission_seed.v1.json"
        )
        seed = json.loads(seed_path.read_text(encoding="utf-8"))
        canonical_result = TOOL.load_canonical_snapshot(REPO_ROOT)
        self.assertTrue(canonical_result.ok, canonical_result.failure)
        canonical = canonical_result.value
        assert canonical is not None
        validated = TOOL.validate_mission_bundle(seed)
        self.assertTrue(validated.ok, validated.failure)
        bundle = validated.value
        assert bundle is not None
        source_commit = "a" * 40
        authority_source_ref = "owner.authorization.research operator.rh.autonomous.20260819"

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace = (root / "mission").resolve()
            release_record = root / "release.json"
            release_record.write_text(
                json.dumps(
                    {
                        "schema_version": TOOL.MISSION_RELEASE_RECORD_SCHEMA_VERSION,
                        "release_sha": source_commit,
                    }
                ),
                encoding="utf-8",
            )
            owner_command_id = "owner-genesis:" + hashlib.sha256(
                TOOL.canonical_json_bytes(
                    {
                        "project_id": "project.riemann_hypothesis",
                        "mission_id": "mission.example.rh.fixture3",
                        "workspace_root": str(workspace),
                        "source_commit": source_commit,
                        "canonical_state_sha256": canonical.raw_sha256,
                        "mission_bundle_sha256": bundle.digest_sha256,
                        "authority_source_ref": authority_source_ref,
                    }
                )
            ).hexdigest()
            request_path = root / "owner-genesis.json"
            request_path.write_text(
                json.dumps(
                    {
                        "schema_version": TOOL.MISSION_OWNER_GENESIS_REQUEST_SCHEMA_VERSION,
                        "binding": {
                            "project_id": "project.riemann_hypothesis",
                            "mission_id": "mission.example.rh.fixture3",
                            "workspace_root": str(workspace),
                            "source_commit": source_commit,
                            "canonical_state_sha256": canonical.raw_sha256,
                            "mission_bundle_sha256": bundle.digest_sha256,
                            "authority_source_ref": authority_source_ref,
                            "owner_command_id": owner_command_id,
                        },
                        "mission_bundle": seed,
                    }
                ),
                encoding="utf-8",
            )
            stream = io.StringIO()
            with (
                patch.object(TOOL, "MISSION_RELEASE_RECORD_PATH", release_record),
                redirect_stdout(stream),
            ):
                exit_code = TOOL.main(
                    [
                        "owner-genesis",
                        "--workspace-root",
                        str(workspace),
                        "--project-id",
                        "project.riemann_hypothesis",
                        "--mission-id",
                        "mission.example.rh.fixture3",
                        "--request",
                        str(request_path.resolve()),
                        "--format",
                        "json",
                    ]
                )
            payload = json.loads(stream.getvalue())
            self.assertEqual(exit_code, 0, payload)
            self.assertEqual(payload["data"]["status"], "initialized")
            self.assertEqual(payload["data"]["owner_command_id"], owner_command_id)
            self.assertEqual(payload["data"]["provider_effect"], "none")
            self.assertEqual(payload["data"]["canonical_effect"], "none")
            reopened = TOOL.MissionInterface.open(
                workspace,
                "project.riemann_hypothesis",
                "mission.example.rh.fixture3",
            )
            self.assertEqual(
                reopened.mission_projection()["mission"]["mission_id"],
                "mission.example.rh.fixture3",
            )

    def test_request_loader_rejects_duplicate_keys_and_relative_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            duplicate = root / "duplicate.json"
            duplicate.write_text('{"a": 1, "a": 2}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
                TOOL._read_request(str(duplicate.resolve()))
            with self.assertRaisesRegex(ValueError, "absolute path"):
                TOOL._read_request("relative-request.json")

    def test_invalid_invocation_uses_tool_result_envelope(self) -> None:
        missing_workspace = self._run("orient", "--request", "missing", "--format", "json")
        self.assertEqual(missing_workspace.returncode, 2, missing_workspace.stderr)
        payload = json.loads(missing_workspace.stdout)
        self.assertEqual(payload["schema_version"], "tool_result.v1")
        self.assertEqual(payload["errors"][0]["code"], "invalid_invocation")

        rejected_old_verb = self._run("status", "--format", "json")
        self.assertEqual(rejected_old_verb.returncode, 2, rejected_old_verb.stderr)
        self.assertEqual(
            json.loads(rejected_old_verb.stdout)["errors"][0]["code"],
            "invalid_invocation",
        )

    def test_direct_mutating_verbs_require_host_bridge_before_owner_or_file_access(
        self,
    ) -> None:
        with patch.object(
            TOOL.MissionInterface,
            "open",
            side_effect=AssertionError("direct mutation must not open the owner"),
        ) as opened:
            for verb in sorted(TOOL._MUTATING_COMMANDS):
                with self.subTest(verb=verb):
                    stream = io.StringIO()
                    with redirect_stdout(stream):
                        exit_code = TOOL.main(
                            [
                                verb,
                                "--workspace-root",
                                "C:\\disposable\\gate-a",
                                "--project-id",
                                "project.rh",
                                "--mission-id",
                                "mission.1",
                                "--request",
                                "C:\\intentionally-not-read.json",
                                "--format",
                                "json",
                            ]
                        )
                    self.assertEqual(exit_code, 1)
                    payload = json.loads(stream.getvalue())
                    self.assertEqual(
                        payload["errors"][0]["code"],
                        "mission_host_bridge_required",
                    )
        opened.assert_not_called()

    def test_read_only_verb_cannot_smuggle_a_mutating_request(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "strategy.json"
            path.write_text(json.dumps(_strategy_request()), encoding="utf-8")
            with patch.object(
                TOOL.MissionInterface,
                "open",
                side_effect=AssertionError("mismatched request must not open the owner"),
            ) as opened:
                stream = io.StringIO()
                with redirect_stdout(stream):
                    exit_code = TOOL.main(
                        [
                            "orient",
                            "--workspace-root",
                            "C:\\disposable\\gate-a",
                            "--project-id",
                            "project.rh",
                            "--mission-id",
                            "mission.1",
                            "--request",
                            str(path.resolve()),
                            "--format",
                            "json",
                        ]
                    )
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            json.loads(stream.getvalue())["errors"][0]["code"],
            "mission_cli_operation_mismatch",
        )
        opened.assert_not_called()

    def test_orient_routes_through_generic_contract_adapter(self) -> None:
        expected = {
            "schema_version": TOOL.MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
            "operation": "orient",
            "status": "completed",
            "result": {
                "panorama": [
                    {
                        "handle": "mission.frontier",
                        "kind": "frontier",
                        "title": "RH frontier",
                        "readable_content": "One exact unresolved bridge remains.",
                        "completeness": "structured_view",
                    }
                ],
                "retrieval_routes": ["retrieve any exact Evidence by handle"],
                "material_uncertainties": [],
            },
            "error": None,
        }
        request = _request("orient", {"focus_question": "Which route has leverage?"})
        facade = SimpleNamespace(execute_semantic_operation=lambda _request: expected)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "orient.json"
            path.write_text(json.dumps(request), encoding="utf-8")
            with patch.object(TOOL.MissionInterface, "open", return_value=facade) as opened:
                stream = io.StringIO()
                with redirect_stdout(stream):
                    exit_code = TOOL.main(
                        [
                            "orient",
                            "--workspace-root",
                            "C:\\disposable\\gate-a",
                            "--project-id",
                            "project.rh",
                            "--mission-id",
                            "mission.1",
                            "--request",
                            str(path.resolve()),
                            "--format",
                            "json",
                        ]
                    )
        self.assertEqual(exit_code, 0)
        self.assertEqual(json.loads(stream.getvalue())["data"], expected)
        opened.assert_called_once_with(
            "C:\\disposable\\gate-a", "project.rh", "mission.1"
        )

    def test_mutation_preview_uses_contract_projected_adapter(self) -> None:
        expected = {
            "schema_version": "mathematical_research.mission_semantic_preview.v1",
            "operation": "record_strategy",
            "status": "validated",
            "contract_sha256": TOOL.MISSION_OPERATION_CONTRACT_SHA256,
            "would_effect": "noncanonical_mission_state",
            "semantic_request_sha256": "a" * 64,
            "owner_state_sha256": "b" * 64,
            "canonical_effect": "none",
            "public_effect": "none",
            "provider_effect": "none",
        }
        request = _strategy_request()
        facade = SimpleNamespace(
            preview_semantic_operation=lambda _request: expected,
            semantic_preview_schema=TOOL.MissionInterface.semantic_preview_schema,
        )
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "strategy.json"
            path.write_text(json.dumps(request), encoding="utf-8")
            with patch.object(TOOL.MissionInterface, "open", return_value=facade):
                stream = io.StringIO()
                with redirect_stdout(stream):
                    exit_code = TOOL.main(
                        [
                            "record-strategy",
                            "--workspace-root",
                            "C:\\disposable\\gate-a",
                            "--project-id",
                            "project.rh",
                            "--mission-id",
                            "mission.1",
                            "--request",
                            str(path.resolve()),
                            "--dry-run",
                            "--format",
                            "json",
                        ]
                    )
        self.assertEqual(exit_code, 0)
        self.assertEqual(json.loads(stream.getvalue())["data"], expected)

    def test_mutation_preview_rejects_completed_semantic_result_shape(self) -> None:
        completed = {
            "schema_version": TOOL.MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
            "operation": "record_strategy",
            "status": "completed",
            "result": {
                "record_handle": "strategy.2",
                "revision": 2,
                "semantic_summary": "A normal write result is not a preview.",
            },
            "error": None,
        }
        request = _strategy_request()
        facade = SimpleNamespace(
            preview_semantic_operation=lambda _request: completed,
            semantic_preview_schema=TOOL.MissionInterface.semantic_preview_schema,
        )
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "strategy.json"
            path.write_text(json.dumps(request), encoding="utf-8")
            with patch.object(TOOL.MissionInterface, "open", return_value=facade):
                stream = io.StringIO()
                with redirect_stdout(stream):
                    exit_code = TOOL.main(
                        [
                            "record-strategy",
                            "--workspace-root",
                            "C:\\disposable\\gate-a",
                            "--project-id",
                            "project.rh",
                            "--mission-id",
                            "mission.1",
                            "--request",
                            str(path.resolve()),
                            "--dry-run",
                            "--format",
                            "json",
                        ]
                    )
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            json.loads(stream.getvalue())["errors"][0]["code"],
            "mission_operation_result_invalid",
        )

    def test_host_bridge_dispatches_only_exact_owner_arguments(self) -> None:
        epoch, epoch_handle = _epoch_projection()
        calls: list[tuple[str, object]] = []
        orient_result = {
            "schema_version": TOOL.MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
            "operation": "orient",
            "status": "completed",
            "result": {
                "panorama": [
                    {
                        "handle": "mission.frontier",
                        "kind": "frontier",
                        "title": "RH frontier",
                        "readable_content": "One exact unresolved bridge remains.",
                        "completeness": "structured_view",
                    }
                ],
                "retrieval_routes": ["retrieve the exact frontier by handle"],
                "material_uncertainties": [],
            },
            "error": None,
        }

        class Facade:
            @staticmethod
            def current_epoch() -> dict[str, object]:
                return epoch

            @staticmethod
            def open_executive_epoch_from_owner(value: object) -> dict[str, object]:
                calls.append(("open", value))
                return {"status": "opened"}

            @staticmethod
            def execute_semantic_operation(value: object) -> dict[str, object]:
                calls.append(("execute", value))
                return orient_result

            @staticmethod
            def mission_projection() -> dict[str, object]:
                calls.append(("mission_projection", None))
                return {"state": "projected"}

            @staticmethod
            def reconstruct() -> dict[str, object]:
                calls.append(("reconstruct", None))
                return {"state": "reconstructed"}

            @staticmethod
            def capture_native_material_observation(value: object) -> dict[str, object]:
                calls.append(("capture", value))
                return {"status": "captured"}

            @staticmethod
            def terminate_goal_from_owner(value: object) -> dict[str, object]:
                calls.append(("terminate", value))
                return {"status": "terminated"}

            @staticmethod
            def fence_mission_from_owner(value: object) -> dict[str, object]:
                calls.append(("fence", value))
                return {"status": "fenced"}

            @staticmethod
            def record_failed_executive_epoch_from_owner(
                value: object,
            ) -> dict[str, object]:
                calls.append(("failed", value))
                return {"status": "failed_recorded"}

            @staticmethod
            def build_semantic_review_manifest_from_owner(
                value: object,
            ) -> dict[str, object]:
                calls.append(("manifest", value))
                return {"status": "manifest_built"}

        facade = Facade()
        open_payload: dict[str, object] = {
            "qualificationId": "qualification.ga-r6",
            "role": "predecessor",
            "openingDisposition": "initial",
            "rootThreadId": "thread.root",
            "rootTurnId": None,
            "objective": "Investigate one exact RH obstruction.",
            "tokenBudget": 10_000,
            "wallClockMs": 60_000,
            "maxConcurrentSubagents": 2,
            "workspaceRoot": "C:\\disposable\\gate-a",
            "predecessorCheckpointHandle": None,
            "predecessorTranscriptSupplied": False,
            "predecessorWorkspaceSupplied": False,
        }
        semantic_request = _request("orient", {"focus_question": None})
        semantic_binding: dict[str, object] = {
            "qualificationId": "qualification.ga-r6",
            "role": "predecessor",
            "rootThreadId": "thread.root",
            "rootTurnId": "turn.root.1",
            "callId": "call.1",
            "boundaryEventOrdinal": 1,
        }
        observation: dict[str, object] = {
            "observationId": "observation.1",
            "materialKind": "output",
            "content": "Exact investigator output.",
            "rootThreadId": "thread.root",
            "parentThreadId": "thread.root",
            "childThreadId": "thread.child.1",
            "depth": 1,
            "rootTurnId": "turn.root.1",
            "sourceThreadId": "thread.child.1",
            "sourceTurnId": "turn.child.1",
            "sourceCallId": "call.child.1",
            "sourceTool": "wait",
            "observedAtEventOrdinal": 2,
            "completedAt": "2026-08-13T12:00:00Z",
            "provider": "openai",
            "model": "gpt-5.6-sol",
            "reasoningEffort": "ultra",
        }
        epoch_binding: dict[str, object] = {
            "qualificationId": "qualification.ga-r6",
            "role": "predecessor",
            "rootThreadId": "thread.root",
            "executiveEpochHandle": epoch_handle,
        }
        context: dict[str, object] = {
            "threadId": "thread.child.1",
            "turnId": "turn.child.1",
            "reason": "goal_failed",
            "containmentScope": "goal_local",
        }
        stop_binding: dict[str, object] = {
            "qualificationId": "qualification.ga-r6",
            "role": "predecessor",
            "executiveEpochHandle": epoch_handle,
        }
        fence_context = {
            **context,
            "reason": "unknown_effect",
            "containmentScope": "mission_fence",
        }
        graph = _candidate_causal_graph()
        cases = [
            ("open_executive_epoch", open_payload, {"status": "opened"}),
            (
                "execute_semantic_operation",
                {"request": semantic_request, "binding": semantic_binding},
                orient_result,
            ),
            (
                "mission_projection",
                {"qualificationId": "qualification.ga-r6", "role": "preflight"},
                {"state": "projected"},
            ),
            (
                "reconstruct",
                {"qualificationId": "qualification.ga-r6", "role": "host"},
                {"state": "reconstructed"},
            ),
            (
                "capture_native_material_observation",
                {"observation": observation, "binding": epoch_binding},
                {"status": "captured"},
            ),
            (
                "terminate_goal",
                {"context": context, "binding": stop_binding},
                {"status": "terminated"},
            ),
            (
                "fence_mission",
                {"context": fence_context, "binding": stop_binding},
                {"status": "fenced"},
            ),
            (
                "record_failed_executive_epoch",
                {"context": context, "binding": stop_binding},
                {"status": "failed_recorded"},
            ),
            (
                "build_semantic_review_manifest",
                {
                    "qualificationId": "qualification.ga-r6",
                    "candidateCausalGraph": graph,
                },
                {"status": "manifest_built"},
            ),
        ]
        for action, action_payload, expected in cases:
            with self.subTest(action=action):
                exit_code, result = self._run_bridge(
                    _bridge_request(action, action_payload), facade
                )
                self.assertEqual(exit_code, 0, result)
                self.assertEqual(result["data"], expected)

        self.assertEqual(
            calls,
            [
                ("open", open_payload),
                ("execute", semantic_request),
                ("mission_projection", None),
                ("reconstruct", None),
                ("capture", observation),
                ("terminate", context),
                ("fence", fence_context),
                ("failed", context),
                (
                    "manifest",
                    {
                        "qualificationId": "qualification.ga-r6",
                        "candidateCausalGraph": graph,
                    },
                ),
            ],
        )

    def test_host_bridge_rejects_shape_identity_and_epoch_mismatches(self) -> None:
        epoch, _handle = _epoch_projection()
        facade = SimpleNamespace(
            current_epoch=lambda: epoch,
            execute_semantic_operation=lambda _request: {},
        )
        valid_payload = {
            "request": _request("orient", {"focus_question": None}),
            "binding": {
                "qualificationId": "qualification.ga-r6",
                "role": "predecessor",
                "rootThreadId": "thread.other",
                "rootTurnId": "turn.1",
                "callId": "call.1",
                "boundaryEventOrdinal": 1,
            },
        }
        mismatched_epoch = _bridge_request(
            "execute_semantic_operation", valid_payload
        )
        exit_code, result = self._run_bridge(mismatched_epoch, facade)
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            result["errors"][0]["code"], "mission_host_bridge_binding_mismatch"
        )

        missing_root_payload = json.loads(json.dumps(valid_payload))
        missing_root_payload["binding"].pop("rootThreadId")
        missing_root = _bridge_request(
            "execute_semantic_operation", missing_root_payload
        )
        exit_code, result = self._run_bridge(missing_root, facade)
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            result["errors"][0]["code"], "mission_host_bridge_request_invalid"
        )

        extra_key = _bridge_request("execute_semantic_operation", valid_payload)
        extra_key["unexpected"] = True
        exit_code, result = self._run_bridge(extra_key, facade)
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            result["errors"][0]["code"], "mission_host_bridge_request_invalid"
        )

        wrong_selector = _bridge_request(
            "execute_semantic_operation", valid_payload, project_id="project.other"
        )
        exit_code, result = self._run_bridge(wrong_selector, facade)
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            result["errors"][0]["code"], "mission_host_bridge_binding_mismatch"
        )

        old_storage_action = _bridge_request("execute_storage_operation", {})
        exit_code, result = self._run_bridge(old_storage_action, facade)
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            result["errors"][0]["code"], "mission_host_bridge_request_invalid"
        )

        projected_with_phase = _bridge_request(
            "mission_projection",
            {
                "qualificationId": "qualification.ga-r6",
                "role": "preflight",
                "phase": "predecessor_complete",
            },
        )
        exit_code, result = self._run_bridge(projected_with_phase, facade)
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            result["errors"][0]["code"], "mission_host_bridge_request_invalid"
        )

    def test_host_bridge_propagates_owner_observation_rejection(self) -> None:
        epoch, epoch_handle = _epoch_projection()
        observation = {
            "observationId": "observation.1",
            "materialKind": "not-an-owner-kind",
            "content": "Exact observed material.",
            "rootThreadId": "thread.root",
            "parentThreadId": "thread.root",
            "childThreadId": "thread.child.1",
            "depth": 1,
            "rootTurnId": "turn.root.1",
            "sourceThreadId": "thread.child.1",
            "sourceTurnId": "turn.child.1",
            "sourceCallId": "call.child.1",
            "sourceTool": "wait",
            "observedAtEventOrdinal": 2,
            "completedAt": "2026-08-13T12:00:00Z",
            "provider": "openai",
            "model": "gpt-5.6-sol",
            "reasoningEffort": "ultra",
        }

        def reject_owner(_observation: object) -> dict[str, object]:
            raise TOOL.MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "native observation has an unsupported owner material kind.",
            )

        facade = SimpleNamespace(
            current_epoch=lambda: epoch,
            capture_native_material_observation=reject_owner,
        )
        request = _bridge_request(
            "capture_native_material_observation",
            {
                "observation": observation,
                "binding": {
                    "qualificationId": "qualification.ga-r6",
                    "role": "predecessor",
                    "rootThreadId": "thread.root",
                    "executiveEpochHandle": epoch_handle,
                },
            },
        )
        exit_code, result = self._run_bridge(request, facade)
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            result["errors"][0]["code"], "mission_host_bridge_request_invalid"
        )
        self.assertIn("owner material kind", result["errors"][0]["message"])

    def test_host_bridge_honors_owner_capability_unavailability(self) -> None:
        request = _bridge_request(
            "reconstruct",
            {"qualificationId": "qualification.ga-r6", "role": "host"},
        )
        with patch.object(
            TOOL.MissionInterface,
            "capabilities",
            return_value={"operations": {}, "owner_operations": {}},
        ):
            exit_code, result = self._run_bridge(request, SimpleNamespace())
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            result["errors"][0]["code"], "mission_operation_unavailable"
        )
        self.assertEqual(
            result["errors"][0]["missing_owner_primitives"], ["reconstruct"]
        )

    def test_host_bridge_rejects_candidate_graph_qualification_mismatch(self) -> None:
        graph = _candidate_causal_graph()
        graph["qualification_id"] = "qualification.other"
        request = _bridge_request(
            "build_semantic_review_manifest",
            {
                "qualificationId": "qualification.ga-r6",
                "candidateCausalGraph": graph,
            },
        )
        exit_code, result = self._run_bridge(request, SimpleNamespace())
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            result["errors"][0]["code"], "mission_host_bridge_binding_mismatch"
        )

    def test_unintegrated_interface_is_honestly_unavailable(self) -> None:
        request = _request("orient", {"focus_question": None})
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "orient.json"
            path.write_text(json.dumps(request), encoding="utf-8")
            with patch.object(
                TOOL.MissionInterface, "open", return_value=SimpleNamespace()
            ):
                stream = io.StringIO()
                with redirect_stdout(stream):
                    exit_code = TOOL.main(
                        [
                            "orient",
                            "--workspace-root",
                            "C:\\disposable\\gate-a",
                            "--project-id",
                            "project.rh",
                            "--mission-id",
                            "mission.1",
                            "--request",
                            str(path.resolve()),
                            "--format",
                            "json",
                        ]
                    )
        self.assertEqual(exit_code, 1)
        payload = json.loads(stream.getvalue())
        self.assertEqual(payload["errors"][0]["code"], "mission_operation_unavailable")
        self.assertEqual(
            payload["errors"][0]["missing_owner_primitives"],
            ["execute_semantic_operation"],
        )


if __name__ == "__main__":
    unittest.main()
