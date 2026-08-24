from __future__ import annotations

import importlib.util
import io
import json
import sqlite3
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
            "mission_continuation": "continue",
            "integrated_comparison": (
                "The sign-gap obstruction currently dominates the credible alternatives."
            ),
            "reconsideration_conditions": [
                {
                    "condition": (
                        "Reconsider when exact Evidence changes the obstruction."
                    )
                }
            ],
        },
    )


def _bridge_request(
    action: str,
    payload: dict[str, object],
    *,
    project_id: str = "project.rh",
    mission_id: str = "mission.1",
) -> dict[str, object]:
    return {
        "schema_version": TOOL.MISSION_HOST_BRIDGE_REQUEST_SCHEMA_VERSION,
        "action": action,
        "binding": {
            "project_id": project_id,
            "mission_id": mission_id,
        },
        "payload": payload,
    }


def _epoch_projection(
    *, root_thread_id: str = "thread.root", successor: bool = False
) -> tuple[dict[str, object], str]:
    epoch_id = "epoch.1"
    return (
        {
            "state": "open",
            "entry": {
                "document": {
                    "opening_disposition": "undecided" if successor else "initial",
                    "goal_thread_id": root_thread_id,
                    "executive_epoch_id": epoch_id,
                },
            },
        },
        epoch_id,
    )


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
            response_path = Path(temporary) / "bridge-response.json"
            path.write_text(json.dumps(request), encoding="utf-8")
            with patch.object(TOOL.MissionInterface, "open", return_value=facade):
                stream = io.StringIO()
                with redirect_stdout(stream):
                    exit_code = TOOL.main(
                        [
                            "host-bridge",
                            "--workspace-root",
                            "C:\\rh-mission\\workspace",
                            "--project-id",
                            project_id,
                            "--mission-id",
                            mission_id,
                            "--request",
                            str(path.resolve()),
                            "--response",
                            str(response_path.resolve()),
                            "--format",
                            "json",
                        ]
                    )
            result = json.loads(response_path.read_text(encoding="utf-8"))
            self.assertEqual(stream.getvalue(), "")
        return exit_code, result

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
                "record-context",
                "interpret-material",
                "record-candidate",
                "record-branch",
                "synthesize",
                "record-strategy",
                "checkpoint",
            ],
        )
        self.assertNotIn(
            "evidence-ingest-native",
            [item["name"] for item in payload["verbs"]],
        )
        self.assertFalse(payload["host_bridge"]["model_visible"])
        expected_operations = [
            "orient",
            "retrieve",
            "record_context",
            "interpret_material",
            "record_candidate",
            "record_branch",
            "synthesize",
            "record_strategy",
            "checkpoint",
        ]
        self.assertEqual(
            payload["model_projection"],
            TOOL.deep_thaw(TOOL.project_model_operations()),
        )
        self.assertEqual(
            payload["cli_projection"],
            TOOL.deep_thaw(TOOL.project_cli_operations()),
        )
        self.assertEqual(
            payload["model_projection"]["allowed_operations"],
            expected_operations,
        )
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
            set(result["data"]["operations"]),
            set(expected_operations),
        )
        self.assertEqual(
            result["data"],
            TOOL.deep_thaw(TOOL.project_operation_capabilities()),
        )
        self.assertEqual(result["data"]["canonical_effect"], "none")

    def test_checkpoint_has_no_model_authored_owner_or_disposition_arguments(
        self,
    ) -> None:
        accepted = TOOL.validate_semantic_request(_request("checkpoint", {}))
        self.assertEqual(accepted["input"], {})
        model_projection = TOOL.deep_thaw(TOOL.project_model_operations())
        checkpoint_schema = next(
            schema
            for schema in model_projection["input_schema"]["oneOf"]
            if schema["properties"]["operation"].get("const") == "checkpoint"
        )
        self.assertEqual(
            checkpoint_schema["properties"]["input"],
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {},
                "required": [],
            },
        )
        for obsolete in (
            {"disposition": "stop"},
            {"strongest_evidence": "evidence.1"},
            {"next_epoch_objective": "continue the strongest route"},
        ):
            with self.subTest(obsolete=obsolete), self.assertRaises(
                TOOL.MissionOperationContractError
            ):
                TOOL.validate_semantic_request(_request("checkpoint", obsolete))

    def test_host_binding_maps_open_successor_dispositions(self) -> None:
        for disposition in ("undecided", "adopt", "revise"):
            epoch, epoch_id = _epoch_projection(successor=True)
            epoch["entry"]["document"]["opening_disposition"] = disposition
            binding = TOOL._current_epoch_binding(
                SimpleNamespace(current_epoch=lambda: epoch)
            )
            self.assertEqual(
                binding,
                {
                    "role": "fresh_successor",
                    "rootThreadId": "thread.root",
                    "executiveEpochId": epoch_id,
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

    def test_owner_genesis_accepts_one_valid_productive_seed(self) -> None:
        source_commit = "a" * 40

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace = (root / "mission").resolve()
            seed = json.loads(
                (REPO_ROOT / TOOL.MISSION_SEED_RELATIVE_PATH).read_text(
                    encoding="utf-8"
                )
            )
            seed_path = (root / "mission-seed.json").resolve()
            seed_path.write_text(json.dumps(seed), encoding="utf-8")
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
            request_path = root / "owner-genesis.json"
            request_path.write_text(
                json.dumps(
                    {
                        "schema_version": TOOL.MISSION_OWNER_GENESIS_REQUEST_SCHEMA_VERSION,
                        "mission_id": "mission.example.rh.fixture6",
                        "workspace_root": str(workspace),
                        "source_commit": source_commit,
                    }
                ),
                encoding="utf-8",
            )
            stream = io.StringIO()
            with (
                patch.object(TOOL, "MISSION_RELEASE_RECORD_PATH", release_record),
                patch.object(TOOL, "MISSION_SEED_RELATIVE_PATH", seed_path),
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
                        "mission.example.rh.fixture6",
                        "--request",
                        str(request_path.resolve()),
                        "--format",
                        "json",
                    ]
                )
            payload = json.loads(stream.getvalue())
            self.assertEqual(exit_code, 0, payload)
            self.assertEqual(payload["data"]["status"], "initialized")
            self.assertEqual(
                payload["data"],
                {
                    "status": "initialized",
                    "project_id": "project.riemann_hypothesis",
                    "mission_id": "mission.example.rh.fixture6",
                    "workspace_root": str(workspace),
                    "source_commit": source_commit,
                },
            )
            reopened = TOOL.MissionInterface.open(
                workspace,
                "project.riemann_hypothesis",
                "mission.example.rh.fixture6",
            )
            self.assertEqual(
                reopened.mission_projection()["mission"]["mission_id"],
                "mission.example.rh.fixture6",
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

    def test_workspace_integrity_failure_is_not_a_local_input_rejection(self) -> None:
        def fail_reconstruct() -> object:
            raise TOOL.WorkspaceIntegrityError("shared Mission store is unavailable")

        facade = SimpleNamespace(reconstruct=fail_reconstruct)
        exit_code, payload = self._run_bridge(
            _bridge_request("reconstruct", {"role": "host"}),
            facade,
        )
        self.assertEqual(exit_code, 2)
        self.assertEqual(payload["errors"][0]["code"], "workspace_error")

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
                                "C:\\rh-mission\\workspace",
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
                            "C:\\rh-mission\\workspace",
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
                        "id": "context:mission.frontier",
                        "kind": "frontier",
                        "title": "RH frontier",
                        "readable_content": "One exact unresolved bridge remains.",
                        "completeness": "structured_view",
                    }
                ],
                "retrieval_routes": ["retrieve readable material by id"],
                "material_uncertainties": [],
            },
            "error": None,
        }
        request = _request("orient", {})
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
                            "C:\\rh-mission\\workspace",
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
            "C:\\rh-mission\\workspace", "project.rh", "mission.1"
        )

    def test_mutation_preview_uses_contract_projected_adapter(self) -> None:
        expected = {
            "schema_version": "mathematical_research.mission_semantic_preview.v1",
            "operation": "record_strategy",
            "status": "validated",
            "would_effect": "noncanonical_mission_state",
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
                            "C:\\rh-mission\\workspace",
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
                            "C:\\rh-mission\\workspace",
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
                        "id": "context:mission.frontier",
                        "kind": "frontier",
                        "title": "RH frontier",
                        "readable_content": "One exact unresolved bridge remains.",
                        "completeness": "structured_view",
                    }
                ],
                "retrieval_routes": ["retrieve the readable frontier by id"],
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

        facade = Facade()
        open_payload: dict[str, object] = {
            "role": "predecessor",
            "openingDisposition": "initial",
            "rootThreadId": "thread.root",
            "objective": "Investigate one exact RH obstruction.",
            "workspaceRoot": "C:\\rh-mission\\workspace",
        }
        semantic_request = _request("orient", {})
        semantic_binding: dict[str, object] = {
            "role": "predecessor",
            "rootThreadId": "thread.root",
        }
        observation: dict[str, object] = {
            "observationId": "observation.1",
            "materialKind": "output",
            "content": "Exact investigator output.",
            "rootThreadId": "thread.root",
            "childThreadId": "thread.child.1",
        }
        epoch_binding: dict[str, object] = {
            "role": "predecessor",
            "rootThreadId": "thread.root",
            "executiveEpochId": epoch_handle,
        }
        context: dict[str, object] = {
            "threadId": "thread.child.1",
            "reason": "goal_failed",
            "containmentScope": "goal_local",
        }
        stop_binding: dict[str, object] = {
            "role": "predecessor",
            "executiveEpochId": epoch_handle,
        }
        fence_context = {
            **context,
            "reason": "unknown_effect",
            "containmentScope": "mission_fence",
        }
        cases = [
            ("open_executive_epoch", open_payload, {"status": "opened"}),
            (
                "execute_semantic_operation",
                {"request": semantic_request, "binding": semantic_binding},
                orient_result,
            ),
            (
                "reconstruct",
                {"role": "host"},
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
                ("reconstruct", None),
                ("capture", observation),
                ("terminate", context),
                ("fence", fence_context),
                ("failed", context),
            ],
        )

    def test_host_bridge_transports_large_semantic_input_and_owner_result(self) -> None:
        epoch, epoch_handle = _epoch_projection()
        large_text = "mathematical-content:" + ("x" * (5 * 1024 * 1024))
        captured: list[object] = []

        class Facade:
            @staticmethod
            def current_epoch() -> dict[str, object]:
                return epoch

            @staticmethod
            def capture_native_material_observation(value: object) -> dict[str, object]:
                captured.append(value)
                return {"status": "captured"}

            @staticmethod
            def reconstruct() -> dict[str, object]:
                return {"ordinary_large_read": large_text, "canonical_effect": "none"}

        observation = {
            "observationId": "observation.large",
            "materialKind": "output",
            "content": large_text,
            "rootThreadId": "thread.root",
            "childThreadId": "thread.child.large",
        }
        binding = {
            "role": "predecessor",
            "rootThreadId": "thread.root",
            "executiveEpochId": epoch_handle,
        }
        exit_code, result = self._run_bridge(
            _bridge_request(
                "capture_native_material_observation",
                {"observation": observation, "binding": binding},
            ),
            Facade(),
        )
        self.assertEqual(exit_code, 0, result)
        self.assertEqual(captured, [observation])

        exit_code, result = self._run_bridge(
            _bridge_request("reconstruct", {"role": "host"}),
            Facade(),
        )
        self.assertEqual(exit_code, 0, result)
        self.assertEqual(result["data"]["ordinary_large_read"], large_text)

    def test_host_bridge_replays_complete_owner_operation_past_old_busy_deadline(
        self,
    ) -> None:
        request = _bridge_request("reconstruct", {"role": "host"})
        busy_attempts = int(5 / TOOL._SQLITE_BUSY_RETRY_CADENCE_SECONDS) + 1
        busy = sqlite3.OperationalError("database is busy")
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
        busy.sqlite_errorname = "SQLITE_BUSY"
        facade = SimpleNamespace(reconstruct=lambda: {"state": "reconstructed"})
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "bridge.json"
            path.write_text(json.dumps(request), encoding="utf-8")
            arguments = SimpleNamespace(request=str(path.resolve()))
            options = {
                "workspace_root": "C:\\rh-mission\\workspace",
                "project_id": "project.rh",
                "mission_id": "mission.1",
            }
            with (
                patch.object(
                    TOOL.MissionInterface,
                    "open",
                    side_effect=([busy] * busy_attempts) + [facade],
                ) as opened,
                patch.object(TOOL, "_wait_before_sqlite_busy_replay") as waited,
            ):
                result = TOOL._run_host_bridge(arguments, options)
        self.assertEqual(result, {"state": "reconstructed"})
        self.assertEqual(opened.call_count, busy_attempts + 1)
        self.assertEqual(waited.call_count, busy_attempts)

    def test_host_bridge_replays_extended_sqlite_busy_codes(self) -> None:
        request = _bridge_request("reconstruct", {"role": "host"})
        for error_code in (sqlite3.SQLITE_BUSY_RECOVERY, sqlite3.SQLITE_BUSY_SNAPSHOT):
            with self.subTest(error_code=error_code):
                busy = sqlite3.OperationalError("database is busy")
                busy.sqlite_errorcode = error_code
                busy.sqlite_errorname = "SQLITE_BUSY_EXTENDED"
                facade = SimpleNamespace(
                    reconstruct=lambda: {"state": "reconstructed"}
                )
                with tempfile.TemporaryDirectory() as temporary:
                    path = Path(temporary) / "bridge.json"
                    path.write_text(json.dumps(request), encoding="utf-8")
                    arguments = SimpleNamespace(request=str(path.resolve()))
                    options = {
                        "workspace_root": "C:\\rh-mission\\workspace",
                        "project_id": "project.rh",
                        "mission_id": "mission.1",
                    }
                    with (
                        patch.object(
                            TOOL.MissionInterface,
                            "open",
                            side_effect=[busy, facade],
                        ) as opened,
                        patch.object(
                            TOOL, "_wait_before_sqlite_busy_replay"
                        ) as waited,
                    ):
                        result = TOOL._run_host_bridge(arguments, options)
                self.assertEqual(result, {"state": "reconstructed"})
                self.assertEqual(opened.call_count, 2)
                waited.assert_called_once_with()

    def test_host_bridge_does_not_retry_sqlite_locked(self) -> None:
        request = _bridge_request("reconstruct", {"role": "host"})
        locked = sqlite3.OperationalError("database table is locked")
        locked.sqlite_errorcode = sqlite3.SQLITE_LOCKED
        locked.sqlite_errorname = "SQLITE_LOCKED"
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "bridge.json"
            path.write_text(json.dumps(request), encoding="utf-8")
            arguments = SimpleNamespace(request=str(path.resolve()))
            options = {
                "workspace_root": "C:\\rh-mission\\workspace",
                "project_id": "project.rh",
                "mission_id": "mission.1",
            }
            with (
                patch.object(TOOL.MissionInterface, "open", side_effect=locked) as opened,
                patch.object(TOOL, "_wait_before_sqlite_busy_replay") as waited,
                self.assertRaises(sqlite3.OperationalError) as raised,
            ):
                TOOL._run_host_bridge(arguments, options)
        self.assertIs(raised.exception, locked)
        opened.assert_called_once_with(
            "C:\\rh-mission\\workspace", "project.rh", "mission.1"
        )
        waited.assert_not_called()

    def test_host_bridge_rejects_shape_identity_and_epoch_mismatches(self) -> None:
        epoch, _handle = _epoch_projection()
        facade = SimpleNamespace(
            current_epoch=lambda: epoch,
            execute_semantic_operation=lambda _request: {},
        )
        valid_payload = {
            "request": _request("orient", {}),
            "binding": {
                "role": "predecessor",
                "rootThreadId": "thread.other",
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
            "reconstruct",
            {
                "role": "host",
                "phase": "unsupported",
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
            "childThreadId": "thread.child.1",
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
                    "role": "predecessor",
                    "rootThreadId": "thread.root",
                    "executiveEpochId": epoch_handle,
                },
            },
        )
        exit_code, result = self._run_bridge(request, facade)
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            result["errors"][0]["code"], "mission_host_bridge_request_invalid"
        )
        self.assertIn("owner material kind", result["errors"][0]["message"])

    def test_host_bridge_dispatches_callable_without_capability_self_description(
        self,
    ) -> None:
        request = _bridge_request(
            "reconstruct",
            {"role": "host"},
        )
        with patch.object(
            TOOL.MissionInterface,
            "capabilities",
            side_effect=AssertionError("bridge dispatch must not query self-description"),
        ) as capabilities:
            exit_code, result = self._run_bridge(
                request,
                SimpleNamespace(reconstruct=lambda: {"state": "reconstructed"}),
            )
        self.assertEqual(exit_code, 0, result)
        self.assertEqual(result["data"], {"state": "reconstructed"})
        capabilities.assert_not_called()

    def test_host_bridge_requires_the_mapped_owner_method_to_be_callable(self) -> None:
        request = _bridge_request("reconstruct", {"role": "host"})
        exit_code, result = self._run_bridge(request, SimpleNamespace())
        self.assertEqual(exit_code, 1)
        self.assertEqual(result["errors"][0]["code"], "mission_operation_unavailable")
        self.assertEqual(
            result["errors"][0]["missing_owner_primitives"], ["reconstruct"]
        )

    def test_unintegrated_interface_is_honestly_unavailable(self) -> None:
        request = _request("orient", {})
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
                            "C:\\rh-mission\\workspace",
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
