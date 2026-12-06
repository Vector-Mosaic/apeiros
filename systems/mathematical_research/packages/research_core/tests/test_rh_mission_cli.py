from __future__ import annotations

import importlib.util
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


REPO_ROOT = Path(__file__).resolve().parents[5]
SCRIPT = REPO_ROOT / "scripts" / "tools" / "rh_mission.py"
SPEC = importlib.util.spec_from_file_location("rh_mission_tool", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
TOOL = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = TOOL
SPEC.loader.exec_module(TOOL)


@contextmanager
def _no_repeated_preparation_audits():
    from research_core import migration_executor, workspace_recovery

    with ExitStack() as stack:
        for owner, method in (
            (TOOL.WorkspaceStore, "verify_integrity"),
            (migration_executor, "_inspect_database"),
            (workspace_recovery, "_verify_recovery_snapshot_semantics"),
            (workspace_recovery, "_sqlite_integrity"),
        ):
            stack.enter_context(patch.object(
                owner, method, side_effect=AssertionError(f"repeated audit: {method}"),
            ))
        yield


@contextmanager
def _installed_mission_binding(
    state_root: Path, workspace_root: Path, release_sha: str
):
    """Use real JSON/path topology, substituting only installed POSIX custody."""
    binding_path = state_root.parent / "active-mission.json"
    binding = {
        "schema": "wc.rh_mission_host_binding.v1",
        "mission_id": TOOL.DOT6_MISSION_ID,
        "release_sha": release_sha,
        "workspace_root": str(workspace_root),
        "runtime_dir": str(state_root / "runtime" / TOOL.DOT6_MISSION_ID),
    }
    binding_path.write_text(json.dumps(binding), encoding="utf-8")
    custody_paths = {
        binding_path, *binding_path.parents,
        state_root / "projects", state_root, state_root.parent,
    }
    actual_stat = Path.stat

    def installed_stat(path: Path, *args, **kwargs):
        info = actual_stat(path, *args, **kwargs)
        if path not in custody_paths:
            return info
        # Unprivileged staging cannot create root-owned configuration or
        # ancestors. Preserve real type/link/existence checks; this is not a
        # test of the OS custody or Core's source-exclusion proof.
        fields = list(info)
        fields[0] &= ~0o022
        fields[4] = fields[5] = 0
        return os.stat_result(fields)

    with (
        patch.object(TOOL, "MISSION_STATE_ROOT", state_root),
        patch.object(TOOL, "MISSION_BINDING_PATH", binding_path),
        patch.object(TOOL, "_read_owner_release_commit", return_value=release_sha),
        patch.object(Path, "stat", installed_stat),
    ):
        yield binding_path, binding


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
    *,
    root_thread_id: str | None = "thread.root",
    state: str = "open",
) -> tuple[dict[str, object], str]:
    epoch_id = "epoch.1"
    return (
        {
            "state": state,
            "entry": {
                "executive_epoch_id": epoch_id,
                "goal_thread_id": root_thread_id,
                "workspace_root": (
                    None
                    if root_thread_id is None
                    else "C:\\rh-mission\\workspace"
                ),
            },
        },
        epoch_id,
    )


def _orientation_result() -> dict[str, object]:
    """Closed adapter fixture; owner semantics are covered by owner integration."""
    from research_core.executive_orientation import semantic_owner_document
    from research_core.mission_operation_contract import validate_semantic_result
    seed = json.loads((REPO_ROOT / "systems/mathematical_research/contracts/rh_autonomous_mission_seed.v1.json").read_text(encoding="utf-8"))
    orientation = {
        "schema_version": "mathematical_research.executive_orientation.v3",
        "target": {"target": "riemann_hypothesis", "statement": "Every nontrivial zero of the Riemann zeta function has real part one half.", "canonical_status": "open"},
        "mission": {"handle": "mission:mission.1@1", **semantic_owner_document("mission", seed["mission"])},
        "current_strategy": {
            "handle": "strategy:strategy.1@1",
            **semantic_owner_document("strategy", seed["strategy"]),
            "field_revisions": {"integrated_comparison": 1, "serious_opportunities": 1, "reconsideration_conditions": 1},
            "portfolio_counts": {
                "selected_bets": len(seed["strategy"]["selected_bets"]),
                "causal_inputs": len(seed["strategy"]["causal_inputs"]),
                "owner_refs": len(seed["strategy"]["owner_refs"]),
            },
            "formal_requests": [],
        },
        "scientific_context": {
            "state": "unbound", "binding": None, "root_reference": None, "root_updated_at": None,
            "known_omissions": [], "restricted_uses": [], "restrictions": [], "independence_treatment": None,
            "purpose": None, "question": None, "treatments": [],
            "source_changes": [], "activity_since_root": None, "exposed_child_heads": [], "unavailable": [],
        },
        "continuity": {"checkpoint": None, "mission_relation_to_checkpoint": "no_checkpoint", "strategy_relation_to_checkpoint": "no_checkpoint",
            "mission_strategy_changes_since_checkpoint": {"state": "no_checkpoint", "counts_by_kind": {}, "retrieve_call": None},
            "checkpoint_attention": {"unresolved_pointer_count": 0, "retrieve_call": None}},
        "proof_attention": {"open_candidate_a1": [], "admitted_result": None}, "formal_attention": [],
        "retrieval": {"usage_call": {"operation": "usage", "input": {"for_operation": "retrieve"}},
            "available_modes": ["read", "search", "inventory", "checkpoint", "changes_since_checkpoint", "hooks", "captures", "proof_attention"], "recommended_calls": []},
    }
    result = {"schema_version": TOOL.MISSION_SEMANTIC_RESULT_SCHEMA_VERSION, "operation": "orient", "status": "completed", "result": {"orientation": orientation}, "error": None}
    validate_semantic_result("orient", result)
    return result


class RhMissionCliTests(unittest.TestCase):
    def test_private_preparation_progress_is_bounded_scoped_and_not_a_result(self):
        arguments = SimpleNamespace(verb="owner-prepare-store-root6-prerequisites", preparation_progress=True)
        output, diagnostics = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(diagnostics), patch.object(TOOL.time, "monotonic", return_value=5.0):
            with TOOL._private_preparation_progress(arguments):
                TOOL.report_preparation_progress("index_source_ingest", 0, None)
                for completed in range(1, 1001):
                    TOOL.report_preparation_progress("index_source_ingest", completed, None)
                TOOL.report_preparation_progress("index_source_ingest", 1000, 1000)
                TOOL.report_preparation_progress("index_occurrence_build", 0, 10)
                TOOL.report_preparation_progress("index_occurrence_build", 10, 10)
            TOOL.report_preparation_progress("index_source_ingest", 123, None)
        frames = [json.loads(line) for line in diagnostics.getvalue().splitlines()]
        self.assertEqual(output.getvalue(), "")
        self.assertEqual([item["sequence"] for item in frames], list(range(1, 6)))
        self.assertIsNone(frames[0]["total"])
        self.assertEqual((frames[1]["completed"], frames[1]["total"]), (1000, 1000))
        self.assertEqual(frames[-1]["phase"], "preparation_complete")
        for frame in frames:
            self.assertEqual(set(frame), {"schema", "sequence", "phase", "completed", "total"})
            self.assertEqual(frame["schema"], "mr.preparation_progress.v1")
            self.assertLess(len(json.dumps(frame)), 2048)

    def test_private_preparation_progress_has_no_success_on_failure_or_ordinary_opt_in(self):
        diagnostics = io.StringIO()
        arguments = SimpleNamespace(verb="owner-prepare-store-root6-transition", preparation_progress=True)
        with redirect_stderr(diagnostics):
            with self.assertRaisesRegex(ValueError, "synthetic failure"):
                with TOOL._private_preparation_progress(arguments):
                    TOOL.report_preparation_progress("transition_prepare", 0, 1)
                    raise ValueError("synthetic failure")
            TOOL.report_preparation_progress("preparation_complete", 1, 1)
        frames = [json.loads(line) for line in diagnostics.getvalue().splitlines()]
        self.assertEqual([frame["phase"] for frame in frames], ["transition_prepare"])
        with self.assertRaises(ValueError):
            with TOOL._private_preparation_progress(SimpleNamespace(verb="capabilities", preparation_progress=True)):
                self.fail("ordinary verb admitted")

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
        open_error: Exception | None = None,
    ) -> tuple[int, dict[str, object]]:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "bridge.json"
            response_path = Path(temporary) / "bridge-response.json"
            path.write_text(json.dumps(request), encoding="utf-8")
            @contextmanager
            def read_setup(*_args, **_kwargs):
                if open_error is not None:
                    raise open_error
                yield facade

            with patch.object(
                TOOL.MissionInterface, "open", return_value=facade, side_effect=open_error,
            ), patch.object(TOOL.MissionInterface, "open_read_setup", side_effect=read_setup):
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
                "owner-migrate-model-policy",
                "owner-transition-model-policy",
                "owner-transition-scientific-purpose",
                "owner-bind-scientific-context",
                "owner-initialize-scientific-context",
                "owner-revise-scientific-context",
                "owner-maintain-owner-content-storage",
                "owner-reauthorize-mission",
                "owner-prepare-dot6-backup",
                "owner-upgrade-dot6-status",
                "owner-upgrade-dot6-successor",
                "owner-asr0a-preflight",
                "owner-claim-asr0a-source",
                "owner-create-asr0a-backup",
                "owner-inspect-asr0a-backup",
                "owner-finalize-asr0a-source",
                "owner-prepare-asr0a-export",
                "owner-accept-asr0a-receiver",
                "owner-finalize-asr0a-export",
                "owner-preempt-asr0a-claim",
                "owner-prepare-store-root6-prerequisites",
                "owner-inspect-prepared-target",
                "owner-prepare-store-root6-transition",
                "owner-open-store-root6-runtime",
                "owner-prepare-stopped-schema13-transition",
                "owner-transition-stopped-schema13",
                "owner-recover-checkpoint-source",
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
        self.assertEqual(
            payload["host_bridge"]["actions"],
            {
                **{
                    action: {"owner_method": action} for action in (
                        "prepare_recovery_source", "read_recovery_source", "reconcile_recovery_source",
                        "issue_participant_formal_grant", "execute_participant_formal",
                        "open_participant_admission_case", "admit_participant_runtime", "read_organization",
                        "execute_organization_operation", "participant_orientation", "original_participant_operation",
                        "execute_participant_semantic_operation", "execute_participant_research_read",
                        "capture_participant_material_observation", "validate_semantic_request",
                    )
                },
                "execute_participant_formal_attempt": {"owner_method": "formal_attempt_runtime"},
                "authorize_executive_epoch": {
                    "owner_method": "authorize_executive_epoch_from_owner"
                },
                "validate_suspended_epoch_cut": {
                    "owner_method": "validate_suspended_epoch_cut_from_owner"
                },
                "bind_executive_epoch": {
                    "owner_method": "bind_executive_epoch_from_owner"
                },
                "execute_semantic_operation": {
                    "owner_method": "execute_semantic_operation"
                },
                "execute_research_read": {
                    "owner_method": "execute_research_read"
                },
                "issue_candidate_a1_review_grant": {
                    "owner_method": "issue_candidate_a1_review_grant"
                },
                "execute_candidate_a1_review": {
                    "owner_method": "execute_candidate_a1_review"
                },
                "open_complete_claim_admission_case": {
                    "owner_method": "open_complete_claim_admission_case"
                },
                "issue_admission_review_grant": {
                    "owner_method": "issue_admission_review_grant"
                },
                "issue_admission_decision_grant": {
                    "owner_method": "issue_admission_decision_grant"
                },
                "execute_admission_review": {
                    "owner_method": "execute_admission_review"
                },
                "execute_admission_decision": {
                    "owner_method": "execute_admission_decision"
                },
                "execute_formal_attempt": {
                    "owner_method": "formal_attempt_runtime"
                },
                "reconstruct": {"owner_method": "reconstruct"},
                "host_snapshot": {"owner_method": "host_snapshot"},
                "observe_mission": {"owner_method": "observe_mission"},
                "capture_native_material_observation": {
                    "owner_method": "capture_native_material_observation"
                },
                "fence_mission": {
                    "owner_method": "fence_mission_from_owner"
                },
                "record_direct_failed_executive_epoch": {
                    "owner_method": (
                        "record_direct_failed_executive_epoch_from_owner"
                    )
                },
            },
        )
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
            all(
                "direct execution is blocked" in value
                for value in mutating_usage.values()
            )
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

    def test_asr0a_owner_derives_fixed_paths_release_and_backup_identity(self) -> None:
        self.assertNotIn(
            "owner-create-asr0a-backup", [item["verb"] for item in TOOL._CLI_PROJECTION["verbs"]]
        )
        with tempfile.TemporaryDirectory() as temporary:
            state_root = Path(temporary) / "state"
            workspace = state_root / "projects" / TOOL.DOT6_MISSION_ID
            workspace.mkdir(parents=True)
            request_path = Path(temporary) / "request.json"
            request_path.write_text(
                json.dumps(
                    {
                        "schema_version": TOOL.ASR0A_BACKUP_OWNER_REQUEST_SCHEMA_VERSION,
                        "mission_id": TOOL.DOT6_MISSION_ID,
                        "generation_id": "generation-0123456789abcdef",
                    }
                ),
                encoding="utf-8",
            )
            backup = SimpleNamespace(path=workspace / "backups" / "result")
            report = object()
            sealed_report = {
                "schema_version": "mathematical_research.installed_current_backup.v1",
                "manifest_sha256": "a" * 64,
            }
            checkpoint_source = object()
            store = SimpleNamespace(
                paths=TOOL.WorkspacePaths.from_root(workspace),
                inspect_claimed_checkpoint_source_for_pending=(
                    lambda **_kwargs: checkpoint_source
                ),
            )
            with (
                patch.object(TOOL, "MISSION_STATE_ROOT", state_root),
                patch.object(TOOL, "_asr0a_store", return_value=store),
                patch.object(
                    TOOL,
                    "_read_owner_release_commit",
                    return_value="b" * 40,
                ),
                patch.object(
                    TOOL,
                    "create_installed_current_backup",
                    return_value=(backup, report),
                ) as create,
                patch.object(TOOL, "asdict", return_value=sealed_report),
            ):
                stream = io.StringIO()
                with redirect_stdout(stream):
                    exit_code = TOOL.main(
                        [
                            "owner-create-asr0a-backup",
                            "--request",
                            str(request_path.resolve()),
                            "--format",
                            "json",
                        ]
                    )
            self.assertEqual(exit_code, 0, stream.getvalue())
            payload = json.loads(stream.getvalue())
            self.assertEqual(payload["data"]["generation_id"], "generation-0123456789abcdef")
            call = create.call_args.kwargs
            self.assertEqual(call["backup_id"], "asr0a.generation-0123456789abcdef")
            self.assertEqual(call["mission_id"], TOOL.DOT6_MISSION_ID)
            self.assertEqual(call["project_id"], TOOL.DOT6_PROJECT_ID)
            self.assertEqual(call["installed_release_root"], TOOL.REPO_ROOT)
            self.assertEqual(call["executing_release_sha"], "b" * 40)
            self.assertEqual(call["store"].paths.root, workspace.resolve())
            self.assertEqual(call["cas"].root, workspace.resolve())
            self.assertIs(call["checkpoint_source"], checkpoint_source)

            # Accepted export finalization consumes its exact manifest/source
            # identity, not another full database/CAS or release inspection.
            backup_id = "asr0a.generation-0123456789abcdef"
            source = SimpleNamespace(mission_id=TOOL.DOT6_MISSION_ID, source_incarnation="c" * 64)
            manifest = SimpleNamespace(backup_id=backup_id, checkpoint_source=source)
            store.finalize_claimed_checkpoint_source = Mock(return_value="finalized")
            request_path.write_text(json.dumps({
                "schema_version": TOOL.ASR0A_SOURCE_FINALIZE_OWNER_REQUEST_SCHEMA_VERSION,
                "mission_id": TOOL.DOT6_MISSION_ID,
                "generation_id": "generation-0123456789abcdef",
                "manifest_sha256": "a" * 64,
            }), encoding="utf-8")
            with (
                patch.object(TOOL, "_asr0a_store", return_value=store),
                patch.object(TOOL, "_read_pinned_completed_backup_manifest", return_value=manifest) as read_manifest,
                patch.object(TOOL, "inspect_installed_current_backup", side_effect=AssertionError("finalization must not re-audit")),
                patch.object(TOOL, "_read_owner_release_commit", side_effect=AssertionError("finalization must not reopen release custody")),
            ):
                result = TOOL._run_owner_finalize_asr0a_source(
                    SimpleNamespace(request=str(request_path)),
                    {"workspace_root": None, "project_id": None, "mission_id": None},
                )
                self.assertEqual(result["disposition"], "finalized")
                read_manifest.assert_called_once_with(
                    store.paths.backups / backup_id, expected_manifest_sha256="a" * 64,
                )
                store.finalize_claimed_checkpoint_source.assert_called_once_with(
                    mission_id=TOOL.DOT6_MISSION_ID,
                    expected_source_incarnation="c" * 64, claim_id=backup_id,
                )
                store.finalize_claimed_checkpoint_source.reset_mock()
                source.mission_id = "mission.other"
                with self.assertRaises(TOOL.MissionInterfaceError) as wrong_source:
                    TOOL._run_owner_finalize_asr0a_source(
                        SimpleNamespace(request=str(request_path)),
                        {"workspace_root": None, "project_id": None, "mission_id": None},
                    )
                self.assertEqual(wrong_source.exception.code, "checkpoint_source_binding_invalid")
                store.finalize_claimed_checkpoint_source.assert_not_called()

    def test_asr0a_completed_manifest_pin_is_inspection_only(self) -> None:
        base = {
            "schema_version": TOOL.ASR0A_BACKUP_OWNER_REQUEST_SCHEMA_VERSION,
            "mission_id": TOOL.DOT6_MISSION_ID, "generation_id": "fixture-generation",
        }
        options = {"workspace_root": None, "project_id": None, "mission_id": None}
        with tempfile.TemporaryDirectory() as temporary:
            request_path = Path(temporary) / "request.json"
            arguments = SimpleNamespace(request=str(request_path))
            for invalid, inspecting in (
                ({**base, "expected_manifest_sha256": "1" * 64}, False),
                ({**base, "expected_manifest_sha256": "wrong"}, True),
                ({**base, "expected_manifest_sha256": None}, True),
                ({**base, "expected_manifest_sha256": "1" * 64, "existing_source": {}}, True),
            ):
                request_path.write_text(json.dumps(invalid), encoding="utf-8")
                with self.subTest(request=invalid), self.assertRaises(ValueError):
                    TOOL._run_owner_create_asr0a_backup(arguments, options, inspect_existing=inspecting)
            request_path.write_text(json.dumps({**base, "expected_manifest_sha256": "1" * 64}), encoding="utf-8")
            workspace = Path(temporary) / "workspace"
            workspace.mkdir()
            store = SimpleNamespace(paths=TOOL.WorkspacePaths.from_root(workspace))
            backup = SimpleNamespace(path=Path(temporary) / "backup")
            with (
                patch.object(TOOL, "_asr0a_store", return_value=store),
                patch.object(TOOL, "_read_owner_release_commit", return_value="a" * 40),
                patch.object(TOOL, "inspect_installed_current_backup", return_value=(backup, object())) as inspect,
                patch.object(TOOL, "_portable_backup_report_from_verified", return_value=object()),
                patch.object(TOOL, "asdict", return_value={}),
            ):
                TOOL._run_owner_create_asr0a_backup(arguments, options, inspect_existing=True)
            self.assertEqual(inspect.call_args.kwargs["expected_manifest_sha256"], "1" * 64)

    def test_asr0a_owner_rejects_caller_paths_and_open_request_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            request_path = Path(temporary) / "request.json"
            base = {
                "schema_version": TOOL.ASR0A_BACKUP_OWNER_REQUEST_SCHEMA_VERSION,
                "mission_id": TOOL.DOT6_MISSION_ID,
                "generation_id": "generation-0123456789abcdef",
            }
            request_path.write_text(json.dumps(base), encoding="utf-8")
            stream = io.StringIO()
            with redirect_stdout(stream):
                exit_code = TOOL.main(
                    [
                        "owner-create-asr0a-backup",
                        "--workspace-root",
                        str(Path(temporary).resolve()),
                        "--request",
                        str(request_path.resolve()),
                        "--format",
                        "json",
                    ]
                )
            self.assertEqual(exit_code, 2)
            self.assertEqual(
                json.loads(stream.getvalue())["errors"][0]["code"],
                "invalid_invocation",
            )

            request_path.write_text(
                json.dumps({**base, "closure_id": "caller-selected"}),
                encoding="utf-8",
            )
            stream = io.StringIO()
            with redirect_stdout(stream):
                exit_code = TOOL.main(
                    [
                        "owner-create-asr0a-backup",
                        "--request",
                        str(request_path.resolve()),
                        "--format",
                        "json",
                    ]
                )
            self.assertEqual(exit_code, 2)
            self.assertIn(
                "wrong closed shape",
                json.loads(stream.getvalue())["errors"][0]["message"],
            )

    def test_store_schema12_owner_requests_reject_ambiguous_targets_before_path_access(self) -> None:
        options = {"workspace_root": None, "project_id": None, "mission_id": None}
        common = {
            "mission_id": TOOL.DOT6_MISSION_ID,
            "workspace_root": "unused-workspace",
            "target_release_sha": "2" * 40,
        }
        prerequisites = {
            **common,
            "source_release_sha": "1" * 40,
            "source_backup_id": "source",
            "migration_id": "migration",
            "target_backup_id": "target",
        }
        preparation = {
            **prerequisites, "operation": "prepare",
            "exchange_database": "unused-exchange",
            "source_backup_manifest_sha256": "3" * 64,
            "target_backup_manifest_sha256": "4" * 64,
        }
        runtime = {
            **common, "operation": "runtime",
            "exchange_database": "unused-exchange",
            "target_backup_manifest_sha256": "4" * 64,
            "target_logical_sha256": "5" * 64,
            "target_project_commit": 11,
            "target_root_digest": "6" * 64,
            "target_transition_head": "7" * 64,
            "canonical_authority_digest": "8" * 64,
        }
        routes = (
            (TOOL._run_owner_prepare_store_root6_prerequisites, prerequisites,
             TOOL.STORE_ROOT6_PREREQUISITES_OWNER_REQUEST_SCHEMA_VERSION,
             TOOL.STORE_ROOT6_PREREQUISITES_OWNER_REQUEST_SCHEMA_VERSION_V3),
            (TOOL._run_owner_prepare_store_root6_transition, preparation,
             TOOL.STORE_ROOT6_TRANSITION_OWNER_REQUEST_SCHEMA_VERSION,
             TOOL.STORE_ROOT6_TRANSITION_OWNER_REQUEST_SCHEMA_VERSION_V3),
            (TOOL._run_owner_open_store_root6_runtime, runtime,
             TOOL.STORE_ROOT6_TRANSITION_OWNER_REQUEST_SCHEMA_VERSION,
             TOOL.STORE_ROOT6_TRANSITION_OWNER_REQUEST_SCHEMA_VERSION_V3),
        )
        for owner, fields, schema_v1, schema_v3 in routes:
            valid = {**fields, "schema_version": schema_v3, "target_schema_version": 12}
            invalid_requests = [
                {**valid, "target_schema_version": target}
                for target in (None, False, True, 9, 10, 11, 13, 12.0, "12")
            ] + [
                {key: value for key, value in valid.items() if key != "target_schema_version"},
                {key: value for key, value in valid.items() if key != "mission_id"},
                {**valid, "unexpected": True},
                {**valid, "schema_version": schema_v1},
                {**valid, "schema_version": schema_v3.replace(".v3", ".v2")},
                {**valid, "schema_version": schema_v3.replace(".v3", ".v4")},
            ]
            for request in invalid_requests:
                with self.subTest(owner=owner.__name__, request=request):
                    with (
                        patch.object(TOOL, "_read_request", return_value=request),
                        patch.object(TOOL, "_store_root6_prerequisite_paths") as prerequisite_paths,
                        patch.object(TOOL, "_store_root6_paths") as transition_paths,
                        patch.object(TOOL, "_read_owner_release_commit") as release,
                    ):
                        with self.assertRaises(ValueError):
                            owner(SimpleNamespace(request="unused"), options)
                    prerequisite_paths.assert_not_called()
                    transition_paths.assert_not_called()
                    release.assert_not_called()

    def test_store_schema12_generation_pair_does_not_admit_schema9_or_other_targets(self) -> None:
        def backup(schema_version: int, root_digest_version: int, commit: int):
            return SimpleNamespace(manifest=SimpleNamespace(store=SimpleNamespace(
                schema_version=schema_version, root_digest_version=root_digest_version,
                operating_mode="mission_runtime", current_writer_epoch=None,
                writer_lifecycle="quiesced", project_commit_id=commit,
                transition_head="a" * 64,
            )))

        TOOL._validate_store_root6_generations(backup(9, 5, 1), backup(10, 6, 2))
        TOOL._validate_store_root6_generations(
            backup(10, 6, 1), backup(12, 6, 2), target_schema_version=12,
        )
        for source_generation, target_generation in (
            ((9, 5), (12, 6)), ((10, 5), (12, 6)), ((11, 6), (12, 6)),
            ((10, 6), (10, 6)), ((10, 6), (12, 5)), ((10, 6), (11, 6)),
        ):
            with self.subTest(source=source_generation, target=target_generation):
                with self.assertRaises(ValueError):
                    TOOL._validate_store_root6_generations(
                        backup(*source_generation, 1), backup(*target_generation, 2),
                        target_schema_version=12,
                    )
        with self.assertRaises(ValueError):
            TOOL._validate_store_root6_generations(backup(10, 6, 1), backup(12, 6, 2))
        for invalid_target in (True, 12.0, "12", 9, 11, 13):
            with self.subTest(invalid_target=invalid_target), self.assertRaises(ValueError):
                TOOL._validate_store_root6_generations(
                    backup(10, 6, 1), backup(12, 6, 2), target_schema_version=invalid_target,
                )

    def test_store_schema12_quiesce_rejects_stale_source_before_writer_release(self) -> None:
        paths = SimpleNamespace(database=Path("unused-workspace.sqlite3"))
        store = Mock()
        store.read_metadata.return_value = {
            "schema_version": 9, "root_digest_version": 5, "operating_mode": "mission_runtime",
            "lifecycle": "active", "current_writer_epoch": 1,
        }
        with (
            patch.object(TOOL, "_sqlite_journal_mode", return_value="wal"),
            patch.object(TOOL.WorkspaceStore, "open", return_value=store),
            patch.object(TOOL, "MissionInterface"),
            patch.object(TOOL, "EvidenceCAS"),
        ):
            with self.assertRaisesRegex(ValueError, "schema10/root6"):
                TOOL._quiesce_and_seal_store_root6_source(
                    paths=paths, mission_id=TOOL.DOT6_MISSION_ID, target_schema_version=12,
                )
        store.reissue_writer_lease.assert_not_called()
        store.release_writer.assert_not_called()
        store.checkpoint_wal.assert_not_called()


    def test_store_root6_prerequisite_owner_runs_real_quiesce_migration_and_replay(
        self,
    ) -> None:
        self._assert_store_root6_real_migration_and_runtime(target_schema_version=10)

    def test_store_schema12_prerequisite_owner_runs_real_quiesce_migration_and_replay(self) -> None:
        try:
            self._assert_store_root6_real_migration_and_runtime(
                target_schema_version=12, successor_reuse=True, inspect_prepared=True,
            )
        except TOOL.MissionInterfaceError as failure:
            # The closed staging reporter retains only the raised traceback's
            # type/file/line, so expose the original failure, not its CLI wrapper.
            while failure.__cause__ is not None:
                failure = failure.__cause__
            raise failure from None

    def _assert_store_root6_real_migration_and_runtime(
        self, *, target_schema_version: int, inspect_prepared: bool = False,
        successor_reuse: bool = False,
    ) -> None:
        import test_workspace_recovery as recovery_fixture
        import test_workspace_schema10_migration as schema10_fixture
        import test_workspace_schema12_migration as schema12_fixture
        from research_core.workspace_paths import stable_principal_owner_binding

        source_schema, source_root = (9, 5) if target_schema_version == 10 else (10, 6)
        fixture = recovery_fixture.WorkspaceRecoveryTests(methodName="runTest")
        fixture.fixture_project_id = TOOL.DOT6_PROJECT_ID
        fixture.fixture_mission_id = TOOL.DOT6_MISSION_ID
        with patch.object(
            schema10_fixture.WorkspaceStore,
            "initialize_direct_mission_workspace",
            side_effect=(
                schema10_fixture.initialize_schema9_fixture
                if target_schema_version == 10 else schema12_fixture.initialize_schema10_fixture
            ),
        ):
            fixture.setUp()
        try:
            principal = TOOL.attest_current_principal()
            _lease, checkpoint = fixture.complete_checkpoint_and_keep_writer(
                writer_owner=stable_principal_owner_binding(principal)
            )
            self.assertEqual(
                TOOL._sqlite_journal_mode(fixture.paths.database), "wal"
            )
            target_release_root, target_release_sha = (
                fixture.installed_release_fixture()
            )
            source_release_sha = "e" * 40
            request = {
                "schema_version": (
                    TOOL.STORE_ROOT6_PREREQUISITES_OWNER_REQUEST_SCHEMA_VERSION
                ),
                "mission_id": TOOL.DOT6_MISSION_ID,
                "workspace_root": str(fixture.paths.root),
                "source_release_sha": source_release_sha,
                "target_release_sha": target_release_sha,
                "source_backup_id": "root6-prerequisite-source",
                "migration_id": "root6-prerequisite-migration",
                "target_backup_id": "root6-prerequisite-target",
            }
            request_path = fixture.root / "root6-prerequisites-real.json"
            if target_schema_version == 12:
                request.update(
                    schema_version=TOOL.STORE_ROOT6_PREREQUISITES_OWNER_REQUEST_SCHEMA_VERSION_V3,
                    target_schema_version=12,
                )
            request_path.write_text(json.dumps(request), encoding="utf-8")
            options = {
                "workspace_root": None,
                "project_id": None,
                "mission_id": None,
                "format": "json",
            }
            with (
                patch.object(
                    TOOL,
                    "_store_root6_prerequisite_paths",
                    return_value=fixture.paths,
                ),
                patch.object(
                    TOOL,
                    "_read_owner_release_commit",
                    return_value=target_release_sha,
                ),
                patch.object(TOOL, "REPO_ROOT", target_release_root),
                patch.object(
                    TOOL,
                    "_store_root6_sealed_runtime_facts",
                    wraps=TOOL._store_root6_sealed_runtime_facts,
                ) as source_sealed_facts,
            ):
                preparation_diagnostics = io.StringIO()
                progress_arguments = SimpleNamespace(
                    request=str(request_path), preparation_progress=True,
                    verb="owner-prepare-store-root6-prerequisites",
                )
                with redirect_stderr(preparation_diagnostics), TOOL._private_preparation_progress(progress_arguments):
                    first = TOOL._run_owner_prepare_store_root6_prerequisites(progress_arguments, options)
                with self.assertRaises(TOOL.WorkspaceIntegrityError):
                    TOOL.WorkspaceStore.open(
                        fixture.paths,
                        expected_project_id=TOOL.DOT6_PROJECT_ID,
                    )
                with _no_repeated_preparation_audits():
                    replay = TOOL._run_owner_prepare_store_root6_prerequisites(
                        SimpleNamespace(request=str(request_path)), options
                    )

            progress_frames = [json.loads(line) for line in preparation_diagnostics.getvalue().splitlines()]
            self.assertEqual(progress_frames[-1]["phase"], "preparation_complete")
            self.assertEqual([frame["sequence"] for frame in progress_frames], list(range(1, len(progress_frames) + 1)))
            phases = {frame["phase"] for frame in progress_frames}
            self.assertTrue({"source_seal", "source_backup", "source_verify", "migration_execute",
                             "target_backup", "target_verify", "final_invariants"}.issubset(phases))
            if target_schema_version == 12:
                self.assertTrue({"index_source_ingest", "index_occurrence_build", "index_audit_sources"}.issubset(phases))
            self.assertEqual(source_sealed_facts.call_count, 2)
            for call in source_sealed_facts.call_args_list:
                self.assertEqual(call.args, ())
                self.assertEqual(call.kwargs, {
                    "paths": fixture.paths, "mission_id": TOOL.DOT6_MISSION_ID,
                })
            self.assertEqual(replay, first)
            self.assertEqual(first["status"], "prepared")
            self.assertEqual(first["source_schema_version"], source_schema)
            self.assertEqual(first["source_root_digest_version"], source_root)
            self.assertEqual(first["target_schema_version"], target_schema_version)
            self.assertEqual(first["target_root_digest_version"], 6)
            self.assertEqual(first["writer_lifecycle"], "quiesced")
            self.assertEqual(first["normalized_journal_mode"], "delete")
            self.assertEqual(
                first["migration_attempt_id"],
                "root6-prerequisite-migration.attempt.0001",
            )
            self.assertEqual(first["mission_start_effect"], "none")
            self.assertEqual(first["release_selection_effect"], "none")
            self.assertEqual(first["provider_effect"], "none")
            self.assertEqual(first["canonical_effect"], "none")

            source, source_portable = TOOL.inspect_portable_backup_set(
                fixture.paths.backups / request["source_backup_id"],
                expected_manifest_sha256=first["source_backup_manifest_sha256"],
            )
            target, target_portable = TOOL.inspect_portable_backup_set(
                fixture.paths.backups / request["target_backup_id"],
                expected_manifest_sha256=first["target_backup_manifest_sha256"],
            )
            self.assertEqual(
                first["source_backup_manifest_sha256"],
                source.manifest.manifest_sha256,
            )
            self.assertEqual(
                first["target_backup_manifest_sha256"],
                target.manifest.manifest_sha256,
            )
            self.assertEqual(
                (
                    source_portable.checkpoint_id,
                    source_portable.checkpoint_sha256,
                    source_portable.checkpoint_project_commit,
                ),
                (
                    checkpoint.document["checkpoint_id"],
                    checkpoint.digest_sha256,
                    checkpoint.document["project_commit"],
                ),
            )
            self.assertEqual(
                (
                    target_portable.checkpoint_id,
                    target_portable.checkpoint_sha256,
                    target_portable.checkpoint_project_commit,
                ),
                (
                    source_portable.checkpoint_id,
                    source_portable.checkpoint_sha256,
                    source_portable.checkpoint_project_commit,
                ),
            )
            if source_root == 6:
                with self.assertRaises(TOOL.WorkspaceIntegrityError):
                    fixture.store.read_metadata()
            # Inspect the sealed source's exact metadata without pretending an
            # ordinary root6 Store read acquired continuing sealed-read authority.
            with fixture.store.snapshot_connection() as connection:
                live = dict(fixture.store._metadata(connection))
            self.assertEqual(live["schema_version"], source_schema)
            self.assertEqual(live["root_digest_version"], source_root)
            self.assertEqual(live["lifecycle"], "quiesced")
            self.assertIsNone(live["current_writer_epoch"])
            for database in (
                fixture.paths.database,
                source.path / source.manifest.sqlite_relative_path,
                target.path / target.manifest.sqlite_relative_path,
            ):
                self.assertEqual(TOOL._sqlite_journal_mode(database), "delete")
                self.assertFalse(
                    any(
                        Path(str(database) + suffix).exists()
                        for suffix in ("-journal", "-wal", "-shm")
                    )
                )

            if inspect_prepared:
                from systems.mathematical_research.packages.operational_backup import contract as framing
                selected = {key: first[key] for key in framing.PREPARED_REQUEST_FIELDS if key != "inspection_release_sha"}
                selected["inspection_release_sha"] = target_release_sha
                inspect_path = fixture.root / "prepared-target-inspect.json"
                inspect_request = {"schema_version": framing.PREPARED_OWNER_REQUEST_SCHEMA, "request": selected}
                inspect_path.write_text(json.dumps(inspect_request), encoding="utf-8")
                retained_roots = (
                    source.path,
                    target.path,
                    fixture.paths.recovery / f"migration-{selected['migration_id']}",
                )
                original_files = {
                    path: TOOL._sqlite_file_sha256(path)
                    for parent in retained_roots for path in parent.rglob("*") if path.is_file()
                }
                original_files[fixture.paths.database] = TOOL._sqlite_file_sha256(fixture.paths.database)
                with (
                    _no_repeated_preparation_audits(),
                    patch.object(TOOL, "_store_root6_prerequisite_paths", return_value=fixture.paths),
                    patch.object(TOOL, "_read_owner_release_commit", return_value=target_release_sha),
                    patch.object(TOOL, "REPO_ROOT", target_release_root),
                    patch.object(TOOL, "execute_offline_migration", side_effect=AssertionError("must not execute")),
                    patch.object(TOOL, "rebackup_verified_offline_migration", side_effect=AssertionError("must not rebackup")),
                    patch.object(TOOL, "_publish_store_root6_exchange", side_effect=AssertionError("must not publish")),
                ):
                    inspected = TOOL._run_owner_inspect_prepared_target(SimpleNamespace(request=str(inspect_path)), options)
                    self.assertEqual(inspected["schema_version"], "mathematical_research.prepared_target_owner.v3")
                    self.assertEqual(inspected, TOOL._run_owner_inspect_prepared_target(SimpleNamespace(request=str(inspect_path)), options))
                    self.assertEqual(inspected["request"], selected)
                    self.assertEqual(inspected["portable"]["manifest_sha256"], first["target_backup_manifest_sha256"])
                    for field in ("migration_attempt_id", "migration_plan_sha256", "target_backup_manifest_sha256"):
                        altered = dict(selected)
                        altered[field] = "wrong.attempt.0001" if field == "migration_attempt_id" else "f" * 64
                        inspect_path.write_text(json.dumps({**inspect_request, "request": altered}), encoding="utf-8")
                        with self.assertRaises(TOOL.MissionInterfaceError):
                            TOOL._run_owner_inspect_prepared_target(SimpleNamespace(request=str(inspect_path)), options)
                    inspect_path.write_text(json.dumps(inspect_request), encoding="utf-8")
                    with patch.object(TOOL, "_store_root6_sealed_runtime_facts", side_effect=AssertionError("export must not audit live Store")):
                        self.assertEqual(inspected, TOOL._run_owner_inspect_prepared_target(SimpleNamespace(request=str(inspect_path)), options))

                    # A later code release authenticates the retained preparation
                    # under its own installer record, without rebinding the
                    # canonical authority origin or rebuilding the target.
                    later_sha = "d" * 40
                    later_root = target_release_root.parent / later_sha
                    later_canonical = later_root / target.manifest.canonical.path
                    later_canonical.parent.mkdir(parents=True)
                    later_canonical.write_bytes(fixture.canonical_bytes)
                    record_name = ".vector-mosaic-rh-mission-release.json"
                    later_record = json.loads((target_release_root / record_name).read_bytes())
                    later_record.update(
                        release_sha=later_sha,
                        bundle_sha256=hashlib.sha256(b"later-installed-bundle").hexdigest(),
                    )
                    later_record_bytes = recovery_fixture.canonical_json_bytes(later_record)
                    (later_root / record_name).write_bytes(later_record_bytes)
                    later_selected = {**selected, "inspection_release_sha": later_sha}
                    with (
                        patch.object(TOOL, "_read_owner_release_commit", return_value=later_sha),
                        patch.object(TOOL, "REPO_ROOT", later_root),
                    ):
                        with self.assertRaisesRegex(ValueError, "executing installed release"):
                            TOOL._run_owner_inspect_prepared_target(SimpleNamespace(request=str(inspect_path)), options)
                        inspect_path.write_text(json.dumps({**inspect_request, "request": later_selected}), encoding="utf-8")
                        later_inspected = TOOL._run_owner_inspect_prepared_target(SimpleNamespace(request=str(inspect_path)), options)
                        self.assertEqual(later_inspected["request"], later_selected)
                        self.assertEqual(later_inspected["request"]["target_release_sha"], target_release_sha)
                        for field in ("source_portable", "portable"):
                            self.assertEqual(later_inspected[field], inspected[field])
                        self.assertEqual(later_inspected["owner"], {
                            "executing_release_sha": later_sha,
                            "installed_release_record_sha256": hashlib.sha256(later_record_bytes).hexdigest(),
                            "installed_release_bundle_sha256": later_record["bundle_sha256"],
                            "canonical_source_commit": inspected["owner"]["canonical_source_commit"],
                        })
                        self.assertNotEqual(
                            framing.prepared_generation(later_selected), framing.prepared_generation(selected),
                        )
                        # Exercise the ordinary installer-record validator, not
                        # only the executing-release request comparison above.
                        (later_root / record_name).write_bytes(recovery_fixture.canonical_json_bytes({
                            **later_record, "release_sha": target_release_sha,
                        }))
                        with self.assertRaises(TOOL.MissionInterfaceError) as mismatched_record:
                            TOOL._run_owner_inspect_prepared_target(SimpleNamespace(request=str(inspect_path)), options)
                        self.assertEqual(mismatched_record.exception.code, "installed_release_invalid")
                        (later_root / record_name).write_bytes(later_record_bytes)
                        later_canonical.write_bytes(fixture.canonical_bytes + b"\n")
                        with self.assertRaises(TOOL.MissionInterfaceError) as changed_canonical:
                            TOOL._run_owner_inspect_prepared_target(SimpleNamespace(request=str(inspect_path)), options)
                        self.assertEqual(changed_canonical.exception.code, "canonical_binding_stale")

                    # Exporting the exact prerequisite source authenticates its
                    # saved migration binding without auditing/rebuilding the
                    # already prepared target or claiming a checkpoint source.
                    from research_core import migration_executor
                    later_canonical.write_bytes(fixture.canonical_bytes)
                    existing_source = {
                        "inspection_release_sha": later_sha,
                        "source_backup_id": selected["source_backup_id"],
                        "source_backup_manifest_sha256": selected["source_backup_manifest_sha256"],
                        "migration_id": selected["migration_id"],
                    }
                    existing_request = {
                        "schema_version": TOOL.ASR0A_BACKUP_OWNER_REQUEST_SCHEMA_VERSION,
                        "mission_id": TOOL.DOT6_MISSION_ID,
                        "generation_id": "existing-prerequisite-source",
                        "existing_source": existing_source,
                    }
                    existing_path = fixture.root / "existing-source-inspect.json"
                    existing_path.write_text(json.dumps(existing_request), encoding="utf-8")
                    existing_arguments = SimpleNamespace(request=str(existing_path))
                    with (
                        patch.object(TOOL, "_asr0a_store", return_value=fixture.store),
                        patch.object(TOOL, "_read_owner_release_commit", return_value=later_sha),
                        patch.object(TOOL, "REPO_ROOT", later_root),
                        patch.object(TOOL, "create_installed_current_backup", side_effect=AssertionError("must not create a backup")),
                        patch.object(migration_executor, "_inspect_database", side_effect=AssertionError("must not audit the target")),
                    ):
                        existing = TOOL._run_owner_create_asr0a_backup(existing_arguments, options, inspect_existing=True)
                        self.assertEqual(existing["backup_id"], selected["source_backup_id"])
                        self.assertEqual(existing["portable"], inspected["source_portable"])
                        self.assertEqual(existing["executing_release_sha"], later_sha)
                        for effect in ("writer_leases_created", "mission_mutations", "lifecycle_mutations", "host_effects", "provider_effects"):
                            self.assertEqual(existing[effect], 0)
                        with self.assertRaisesRegex(ValueError, "inspection-only"):
                            TOOL._run_owner_create_asr0a_backup(existing_arguments, options)
                        existing_path.write_text(json.dumps({
                            **existing_request, "existing_source": {
                                **existing_source, "source_backup_manifest_sha256": "0" * 64,
                            },
                        }), encoding="utf-8")
                        with self.assertRaises(TOOL.MissionInterfaceError) as foreign_manifest:
                            TOOL._run_owner_create_asr0a_backup(existing_arguments, options, inspect_existing=True)
                        self.assertEqual(foreign_manifest.exception.code, "backup_manifest_mismatch")
                        existing_path.write_text(json.dumps(existing_request), encoding="utf-8")
                        read_object = migration_executor._read_object

                        def changed_plan(path, **kwargs):
                            value = read_object(path, **kwargs)
                            return {**value, "plan_sha256": "0" * 64} if path.name == "migration_state.json" else value

                        with patch.object(migration_executor, "_read_object", side_effect=changed_plan):
                            with self.assertRaises(TOOL.MissionInterfaceError) as foreign_plan:
                                TOOL._run_owner_create_asr0a_backup(existing_arguments, options, inspect_existing=True)
                        self.assertEqual(foreign_plan.exception.code, "migration_result_stale")
                        with patch.object(TOOL, "_store_root6_sealed_runtime_facts", side_effect=AssertionError("retained source export must not audit live Store")):
                            self.assertEqual(existing, TOOL._run_owner_create_asr0a_backup(existing_arguments, options, inspect_existing=True))
                retained_files = {
                    path: TOOL._sqlite_file_sha256(path)
                    for parent in retained_roots for path in parent.rglob("*") if path.is_file()
                }
                retained_files[fixture.paths.database] = TOOL._sqlite_file_sha256(fixture.paths.database)
                self.assertEqual(original_files, retained_files)

            exchange_database = (
                fixture.paths.recovery
                / ".store-root6-exchange"
                / "workspace.sqlite3"
            )
            runtime_release_sha = target_release_sha
            if successor_reuse:
                from research_core import migration_executor, workspace_recovery

                retained_roots = (
                    source.path, target.path,
                    fixture.paths.recovery / f"migration-{request['migration_id']}",
                )

                def retained_identity():
                    return {
                        path: (TOOL._sqlite_file_sha256(path), path.stat().st_ino,
                               path.stat().st_mode & 0o777)
                        for parent in retained_roots for path in parent.rglob("*")
                        if path.is_file()
                    }

                retained_before = retained_identity()
                live_before = TOOL._sqlite_file_sha256(fixture.paths.database)
                successor_sha = "d" * 40
                successor_root = target_release_root.parent / successor_sha
                successor_canonical = successor_root / target.manifest.canonical.path
                successor_canonical.parent.mkdir(parents=True, exist_ok=True)
                successor_canonical.write_bytes(fixture.canonical_bytes)
                record_name = ".vector-mosaic-rh-mission-release.json"
                successor_record = json.loads((target_release_root / record_name).read_bytes())
                successor_record.update(
                    release_sha=successor_sha,
                    bundle_sha256=hashlib.sha256(b"compatible-successor-bundle").hexdigest(),
                )
                (successor_root / record_name).write_bytes(
                    recovery_fixture.canonical_json_bytes(successor_record)
                )
                successor_request = {**request, "target_release_sha": successor_sha}
                successor_path = fixture.root / "root6-prerequisites-successor.json"
                successor_path.write_text(json.dumps(successor_request), encoding="utf-8")
                successor_arguments = SimpleNamespace(request=str(successor_path))
                with (
                    _no_repeated_preparation_audits(),
                    patch.object(TOOL, "_store_root6_prerequisite_paths", return_value=fixture.paths),
                    patch.object(TOOL, "_read_owner_release_commit", return_value=successor_sha),
                    patch.object(TOOL, "REPO_ROOT", successor_root),
                    patch.object(TOOL, "create_installed_current_backup", side_effect=AssertionError("must reuse source")),
                    patch.object(migration_executor, "_connect_workspace", side_effect=AssertionError("must not open migration writer")),
                    patch.object(migration_executor, "_apply_offline_migration_plan", side_effect=AssertionError("must not rebuild index")),
                    patch.object(migration_executor, "_write_exclusive", side_effect=AssertionError("must not create an Attempt")),
                    patch.object(shutil, "copyfile", side_effect=AssertionError("must not manufacture a migration copy")),
                    patch.object(workspace_recovery, "_copy_verified", side_effect=AssertionError("must reuse target bytes")),
                    patch.object(workspace_recovery, "_publish_bound_backup_stage", side_effect=AssertionError("must not publish another BackupSet")),
                ):
                    successor_canonical.write_bytes(fixture.canonical_bytes + b"\n")
                    with self.assertRaises(TOOL.MissionInterfaceError) as changed_canonical:
                        TOOL._run_owner_prepare_store_root6_prerequisites(successor_arguments, options)
                    self.assertEqual(changed_canonical.exception.code, "canonical_binding_stale")
                    successor_canonical.write_bytes(fixture.canonical_bytes)
                    with patch.object(
                        TOOL, "_store_root6_sealed_runtime_facts",
                        return_value=(live, "0" * 64),
                    ):
                        with self.assertRaisesRegex(TOOL.MissionInterfaceError, "exact stopped live Store"):
                            TOOL._run_owner_prepare_store_root6_prerequisites(successor_arguments, options)
                    successor = TOOL._run_owner_prepare_store_root6_prerequisites(successor_arguments, options)
                self.assertEqual(successor, {**first, "target_release_sha": successor_sha})
                self.assertEqual(first["target_release_sha"], target_release_sha)
                self.assertEqual(retained_identity(), retained_before)
                self.assertEqual(TOOL._sqlite_file_sha256(fixture.paths.database), live_before)

                # The existing transition owner admits the same frozen data
                # under the successor. Only its normal exchange publication
                # creates a copy; preparation above could not manufacture one.
                transition_request = {
                    **{key: successor[key] for key in (
                        "mission_id", "workspace_root", "source_release_sha", "target_release_sha",
                        "source_backup_id", "source_backup_manifest_sha256", "migration_id",
                        "target_backup_id", "target_backup_manifest_sha256",
                    )},
                    "schema_version": TOOL.STORE_ROOT6_TRANSITION_OWNER_REQUEST_SCHEMA_VERSION_V3,
                    "target_schema_version": 12, "operation": "prepare",
                    "exchange_database": str(exchange_database),
                }
                transition_path = fixture.root / "root6-successor-transition.json"
                transition_path.write_text(json.dumps(transition_request), encoding="utf-8")
                with (
                    _no_repeated_preparation_audits(),
                    patch.object(TOOL, "_store_root6_paths", return_value=(fixture.paths, exchange_database)),
                    patch.object(TOOL, "_read_owner_release_commit", return_value=successor_sha),
                    patch.object(TOOL, "REPO_ROOT", successor_root),
                    patch.object(TOOL, "execute_offline_migration", side_effect=AssertionError("transition only reissues")),
                    patch.object(TOOL, "rebackup_verified_offline_migration", side_effect=AssertionError("transition must not rebackup")),
                ):
                    transition_path.write_text(json.dumps({
                        **transition_request, "target_backup_manifest_sha256": "0" * 64,
                    }), encoding="utf-8")
                    with self.assertRaises(TOOL.MissionInterfaceError) as changed_manifest:
                        TOOL._run_owner_prepare_store_root6_transition(SimpleNamespace(request=str(transition_path)), options)
                    self.assertEqual(changed_manifest.exception.code, "backup_manifest_mismatch")
                    transition_path.write_text(json.dumps(transition_request), encoding="utf-8")
                    with patch.object(TOOL, "_store_root6_sealed_runtime_facts", return_value=(live, "0" * 64)):
                        with self.assertRaises(TOOL.MissionInterfaceError) as changed_live:
                            TOOL._run_owner_prepare_store_root6_transition(SimpleNamespace(request=str(transition_path)), options)
                        self.assertEqual(changed_live.exception.code, "migration_source_changed")
                    prepared = TOOL._run_owner_prepare_store_root6_transition(SimpleNamespace(request=str(transition_path)), options)
                for key in ("source_backup_id", "source_backup_manifest_sha256", "migration_id",
                            "target_backup_id", "target_backup_manifest_sha256", "target_release_sha"):
                    self.assertEqual(prepared[key], successor[key])
                self.assertEqual(retained_identity(), retained_before)
                self.assertEqual(TOOL._sqlite_file_sha256(fixture.paths.database), live_before)
                self.assertEqual(TOOL._sqlite_file_sha256(exchange_database), (
                    target.manifest.sqlite_sha256, target.manifest.sqlite_length,
                ))
                # Simulate the operator's stopped file exchange for the Core
                # runtime-open check. This fixture proves no OS atomicity or
                # Host configuration behavior on any platform.
                temporary_source = exchange_database.parent / ".fixture-source"
                os.replace(fixture.paths.database, temporary_source)
                os.replace(exchange_database, fixture.paths.database)
                os.replace(temporary_source, exchange_database)
                self.assertEqual(TOOL._sqlite_file_sha256(exchange_database), live_before)
                self.assertEqual(retained_identity(), retained_before)
                runtime_release_sha = successor_sha
            else:
                exchange_database.parent.mkdir(exist_ok=True)
                os.replace(fixture.paths.database, exchange_database)
                shutil.copyfile(
                    target.path / target.manifest.sqlite_relative_path,
                    fixture.paths.database,
                )
            target_logical_sha256 = TOOL._read_only_logical_digest(
                target.path / target.manifest.sqlite_relative_path
            )
            self.assertEqual(
                TOOL._sqlite_journal_mode(fixture.paths.database), "delete"
            )
            runtime_request = {
                "schema_version": (
                    TOOL.STORE_ROOT6_TRANSITION_OWNER_REQUEST_SCHEMA_VERSION
                ),
                "operation": "runtime",
                "mission_id": TOOL.DOT6_MISSION_ID,
                "workspace_root": str(fixture.paths.root),
                "exchange_database": str(exchange_database),
                "target_release_sha": runtime_release_sha,
                "target_backup_manifest_sha256": (
                    target.manifest.manifest_sha256
                ),
                "target_logical_sha256": target_logical_sha256,
                "target_project_commit": target.manifest.store.project_commit_id,
                "target_root_digest": target.manifest.store.project_root_digest,
                "target_transition_head": target.manifest.store.transition_head,
                "canonical_authority_digest": (
                    target.manifest.store.canonical_authority_digest
                ),
            }
            runtime_request_path = fixture.root / "root6-runtime-real.json"
            if target_schema_version == 12:
                runtime_request.update(
                    schema_version=TOOL.STORE_ROOT6_TRANSITION_OWNER_REQUEST_SCHEMA_VERSION_V3,
                    target_schema_version=12,
                )
            runtime_request_path.write_text(
                json.dumps(runtime_request), encoding="utf-8"
            )
            with (
                _no_repeated_preparation_audits(),
                patch.object(
                    TOOL,
                    "_store_root6_paths",
                    return_value=(fixture.paths, exchange_database),
                ),
                patch.object(
                    TOOL,
                    "_read_owner_release_commit",
                    return_value=runtime_release_sha,
                ),
                patch.object(
                    TOOL,
                    "_store_root6_sealed_runtime_facts",
                    wraps=TOOL._store_root6_sealed_runtime_facts,
                ) as sealed_facts,
                patch.object(
                    TOOL,
                    "_store_root6_runtime_facts",
                    wraps=TOOL._store_root6_runtime_facts,
                ) as runtime_facts,
                patch.object(
                    TOOL.MissionInterface,
                    "open",
                    side_effect=AssertionError("runtime preparation must not re-audit the Mission"),
                ) as mission_opened,
                patch.object(TOOL, "_fsync_directory"),
            ):
                runtime_results = [
                    TOOL._run_owner_open_store_root6_runtime(
                        SimpleNamespace(request=str(runtime_request_path)),
                        options,
                    )
                    for _replay in range(2)
                ]
            self.assertTrue(
                all(result["journal_mode"] == "wal" for result in runtime_results)
            )
            self.assertTrue(
                all(result["provider_effect"] == "none" for result in runtime_results)
            )
            for result in runtime_results:
                self.assertEqual(
                    result["schema_version"],
                    TOOL.STORE_ROOT6_TRANSITION_RUNTIME_READY_SCHEMA_VERSION
                    if target_schema_version == 10 else TOOL.STORE_ROOT6_TRANSITION_RUNTIME_READY_SCHEMA_VERSION_V3,
                )
                if target_schema_version == 12:
                    self.assertEqual(result["target_schema_version"], 12)
                else:
                    self.assertNotIn("target_schema_version", result)
            sealed_facts.assert_called_once_with(
                paths=fixture.paths,
                mission_id=TOOL.DOT6_MISSION_ID,
            )
            self.assertEqual(runtime_facts.call_count, 1)
            mission_opened.assert_not_called()
            self.assertEqual(
                TOOL._sqlite_journal_mode(fixture.paths.database), "wal"
            )
        finally:
            fixture.doCleanups()

    def test_store_root6_runtime_owner_converges_wal_without_provider_effect(self) -> None:
        self._assert_store_root6_runtime(target_schema_version=10)

    def test_store_schema12_runtime_owner_converges_wal_without_provider_effect(self) -> None:
        self._assert_store_root6_runtime(target_schema_version=12)

    def test_store_schema12_runtime_rejects_wrong_generation_before_wal_change(self) -> None:
        for observed in ((10, 6), (12, 5), (11, 6)):
            with self.subTest(observed_generation=observed):
                self._assert_store_root6_runtime(target_schema_version=12, observed_generation=observed)

    def _assert_store_root6_runtime(
        self, *, target_schema_version: int, observed_generation: tuple[int, int] | None = None,
    ) -> None:
        target_release = "2" * 40
        target_logical_sha256 = "6" * 64
        target_root_digest = "b" * 64
        target_transition_head = "c" * 64
        authority_digest = "a" * 64
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            workspace = root / "workspace"
            workspace.mkdir()
            live_database = workspace / "workspace.sqlite3"
            exchange_database = root / "exchange" / "workspace.sqlite3"
            exchange_database.parent.mkdir()
            for database in (live_database, exchange_database):
                connection = sqlite3.connect(database)
                connection.execute("CREATE TABLE fixture (value INTEGER NOT NULL)")
                connection.commit()
                connection.close()
            paths = SimpleNamespace(root=workspace, database=live_database)
            metadata = {
                "schema_version": target_schema_version if observed_generation is None else observed_generation[0],
                "root_digest_version": 6 if observed_generation is None else observed_generation[1],
                "operating_mode": "mission_runtime",
                "current_writer_epoch": None,
                "current_project_commit": 10,
                "current_root_digest": target_root_digest,
                "transition_head_digest": target_transition_head,
                "canonical_authority_digest": authority_digest,
            }
            request = {
                "schema_version": TOOL.STORE_ROOT6_TRANSITION_OWNER_REQUEST_SCHEMA_VERSION,
                "operation": "runtime",
                "mission_id": TOOL.DOT6_MISSION_ID,
                "workspace_root": str(workspace),
                "exchange_database": str(exchange_database),
                "target_release_sha": target_release,
                "target_backup_manifest_sha256": "4" * 64,
                "target_logical_sha256": target_logical_sha256,
                "target_project_commit": 10,
                "target_root_digest": target_root_digest,
                "target_transition_head": target_transition_head,
                "canonical_authority_digest": authority_digest,
            }
            request_path = root / "root6-runtime.json"
            if target_schema_version == 12:
                request.update(
                    schema_version=TOOL.STORE_ROOT6_TRANSITION_OWNER_REQUEST_SCHEMA_VERSION_V3,
                    target_schema_version=12,
                )
            request_path.write_text(json.dumps(request), encoding="utf-8")
            argv = [
                "owner-open-store-root6-runtime",
                "--request",
                str(request_path),
                "--format",
                "json",
            ]
            with (
                patch.object(
                    TOOL,
                    "_store_root6_paths",
                    return_value=(paths, exchange_database),
                ),
                patch.object(
                    TOOL, "_read_owner_release_commit", return_value=target_release
                ),
                patch.object(
                    TOOL,
                    "_store_root6_runtime_facts",
                    return_value=(metadata, target_logical_sha256),
                ) as facts,
                patch.object(
                    TOOL,
                    "_store_root6_sealed_runtime_facts",
                    return_value=(metadata, target_logical_sha256),
                ) as sealed,
                patch.object(TOOL, "_fsync_directory"),
            ):
                if observed_generation is not None:
                    with self.assertRaisesRegex(ValueError, "differs from its exact target"):
                        TOOL._run_owner_open_store_root6_runtime(
                            SimpleNamespace(request=str(request_path)),
                            {"workspace_root": None, "project_id": None, "mission_id": None},
                        )
                    self.assertEqual(TOOL._sqlite_journal_mode(live_database), "delete")
                    facts.assert_not_called()
                    sealed.assert_called_once_with(paths=paths, mission_id=TOOL.DOT6_MISSION_ID)
                    return
                for _replay in range(2):
                    output = io.StringIO()
                    with redirect_stdout(output):
                        code = TOOL.main(argv)
                    result = json.loads(output.getvalue())
                    self.assertEqual(code, 0, result)
                    self.assertEqual(result["data"]["journal_mode"], "wal")
                    self.assertEqual(result["data"]["provider_effect"], "none")
                    self.assertEqual(
                        result["data"]["schema_version"],
                        TOOL.STORE_ROOT6_TRANSITION_RUNTIME_READY_SCHEMA_VERSION
                        if target_schema_version == 10 else TOOL.STORE_ROOT6_TRANSITION_RUNTIME_READY_SCHEMA_VERSION_V3,
                    )
                    if target_schema_version == 12:
                        self.assertEqual(result["data"]["target_schema_version"], 12)
                    else:
                        self.assertNotIn("target_schema_version", result["data"])
            self.assertEqual(facts.call_count, 1)
            sealed.assert_called_once_with(
                paths=paths,
                mission_id=TOOL.DOT6_MISSION_ID,
            )
            self.assertEqual(TOOL._sqlite_journal_mode(live_database), "wal")

    @unittest.skipUnless(os.name == "posix", "installed Mission binding is POSIX-only")
    def test_checkpoint_source_recovery_owner_derives_every_path_and_identity(self) -> None:
        release_sha = "2" * 40
        manifest_sha256 = "3" * 64
        source_incarnation = "4" * 64
        backup_id = "asr0a.checkpoint-fixture"
        command_id = TOOL._checkpoint_source_recovery_command_id(
            mission_id=TOOL.DOT6_MISSION_ID,
            executing_release_sha=release_sha,
            backup_id=backup_id,
            backup_manifest_sha256=manifest_sha256,
            source_incarnation=source_incarnation,
        )
        owner_result = {
            "schema_version": TOOL.CHECKPOINT_SOURCE_TAKEOVER_OWNER_RESULT_SCHEMA_VERSION,
            "status": "active", "disposition": "new_fixed_target",
            "project_id": TOOL.DOT6_PROJECT_ID, "mission_id": TOOL.DOT6_MISSION_ID,
            "backup_id": backup_id, "backup_manifest_sha256": manifest_sha256,
            "source_incarnation": source_incarnation,
            "source_root_identity": "5" * 64, "target_root_identity": "6" * 64,
            "project_commit": 12, "root_digest": "7" * 64, "transition_head": "8" * 64,
            "writer_epoch": 4, "writer_owner": "principal:research-user",
            "command_id": command_id,
        }
        options = {
            "workspace_root": None, "project_id": None, "mission_id": None,
            "format": "json",
        }
        for old_present in (False, True):
            for selected_present in (False, True):
                with self.subTest(old_present=old_present, selected_present=selected_present), tempfile.TemporaryDirectory() as temporary:
                    state_root = Path(temporary).resolve() / "state"
                    source_root = state_root / "projects" / (TOOL.DOT6_MISSION_ID + "-native-fixture")
                    source_root.parent.mkdir(parents=True)
                    old_root = source_root.parent / TOOL.DOT6_MISSION_ID
                    if old_present:
                        (old_root / "backups" / backup_id).mkdir(parents=True)
                    if selected_present:
                        (source_root / "backups" / backup_id).mkdir(parents=True)
                    imported = state_root / "checkpoint-source-import" / TOOL.DOT6_MISSION_ID / "materialized" / backup_id
                    imported.mkdir(parents=True)
                    request = {
                        "schema_version": TOOL.CHECKPOINT_SOURCE_TAKEOVER_OWNER_REQUEST_SCHEMA_VERSION,
                        "mission_id": TOOL.DOT6_MISSION_ID,
                        "executing_release_sha": release_sha,
                        "backup_id": backup_id, "backup_manifest_sha256": manifest_sha256,
                        "source_incarnation": source_incarnation, "command_id": command_id,
                        "backup_materialization": "source",
                    }
                    request_path = Path(temporary) / "checkpoint-source-recovery.json"
                    arguments = SimpleNamespace(request=str(request_path))
                    with (
                        _installed_mission_binding(state_root, source_root, release_sha),
                        patch.object(TOOL, "WorkspaceStore", side_effect=AssertionError("recovery must not open a Store")),
                        patch.object(
                            TOOL, "activate_portable_checkpoint_source_takeover_from_owner",
                            return_value=owner_result,
                        ) as recover,
                    ):
                        for materialization in ("source", "imported"):
                            request["backup_materialization"] = materialization
                            if materialization == "imported":
                                request["reuse_completed_verification"] = True
                            else:
                                request.pop("reuse_completed_verification", None)
                            request_path.write_text(json.dumps(request), encoding="utf-8")
                            recover.reset_mock()
                            if materialization == "source" and not selected_present:
                                with self.assertRaises(FileNotFoundError):
                                    TOOL._run_owner_recover_checkpoint_source(arguments, options)
                                recover.assert_not_called()
                                continue
                            result = TOOL._run_owner_recover_checkpoint_source(arguments, options)
                            self.assertEqual(result["command_id"], command_id)
                            recover.assert_called_once_with(
                                backup_directory=source_root / "backups" / backup_id
                                if materialization == "source" else imported,
                                source_root=source_root,
                                target_root=state_root / "recovery" / TOOL.DOT6_MISSION_ID / "checkpoint-source-successor",
                                installed_release_root=TOOL.REPO_ROOT,
                                executing_release_sha=release_sha,
                                expected_manifest_sha256=manifest_sha256,
                                mission_id=TOOL.DOT6_MISSION_ID,
                                command_id=command_id,
                                reuse_completed_verification=materialization == "imported",
                            )
                        for invalid in (None, 0, 1, "true"):
                            request["reuse_completed_verification"] = invalid
                            request_path.write_text(json.dumps(request), encoding="utf-8")
                            recover.reset_mock()
                            with self.subTest(reuse=invalid), self.assertRaisesRegex(ValueError, "explicit boolean"):
                                TOOL._run_owner_recover_checkpoint_source(arguments, options)
                            recover.assert_not_called()
                        request["reuse_completed_verification"] = True
                        for selector in ("workspace_root", "source_root", "backup_directory"):
                            request_path.write_text(json.dumps({
                                **request, selector: str(old_root),
                            }), encoding="utf-8")
                            recover.reset_mock()
                            with self.subTest(request_selector=selector), self.assertRaisesRegex(ValueError, "closed shape"):
                                TOOL._run_owner_recover_checkpoint_source(arguments, options)
                            recover.assert_not_called()

    @unittest.skipUnless(os.name == "posix", "installed Mission binding is POSIX-only")
    def test_selected_mission_workspace_root_preserves_authenticated_legacy_selection(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            state_root = Path(temporary).resolve() / "state"
            selected = state_root / "projects" / TOOL.DOT6_MISSION_ID
            selected.mkdir(parents=True)
            with (
                _installed_mission_binding(state_root, selected, "2" * 40),
                patch.object(TOOL, "WorkspaceStore") as store,
            ):
                self.assertEqual(TOOL._selected_mission_workspace_root(), selected)
                store.assert_not_called()
                self.assertIs(TOOL._asr0a_store(), store.return_value)
                store.assert_called_once()
                paths, project_id = store.call_args.args
                self.assertEqual(paths.root, selected)
                self.assertEqual(project_id, TOOL.DOT6_PROJECT_ID)

    @unittest.skipUnless(os.name == "posix", "installed Mission binding is POSIX-only")
    def test_selected_mission_workspace_root_rejects_invalid_or_missing_binding_without_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            state_root = Path(temporary).resolve() / "state"
            selected = state_root / "projects" / (TOOL.DOT6_MISSION_ID + "-native-fixture")
            selected.mkdir(parents=True)
            (selected.parent / TOOL.DOT6_MISSION_ID).mkdir()
            with (
                _installed_mission_binding(state_root, selected, "2" * 40) as (binding_path, binding),
                patch.object(TOOL, "WorkspaceStore", side_effect=AssertionError("invalid binding must not open a Store")),
            ):
                for changes in (
                    {"schema": "wrong"}, {"mission_id": "mission.other"},
                    {"release_sha": "3" * 40}, {"runtime_dir": str(state_root / "runtime" / "other")},
                    {"caller_root": str(selected)}, {"workspace_root": None},
                ):
                    binding_path.write_text(json.dumps({**binding, **changes}), encoding="utf-8")
                    with self.subTest(changes=changes), self.assertRaises(ValueError):
                        TOOL._selected_mission_workspace_root(allow_missing_leaf=True)
                binding_path.unlink()
                with self.assertRaises(FileNotFoundError):
                    TOOL._selected_mission_workspace_root(allow_missing_leaf=True)

    @unittest.skipUnless(os.name == "posix", "installed Mission binding is POSIX-only")
    def test_selected_mission_workspace_root_rejects_unsafe_path_topology(self) -> None:
        for case in ("relative", "outside", "nested", "leaf_link", "parent_link", "missing_parent"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as temporary:
                fixture_root = Path(temporary).resolve()
                state_root = fixture_root / "state"
                projects = state_root / "projects"
                selected = projects / (TOOL.DOT6_MISSION_ID + "-native-fixture")
                state_root.mkdir()
                if case == "parent_link":
                    actual_projects = fixture_root / "actual-projects"
                    actual_projects.mkdir()
                    projects.symlink_to(actual_projects, target_is_directory=True)
                elif case != "missing_parent":
                    projects.mkdir()
                if case == "relative":
                    selected = Path("projects") / selected.name
                elif case == "outside":
                    selected = fixture_root / selected.name
                    selected.mkdir()
                elif case == "nested":
                    selected = projects / "nested" / selected.name
                    selected.mkdir(parents=True)
                elif case == "leaf_link":
                    target = fixture_root / "actual-workspace"
                    target.mkdir()
                    selected.symlink_to(target, target_is_directory=True)
                with _installed_mission_binding(state_root, selected, "2" * 40):
                    with self.assertRaises((ValueError, FileNotFoundError)):
                        TOOL._selected_mission_workspace_root(allow_missing_leaf=True)

    @unittest.skipUnless(os.name == "posix", "installed Mission binding is POSIX-only")
    def test_selected_mission_workspace_root_missing_leaf_requires_protected_ancestors(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            state_root = Path(temporary).resolve() / "state"
            selected = state_root / "projects" / (TOOL.DOT6_MISSION_ID + "-native-fixture")
            selected.parent.mkdir(parents=True)
            with (
                _installed_mission_binding(state_root, selected, "2" * 40),
                patch.object(TOOL, "WorkspaceStore", side_effect=AssertionError("missing source must not open a Store")),
            ):
                self.assertEqual(
                    TOOL._selected_mission_workspace_root(allow_missing_leaf=True), selected,
                )
                with self.assertRaises(FileNotFoundError):
                    TOOL._asr0a_store()
                installed_stat = Path.stat
                for unsafe_field, unsafe_value in ((0, 0o40777), (4, 12345), (5, 12345)):
                    def unsafe_stat(path: Path, *args, **kwargs):
                        info = installed_stat(path, *args, **kwargs)
                        if path != state_root:
                            return info
                        fields = list(info)
                        fields[unsafe_field] = unsafe_value
                        return os.stat_result(fields)

                    with self.subTest(field=unsafe_field), patch.object(Path, "stat", unsafe_stat):
                        with self.assertRaisesRegex(ValueError, "protected ancestors"):
                            TOOL._selected_mission_workspace_root(allow_missing_leaf=True)

    def test_checkpoint_source_recovery_owner_rejects_caller_selectors_before_selection(self) -> None:
        options = {"workspace_root": None, "project_id": None, "mission_id": None}
        with (
            patch.object(TOOL, "_read_request", side_effect=AssertionError("caller selector must fail before request access")),
            patch.object(TOOL, "_selected_mission_workspace_root", side_effect=AssertionError("caller selector must not select a root")),
            patch.object(TOOL, "activate_portable_checkpoint_source_takeover_from_owner") as recover,
        ):
            for selector, value in (
                ("workspace_root", str(TOOL.MISSION_STATE_ROOT / "projects" / TOOL.DOT6_MISSION_ID)),
                ("project_id", TOOL.DOT6_PROJECT_ID),
                ("mission_id", TOOL.DOT6_MISSION_ID),
            ):
                with self.subTest(selector=selector), self.assertRaises(ValueError):
                    TOOL._run_owner_recover_checkpoint_source(
                        SimpleNamespace(request="unused.json"), {**options, selector: value},
                    )
            recover.assert_not_called()

    def test_store_root6_exchange_replays_crash_after_hardlink_publication(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            recovery = root / "recovery"
            exchange_parent = recovery / ".store-root6-exchange"
            exchange_parent.mkdir(parents=True)
            target_database = root / "target.sqlite3"
            connection = sqlite3.connect(target_database)
            connection.execute("CREATE TABLE fixture (value INTEGER NOT NULL)")
            connection.commit()
            connection.close()
            target_sha256, target_length = TOOL._sqlite_file_sha256(target_database)
            pending = exchange_parent / ".workspace.sqlite3.pending"
            final = exchange_parent / "workspace.sqlite3"
            pending.write_bytes(target_database.read_bytes())
            os.link(pending, final)
            self.assertEqual(pending.stat().st_nlink, 2)

            with patch.object(
                TOOL,
                "_read_only_logical_digest",
                side_effect=AssertionError("byte-identical copy needs no logical re-audit"),
            ):
                TOOL._publish_store_root6_exchange(
                    paths=SimpleNamespace(recovery=recovery),
                    exchange_database=final,
                    target_database=target_database,
                    target_sha256=target_sha256,
                    target_length=target_length,
                )

            self.assertFalse(pending.exists())
            self.assertTrue(final.is_file())
            self.assertEqual(final.stat().st_nlink, 1)
            self.assertEqual(final.read_bytes(), target_database.read_bytes())

    def test_hidden_dot6_predecessor_backup_owner_forwards_one_closed_request(
        self,
    ) -> None:
        source_release = "a" * 40
        target_release = "b" * 40
        envelope_sha256 = "c" * 64
        payload = {
            "schema_version": (
                "mathematical_research.dot6_predecessor_backup_prepare_result.v1"
            ),
            "mission_id": TOOL.DOT6_MISSION_ID,
            "workspace_root": "unused",
            "target_release": target_release,
            "source_release": source_release,
            "source_release_root": "unused",
            "source_envelope_sha256": envelope_sha256,
            "backup_id": f"backup.dot6.{envelope_sha256}",
            "backup_manifest_sha256": "d" * 64,
            "closure_id": "closure.latest",
            "project_commit": 12,
            "project_root_digest": "e" * 64,
            "idempotent": False,
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            workspace = (root / "workspace").resolve()
            workspace.mkdir()
            source_root = (root / source_release).resolve()
            request_path = root / "prepare-backup-request.json"
            request_path.write_text(
                json.dumps(
                    {
                        "schema_version": (
                            TOOL.DOT6_PREDECESSOR_BACKUP_PREPARE_REQUEST_SCHEMA_VERSION
                        ),
                        "mission_id": TOOL.DOT6_MISSION_ID,
                        "workspace_root": str(workspace),
                        "target_release": target_release,
                        "source_release": source_release,
                        "source_release_root": str(source_root),
                    }
                ),
                encoding="utf-8",
            )
            options = {
                "workspace_root": str(workspace),
                "project_id": TOOL.DOT6_PROJECT_ID,
                "mission_id": TOOL.DOT6_MISSION_ID,
                "format": "json",
            }
            expected = {
                **payload,
                "workspace_root": str(workspace),
                "source_release_root": str(source_root),
            }
            with (
                patch.object(
                    TOOL,
                    "_read_owner_release_commit",
                    return_value=target_release,
                ),
                patch.object(
                    TOOL,
                    "prepare_dot6_predecessor_backup",
                    return_value=SimpleNamespace(to_payload=lambda: expected),
                ) as prepare,
            ):
                result = TOOL._run_owner_prepare_dot6_backup(
                    SimpleNamespace(request=str(request_path)),
                    options,
                )
        self.assertEqual(result, expected)
        prepare.assert_called_once_with(
            workspace_root=workspace,
            source_release_root=source_root,
            source_release=source_release,
            target_release=target_release,
            target_release_root=TOOL.REPO_ROOT,
        )

    def test_hidden_dot6_predecessor_backup_owner_rejects_open_request(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            workspace = (root / "workspace").resolve()
            workspace.mkdir()
            request_path = root / "prepare-backup-request.json"
            request_path.write_text(
                json.dumps(
                    {
                        "schema_version": (
                            TOOL.DOT6_PREDECESSOR_BACKUP_PREPARE_REQUEST_SCHEMA_VERSION
                        ),
                        "mission_id": TOOL.DOT6_MISSION_ID,
                        "workspace_root": str(workspace),
                        "target_release": "b" * 40,
                        "source_release": "a" * 40,
                        "source_release_root": str(root / ("a" * 40)),
                        "backup_id": "caller-chosen-backup",
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(TOOL.MissionInterfaceError) as captured:
                TOOL._run_owner_prepare_dot6_backup(
                    SimpleNamespace(request=str(request_path)),
                    {
                        "workspace_root": str(workspace),
                        "project_id": TOOL.DOT6_PROJECT_ID,
                        "mission_id": TOOL.DOT6_MISSION_ID,
                        "format": "json",
                    },
                )
        self.assertEqual(
            captured.exception.code,
            "dot6_predecessor_backup_request_invalid",
        )

    def test_hidden_dot6_owner_status_returns_only_verified_candidate_bindings(
        self,
    ) -> None:
        target_release = "b" * 40
        projection = {
            "backup_id": "dot6-source",
            "manifest_sha256": "c" * 64,
            "source_release": "a" * 40,
            "schema_version": 8,
            "root_digest_version": 4,
            "project_commit": 12,
            "project_root_digest": "d" * 64,
            "lifecycle": "offline",
            "operating_mode": "mission_runtime",
            "complete": True,
            "restore_status": "passed",
        }
        inspection = {
            "match": "exact_live_schema8_source",
            "mission_id": TOOL.DOT6_MISSION_ID,
            "source_release": projection["source_release"],
            "backup_manifest_sha256": projection["manifest_sha256"],
            "source_digest": "e" * 64,
            "schema_version": projection["schema_version"],
            "root_digest_version": projection["root_digest_version"],
            "project_commit": projection["project_commit"],
            "project_root_digest": projection["project_root_digest"],
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            request_path = root / "status-request.json"
            request_path.write_text(
                json.dumps(
                    {
                        "schema_version": (
                            TOOL.DOT6_SUCCESSOR_OWNER_STATUS_REQUEST_SCHEMA_VERSION
                        ),
                        "mission_id": TOOL.DOT6_MISSION_ID,
                        "workspace_root": str(root),
                        "target_release": target_release,
                    }
                ),
                encoding="utf-8",
            )
            options = {
                "workspace_root": str(root),
                "project_id": TOOL.DOT6_PROJECT_ID,
                "mission_id": TOOL.DOT6_MISSION_ID,
                "format": "json",
            }
            with (
                patch.object(TOOL, "_read_owner_release_commit", return_value=target_release),
                patch.object(
                    TOOL,
                    "_verified_dot6_candidates",
                    return_value=[(object(), projection)],
                ),
                patch.object(
                    TOOL,
                    "inspect_exact_live_dot6_successor_source",
                    return_value=inspection,
                ),
            ):
                result = TOOL._run_owner_upgrade_dot6_status(
                    SimpleNamespace(request=str(request_path)),
                    options,
                )
        self.assertEqual(
            result,
            {
                "schema_version": TOOL.DOT6_SUCCESSOR_OWNER_STATUS_SCHEMA_VERSION,
                "mission_id": TOOL.DOT6_MISSION_ID,
                "workspace_root": str(root),
                "target_release": target_release,
                "candidates": [
                    {
                        **projection,
                        "match": "exact_live_schema8_source",
                        "source_digest": "e" * 64,
                    }
                ],
            },
        )

    def test_hidden_dot6_owner_upgrade_binds_exact_backup_manifest(self) -> None:
        source_release = "a" * 40
        target_release = "b" * 40
        manifest_sha256 = "c" * 64
        projection = {
            "backup_id": "dot6-source",
            "manifest_sha256": manifest_sha256,
            "source_release": source_release,
        }
        payload = {
            "command_id": "dot6-successor-upgrade.mission.example.rh.fixture6.v1",
            "source_digest": "d" * 64,
            "target_digest": "e" * 64,
            "conversion_digest": "f" * 64,
            "mission_id": TOOL.DOT6_MISSION_ID,
            "mission_revision": 2,
            "strategy_id": "strategy.rh.mission.6.successor",
            "strategy_revision": 1,
            "project_commit": 13,
            "root_digest": "1" * 64,
            "transition_digest": "2" * 64,
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            request_path = root / "upgrade-request.json"
            request_path.write_text(
                json.dumps(
                    {
                        "schema_version": TOOL.DOT6_SUCCESSOR_OWNER_REQUEST_SCHEMA_VERSION,
                        "mission_id": TOOL.DOT6_MISSION_ID,
                        "workspace_root": str(root),
                        "target_release": target_release,
                        "target_release_root": str(root),
                        "reconciler_release": target_release,
                        "backup_id": "dot6-source",
                        "backup_manifest_sha256": manifest_sha256,
                    }
                ),
                encoding="utf-8",
            )
            options = {
                "workspace_root": str(root),
                "project_id": TOOL.DOT6_PROJECT_ID,
                "mission_id": TOOL.DOT6_MISSION_ID,
                "format": "json",
            }
            backup = object()
            canonical_snapshot = object()
            upgrade_result = SimpleNamespace(to_payload=lambda: payload)
            with (
                patch.object(TOOL, "_read_owner_release_commit", return_value=target_release),
                patch.object(TOOL, "_read_release_commit", return_value=target_release),
                patch.object(
                    TOOL,
                    "_verified_dot6_candidates",
                    return_value=[(backup, projection)],
                ),
                patch.object(
                    TOOL,
                    "load_canonical_snapshot",
                    return_value=SimpleNamespace(
                        ok=True,
                        value=canonical_snapshot,
                        failure=None,
                    ),
                ) as canonical_loader,
                patch.object(
                    TOOL,
                    "upgrade_dot6_successor_in_place",
                    return_value=upgrade_result,
                ) as upgrade,
            ):
                result = TOOL._run_owner_upgrade_dot6_successor(
                    SimpleNamespace(request=str(request_path)),
                    options,
                )
        self.assertEqual(result, payload)
        upgrade.assert_called_once_with(
            backup=backup,
            source_release=source_release,
            target_release=target_release,
            target_canonical_snapshot=canonical_snapshot,
        )
        canonical_loader.assert_called_once_with(
            root,
            source_commit=target_release,
        )

    def test_hidden_dot6_owner_status_excludes_stale_live_source(self) -> None:
        target_release = "b" * 40
        projection = {
            "backup_id": "dot6-source",
            "manifest_sha256": "c" * 64,
            "source_release": "a" * 40,
            "schema_version": 8,
            "root_digest_version": 4,
            "project_commit": 12,
            "project_root_digest": "d" * 64,
            "lifecycle": "offline",
            "operating_mode": "mission_runtime",
            "complete": True,
            "restore_status": "passed",
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            request_path = root / "status-request.json"
            request_path.write_text(
                json.dumps(
                    {
                        "schema_version": (
                            TOOL.DOT6_SUCCESSOR_OWNER_STATUS_REQUEST_SCHEMA_VERSION
                        ),
                        "mission_id": TOOL.DOT6_MISSION_ID,
                        "workspace_root": str(root),
                        "target_release": target_release,
                    }
                ),
                encoding="utf-8",
            )
            options = {
                "workspace_root": str(root),
                "project_id": TOOL.DOT6_PROJECT_ID,
                "mission_id": TOOL.DOT6_MISSION_ID,
                "format": "json",
            }
            with (
                patch.object(
                    TOOL,
                    "_read_owner_release_commit",
                    return_value=target_release,
                ),
                patch.object(
                    TOOL,
                    "_verified_dot6_candidates",
                    return_value=[(object(), projection)],
                ),
                patch.object(
                    TOOL,
                    "inspect_exact_live_dot6_successor_source",
                    side_effect=TOOL.Dot6SuccessorUpgradeError(
                        "source_stale",
                        "live source changed",
                    ),
                ),
            ):
                result = TOOL._run_owner_upgrade_dot6_status(
                    SimpleNamespace(request=str(request_path)),
                    options,
                )

        self.assertEqual(result["candidates"], [])

    def test_hidden_dot6_owner_rejects_cross_release_schema8_execution(self) -> None:
        target_release = "b" * 40
        reconciler_release = "c" * 40
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            database = root / "workspace.sqlite3"
            connection = sqlite3.connect(database)
            connection.execute("PRAGMA user_version = 8")
            connection.close()
            request_path = root / "upgrade-request.json"
            request_path.write_text(
                json.dumps(
                    {
                        "schema_version": TOOL.DOT6_SUCCESSOR_OWNER_REQUEST_SCHEMA_VERSION,
                        "mission_id": TOOL.DOT6_MISSION_ID,
                        "workspace_root": str(root),
                        "target_release": target_release,
                        "target_release_root": str(root),
                        "reconciler_release": reconciler_release,
                        "backup_id": "dot6-source",
                        "backup_manifest_sha256": "d" * 64,
                    }
                ),
                encoding="utf-8",
            )
            options = {
                "workspace_root": str(root),
                "project_id": TOOL.DOT6_PROJECT_ID,
                "mission_id": TOOL.DOT6_MISSION_ID,
                "format": "json",
            }
            with (
                patch.object(
                    TOOL,
                    "_read_owner_release_commit",
                    return_value=reconciler_release,
                ),
                patch.object(
                    TOOL,
                    "_read_release_commit",
                    return_value=target_release,
                ),
            ):
                with self.assertRaises(TOOL.MissionInterfaceError) as captured:
                    TOOL._run_owner_upgrade_dot6_successor(
                        SimpleNamespace(request=str(request_path)),
                        options,
                    )
        self.assertEqual(
            captured.exception.code,
            "dot6_reconciliation_target_invalid",
        )

    def test_hidden_dot6_cross_release_replay_loads_r1_canonical_root(self) -> None:
        source_release = "a" * 40
        target_release = "b" * 40
        reconciler_release = "c" * 40
        manifest_sha256 = "d" * 64
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            target_root = root / "target-r1"
            target_root.mkdir()
            connection = sqlite3.connect(root / "workspace.sqlite3")
            connection.execute(
                "CREATE TABLE command_result (command_id TEXT PRIMARY KEY, "
                "request_digest TEXT, result_json TEXT, result_digest TEXT)"
            )
            connection.execute(
                "INSERT INTO command_result VALUES (?, ?, ?, ?)",
                (TOOL.UPGRADE_COMMAND_ID, "1" * 64, "{}", "2" * 64),
            )
            connection.execute("PRAGMA user_version = 9")
            connection.commit()
            connection.close()
            request_path = root / "upgrade-request.json"
            request_path.write_text(
                json.dumps(
                    {
                        "schema_version": TOOL.DOT6_SUCCESSOR_OWNER_REQUEST_SCHEMA_VERSION,
                        "mission_id": TOOL.DOT6_MISSION_ID,
                        "workspace_root": str(root),
                        "target_release": target_release,
                        "target_release_root": str(target_root),
                        "reconciler_release": reconciler_release,
                        "backup_id": "dot6-source",
                        "backup_manifest_sha256": manifest_sha256,
                    }
                ),
                encoding="utf-8",
            )
            options = {
                "workspace_root": str(root),
                "project_id": TOOL.DOT6_PROJECT_ID,
                "mission_id": TOOL.DOT6_MISSION_ID,
                "format": "json",
            }
            backup = object()
            canonical_snapshot = object()
            result_payload = {"status": "replayed"}
            with (
                patch.object(
                    TOOL,
                    "_read_owner_release_commit",
                    return_value=reconciler_release,
                ),
                patch.object(
                    TOOL,
                    "_read_release_commit",
                    return_value=target_release,
                ),
                patch.object(
                    TOOL,
                    "_verified_dot6_candidates",
                    return_value=[
                        (
                            backup,
                            {
                                "backup_id": "dot6-source",
                                "manifest_sha256": manifest_sha256,
                                "source_release": source_release,
                            },
                        )
                    ],
                ),
                patch.object(
                    TOOL,
                    "load_canonical_snapshot",
                    return_value=SimpleNamespace(
                        ok=True,
                        value=canonical_snapshot,
                        failure=None,
                    ),
                ) as canonical_loader,
                patch.object(
                    TOOL,
                    "upgrade_dot6_successor_in_place",
                    return_value=SimpleNamespace(to_payload=lambda: result_payload),
                ),
            ):
                result = TOOL._run_owner_upgrade_dot6_successor(
                    SimpleNamespace(request=str(request_path)),
                    options,
                )
        self.assertEqual(result, result_payload)
        canonical_loader.assert_called_once_with(
            target_root,
            source_commit=target_release,
        )

    def test_hidden_dot6_owner_upgrade_rejects_changed_manifest_bytes(self) -> None:
        target_release = "b" * 40
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            request_path = root / "upgrade-request.json"
            request_path.write_text(
                json.dumps(
                    {
                        "schema_version": TOOL.DOT6_SUCCESSOR_OWNER_REQUEST_SCHEMA_VERSION,
                        "mission_id": TOOL.DOT6_MISSION_ID,
                        "workspace_root": str(root),
                        "target_release": target_release,
                        "target_release_root": str(root),
                        "reconciler_release": target_release,
                        "backup_id": "dot6-source",
                        "backup_manifest_sha256": "c" * 64,
                    }
                ),
                encoding="utf-8",
            )
            options = {
                "workspace_root": str(root),
                "project_id": TOOL.DOT6_PROJECT_ID,
                "mission_id": TOOL.DOT6_MISSION_ID,
                "format": "json",
            }
            with (
                patch.object(TOOL, "_read_owner_release_commit", return_value=target_release),
                patch.object(TOOL, "_read_release_commit", return_value=target_release),
                patch.object(
                    TOOL,
                    "_verified_dot6_candidates",
                    return_value=[
                        (
                            object(),
                            {
                                "backup_id": "dot6-source",
                                "manifest_sha256": "d" * 64,
                                "source_release": "a" * 40,
                            },
                        )
                    ],
                ),
            ):
                with self.assertRaises(TOOL.MissionInterfaceError) as captured:
                    TOOL._run_owner_upgrade_dot6_successor(
                        SimpleNamespace(request=str(request_path)),
                        options,
                    )
        self.assertEqual(captured.exception.code, "verified_backup_required")

    def test_checkpoint_has_no_model_authored_owner_or_disposition_arguments(
        self,
    ) -> None:
        accepted = TOOL.validate_semantic_request(_request("checkpoint", {}))
        self.assertEqual(accepted["input"], {})
        model_projection = TOOL.deep_thaw(TOOL.project_model_operations())
        checkpoint_schema = model_projection["usage"]["operation_guides"][
            "checkpoint"
        ]["input_schema"]
        self.assertEqual(
            checkpoint_schema,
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

    def test_host_bridge_transports_empty_checkpoint_and_owner_result_unchanged(
        self,
    ) -> None:
        epoch, epoch_id = _epoch_projection()
        request = _request("checkpoint", {})
        expected = {
            "schema_version": TOOL.MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
            "operation": "checkpoint",
            "status": "completed",
            "result": {
                "checkpoint_id": "checkpoint:abc",
                "executive_epoch_id": epoch_id,
                "state": "checkpointed",
            },
            "error": None,
        }
        calls: list[object] = []

        def checkpoint(
            value: object,
            *,
            executive_epoch_id: str,
        ) -> dict[str, object]:
            calls.append(
                {
                    "request": value,
                    "executive_epoch_id": executive_epoch_id,
                }
            )
            return expected

        facade = SimpleNamespace(
            current_epoch=lambda: epoch,
            execute_semantic_operation=checkpoint,
        )
        payload = {
            "request": request,
            "binding": {
                "rootThreadId": "thread.root",
                "executiveEpochId": epoch_id,
            },
        }
        exit_code, result = self._run_bridge(
            _bridge_request("execute_semantic_operation", payload),
            facade,
        )
        self.assertEqual(exit_code, 0, result)
        self.assertEqual(result["data"], expected)
        self.assertEqual(
            calls,
            [{"request": request, "executive_epoch_id": epoch_id}],
        )

        epoch["state"] = "closed"
        exit_code, result = self._run_bridge(
            _bridge_request("execute_semantic_operation", payload),
            facade,
        )
        self.assertEqual(exit_code, 0, result)
        self.assertEqual(result["data"], expected)
        self.assertEqual(len(calls), 2)

        epoch["state"] = "mission_fenced"
        exit_code, result = self._run_bridge(
            _bridge_request("execute_semantic_operation", payload),
            facade,
        )
        self.assertEqual(exit_code, 0, result)
        self.assertEqual(result["data"], expected)
        self.assertEqual(len(calls), 3)

        non_checkpoint = {
            **payload,
            "request": _request("orient", {}),
        }
        exit_code, result = self._run_bridge(
            _bridge_request("execute_semantic_operation", non_checkpoint),
            facade,
        )
        self.assertEqual(exit_code, 1, result)
        self.assertEqual(
            result["errors"][0]["code"], "mission_host_bridge_binding_mismatch"
        )
        self.assertEqual(len(calls), 3)

        payload_with_host_authored_pending = {
            **payload,
            "pendingCaptureLocators": [],
        }
        exit_code, result = self._run_bridge(
            _bridge_request(
                "execute_semantic_operation",
                payload_with_host_authored_pending,
            ),
            facade,
        )
        self.assertEqual(exit_code, 1, result)
        self.assertEqual(
            result["errors"][0]["code"], "mission_host_bridge_request_invalid"
        )
        self.assertEqual(len(calls), 3)

    def test_host_bridge_projects_only_bounded_checkpoint_source_warning(self) -> None:
        from research_core.observability import (
            EventKind,
            ObservationEnvironment,
            ObservationLevel,
            StructuredEvent,
        )

        epoch, epoch_id = _epoch_projection()
        expected = {
            "schema_version": TOOL.MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
            "operation": "checkpoint",
            "status": "completed",
            "result": {
                "checkpoint_id": "checkpoint:warning-fixture",
                "executive_epoch_id": epoch_id,
                "state": "checkpointed",
            },
            "error": None,
        }
        captured_observer: object | None = None

        def opened(*_args: object, **kwargs: object) -> object:
            nonlocal captured_observer
            captured_observer = kwargs["observer"]

            def checkpoint(
                _request: object, *, executive_epoch_id: str
            ) -> dict[str, object]:
                assert executive_epoch_id == epoch_id
                captured_observer.emit_event(  # type: ignore[union-attr]
                    StructuredEvent(
                        kind=EventKind.BACKUP_CHANGED,
                        occurred_at="2026-09-10T12:00:00Z",
                        level=ObservationLevel.WARN,
                        environment=ObservationEnvironment.PROD,
                        attributes={
                            "project_id": "project.rh",
                            "project_commit": 17,
                            "writer_epoch": 3,
                            "status": (
                                "checkpoint_source_capture_failed_writer_reacquired"
                            ),
                            "reason_code": "checkpoint_source_capture_failed",
                            "byte_count": 4096,
                            "duration_seconds": 0.007,
                        },
                    )
                )
                return expected

            return SimpleNamespace(
                current_epoch=lambda: epoch,
                execute_semantic_operation=checkpoint,
            )

        bridge = _bridge_request(
            "execute_semantic_operation",
            {
                "request": _request("checkpoint", {}),
                "binding": {
                    "rootThreadId": "thread.root",
                    "executiveEpochId": epoch_id,
                },
            },
        )
        with tempfile.TemporaryDirectory() as temporary:
            request_path = Path(temporary) / "bridge.json"
            response_path = Path(temporary) / "bridge-response.json"
            request_path.write_text(json.dumps(bridge), encoding="utf-8")
            with patch.object(TOOL.MissionInterface, "open", side_effect=opened):
                exit_code = TOOL.main(
                    [
                        "host-bridge",
                        "--workspace-root",
                        "C:\\rh-mission\\workspace",
                        "--project-id",
                        "project.rh",
                        "--mission-id",
                        "mission.1",
                        "--request",
                        str(request_path.resolve()),
                        "--response",
                        str(response_path.resolve()),
                        "--format",
                        "json",
                    ]
                )
            result = json.loads(response_path.read_text(encoding="utf-8"))

        self.assertEqual(exit_code, 0, result)
        self.assertEqual(result["data"], expected)
        self.assertEqual(
            result["warnings"],
            [
                {
                    "code": "checkpoint_source_capture_failed_writer_reacquired",
                    "reason_code": "checkpoint_source_capture_failed",
                    "database_bytes": 4096,
                    "handoff_elapsed_ms": 7,
                }
            ],
        )
        unsafe_observer = TOOL.CaptureWorkspaceObserver()
        unsafe_observer.emit_event(
            StructuredEvent(
                kind=EventKind.BACKUP_CHANGED,
                occurred_at="2026-09-10T12:00:01Z",
                level=ObservationLevel.WARN,
                environment=ObservationEnvironment.PROD,
                attributes={
                    "status": "checkpoint_source_capture_failed_writer_reacquired",
                    "reason_code": "checkpoint_source_capture_failed",
                    "byte_count": 1 << 53,
                    "duration_seconds": 0.007,
                },
            )
        )
        self.assertIsNone(TOOL._checkpoint_source_capture_warning(unsafe_observer))
        teardown_observer = TOOL.CaptureWorkspaceObserver()
        teardown_observer.emit_event(
            StructuredEvent(
                kind=EventKind.BACKUP_CHANGED,
                occurred_at="2026-09-12T12:00:02Z",
                level=ObservationLevel.WARN,
                environment=ObservationEnvironment.PROD,
                attributes={
                    "status": (
                        "checkpoint_source_operation_teardown_failed_"
                        "writer_revalidated"
                    ),
                    "reason_code": "checkpoint_source_published",
                    "byte_count": 4096,
                    "duration_seconds": 0.009,
                },
            )
        )
        self.assertEqual(
            TOOL._checkpoint_source_capture_warning(teardown_observer),
            {
                "code": (
                    "checkpoint_source_operation_teardown_failed_"
                    "writer_revalidated"
                ),
                "reason_code": "checkpoint_source_published",
                "database_bytes": 4096,
                "handoff_elapsed_ms": 9,
            },
        )

    def test_host_bridge_preserves_exact_checkpoint_source_failure_code(self) -> None:
        epoch, epoch_id = _epoch_projection()
        bridge = _bridge_request(
            "execute_semantic_operation",
            {
                "request": _request("checkpoint", {}),
                "binding": {
                    "rootThreadId": "thread.root",
                    "executiveEpochId": epoch_id,
                },
            },
        )
        failures = (
            TOOL.CheckpointSourceError(
                "checkpoint_source_publication_failed",
                "checkpoint source publication failed",
            ),
            TOOL.CheckpointSourceReacquisitionError(
                "checkpoint source writer reacquisition failed",
                capture_failure_code="checkpoint_source_publication_failed",
                published_source=None,
            ),
        )
        for failure in failures:
            with self.subTest(code=failure.code):
                facade = SimpleNamespace(
                    current_epoch=lambda: epoch,
                    execute_semantic_operation=Mock(side_effect=failure),
                )
                exit_code, result = self._run_bridge(bridge, facade)
                self.assertEqual(exit_code, 1, result)
                self.assertEqual(result["warnings"], [])
                self.assertEqual(result["errors"][0]["code"], failure.code)

    def test_host_bridge_projects_busy_checkpoint_source_as_success_warning(
        self,
    ) -> None:
        from research_core.observability import (
            EventKind,
            ObservationEnvironment,
            ObservationLevel,
            StructuredEvent,
        )

        epoch, epoch_id = _epoch_projection()
        expected = {
            "schema_version": TOOL.MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
            "operation": "checkpoint",
            "status": "completed",
            "result": {
                "checkpoint_id": "checkpoint:busy-warning-fixture",
                "executive_epoch_id": epoch_id,
                "state": "checkpointed",
            },
            "error": None,
        }

        def opened(*_args: object, **kwargs: object) -> object:
            observer = kwargs["observer"]

            def checkpoint(
                _request: object, *, executive_epoch_id: str
            ) -> dict[str, object]:
                assert executive_epoch_id == epoch_id
                observer.emit_event(
                    StructuredEvent(
                        kind=EventKind.BACKUP_CHANGED,
                        occurred_at="2026-09-12T12:00:00Z",
                        level=ObservationLevel.WARN,
                        environment=ObservationEnvironment.PROD,
                        attributes={
                            "project_id": "project.rh",
                            "project_commit": 18,
                            "writer_epoch": 4,
                            "status": (
                                "checkpoint_source_snapshot_skipped_writer_preserved"
                            ),
                            "reason_code": "checkpoint_source_busy",
                            "duration_seconds": 0.003,
                        },
                    )
                )
                return expected

            return SimpleNamespace(
                current_epoch=lambda: epoch,
                execute_semantic_operation=checkpoint,
            )

        bridge = _bridge_request(
            "execute_semantic_operation",
            {
                "request": _request("checkpoint", {}),
                "binding": {
                    "rootThreadId": "thread.root",
                    "executiveEpochId": epoch_id,
                },
            },
        )
        with tempfile.TemporaryDirectory() as temporary:
            request_path = Path(temporary) / "bridge.json"
            response_path = Path(temporary) / "bridge-response.json"
            request_path.write_text(json.dumps(bridge), encoding="utf-8")
            with patch.object(TOOL.MissionInterface, "open", side_effect=opened):
                exit_code = TOOL.main(
                    [
                        "host-bridge",
                        "--workspace-root",
                        "C:\\rh-mission\\workspace",
                        "--project-id",
                        "project.rh",
                        "--mission-id",
                        "mission.1",
                        "--request",
                        str(request_path.resolve()),
                        "--response",
                        str(response_path.resolve()),
                        "--format",
                        "json",
                    ]
                )
            result = json.loads(response_path.read_text(encoding="utf-8"))

        self.assertEqual(exit_code, 0, result)
        self.assertEqual(result["data"], expected)
        self.assertEqual(
            result["warnings"],
            [
                {
                    "code": "checkpoint_source_snapshot_skipped_writer_preserved",
                    "reason_code": "checkpoint_source_busy",
                    "database_bytes": None,
                    "handoff_elapsed_ms": 3,
                }
            ],
        )

    def test_checkpoint_source_capacity_warning_requires_exact_measurements(self) -> None:
        from research_core.observability import (
            EventKind, ObservationEnvironment, ObservationLevel, StructuredEvent,
        )

        reserve = 2 * 1024 ** 3
        attributes = {
            "status": "checkpoint_source_snapshot_skipped_writer_preserved",
            "reason_code": "checkpoint_source_insufficient_capacity",
            "byte_count": 4096,
            "duration_seconds": 0.003,
            "capacity_required_bytes": reserve + 4096,
            "capacity_available_bytes": reserve + 4095,
            "capacity_reserve_bytes": reserve,
        }

        def warning(values):
            observer = TOOL.CaptureWorkspaceObserver()
            observer.emit_event(StructuredEvent(
                kind=EventKind.BACKUP_CHANGED,
                occurred_at="2026-09-12T12:00:00Z",
                level=ObservationLevel.WARN,
                environment=ObservationEnvironment.PROD,
                attributes=values,
            ))
            return TOOL._checkpoint_source_capture_warning(observer)

        expected = {
            "code": attributes["status"],
            "reason_code": attributes["reason_code"],
            "database_bytes": 4096,
            "handoff_elapsed_ms": 3,
            **{key: attributes[key] for key in (
                "capacity_required_bytes", "capacity_available_bytes", "capacity_reserve_bytes",
            )},
        }
        self.assertEqual(warning(attributes), expected)
        for changed in (
            {key: value for key, value in attributes.items() if key != "capacity_available_bytes"},
            {**attributes, "capacity_available_bytes": reserve + 4096},
            {**attributes, "capacity_reserve_bytes": reserve - 1},
            {**attributes, "capacity_required_bytes": reserve + 4097},
            {**attributes, "reason_code": "checkpoint_source_busy"},
        ):
            with self.subTest(attributes=changed):
                self.assertIsNone(warning(changed))
        teardown = "checkpoint_source_operation_teardown_failed_writer_revalidated"
        self.assertEqual(warning({**attributes, "status": teardown}), {**expected, "code": teardown})

    def test_host_bridge_reports_committed_checkpoint_on_unsafe_handoff(
        self,
    ) -> None:
        epoch, epoch_id = _epoch_projection()
        completed = {
            "schema_version": TOOL.MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
            "operation": "checkpoint",
            "status": "completed",
            "result": {
                "checkpoint_id": "checkpoint:unsafe-handoff-fixture",
                "executive_epoch_id": epoch_id,
                "state": "checkpointed",
            },
            "error": None,
        }
        failure = TOOL.CheckpointCommittedSourceHandoffError(
            semantic_result=completed,
            cause=TOOL.CheckpointSourceReacquisitionError(
                "checkpoint source writer reacquisition failed",
                capture_failure_code="checkpoint_source_publication_failed",
                published_source=None,
            ),
        )
        facade = SimpleNamespace(
            current_epoch=lambda: epoch,
            execute_semantic_operation=Mock(side_effect=failure),
        )
        exit_code, result = self._run_bridge(
            _bridge_request(
                "execute_semantic_operation",
                {
                    "request": _request("checkpoint", {}),
                    "binding": {
                        "rootThreadId": "thread.root",
                        "executiveEpochId": epoch_id,
                    },
                },
            ),
            facade,
        )

        self.assertEqual(exit_code, 1, result)
        self.assertEqual(result["status"], "error")
        self.assertTrue(result["data"]["checkpoint_completed"])
        self.assertEqual(result["data"]["checkpoint"], completed["result"])
        self.assertEqual(result["data"]["canonical_effect"], "none")
        self.assertEqual(result["data"]["mathematical_effect"], "none")
        self.assertEqual(result["data"]["continuation_safety"], "unsafe")
        self.assertEqual(result["data"]["source_publication_state"], "unknown")
        self.assertEqual(
            result["data"]["source_handoff_failure_code"],
            "checkpoint_source_reacquisition_failed",
        )
        self.assertEqual(
            result["errors"][0]["code"],
            "checkpoint_committed_source_handoff_failed",
        )
        self.assertEqual(
            result["errors"][0]["reason_code"],
            "checkpoint_source_reacquisition_failed",
        )
        self.assertTrue(result["errors"][0]["checkpoint_completed"])
        self.assertEqual(
            result["errors"][0]["checkpoint_id"],
            completed["result"]["checkpoint_id"],
        )

        unverified = TOOL.CheckpointCommittedSourceHandoffError(
            semantic_result=completed,
            cause=TOOL.CheckpointSourceError(
                "checkpoint_source_writer_state_unverified",
                "writer release outcome could not be verified",
            ),
        )
        unverified_facade = SimpleNamespace(
            current_epoch=lambda: epoch,
            execute_semantic_operation=Mock(side_effect=unverified),
        )
        exit_code, result = self._run_bridge(
            _bridge_request(
                "execute_semantic_operation",
                {
                    "request": _request("checkpoint", {}),
                    "binding": {
                        "rootThreadId": "thread.root",
                        "executiveEpochId": epoch_id,
                    },
                },
            ),
            unverified_facade,
        )
        self.assertEqual(exit_code, 1, result)
        self.assertEqual(result["status"], "error")
        self.assertTrue(result["data"]["checkpoint_completed"])
        self.assertEqual(result["data"]["checkpoint"], completed["result"])
        self.assertEqual(result["data"]["continuation_safety"], "unverified")
        self.assertEqual(
            result["data"]["source_handoff_failure_code"],
            "checkpoint_source_writer_state_unverified",
        )

        safe_cause = TOOL.CheckpointSourceError(
            "checkpoint_source_invalid",
            "published source failed exact validation after safe writer reacquisition",
        )
        safe_cause.writer_reacquired = True
        safe_cause.published_source = object()
        safe = TOOL.CheckpointCommittedSourceHandoffError(
            semantic_result=completed,
            cause=safe_cause,
        )
        safe_facade = SimpleNamespace(
            current_epoch=lambda: epoch,
            execute_semantic_operation=Mock(side_effect=safe),
        )
        exit_code, result = self._run_bridge(
            _bridge_request(
                "execute_semantic_operation",
                {
                    "request": _request("checkpoint", {}),
                    "binding": {
                        "rootThreadId": "thread.root",
                        "executiveEpochId": epoch_id,
                    },
                },
            ),
            safe_facade,
        )
        self.assertEqual(exit_code, 1, result)
        self.assertEqual(result["status"], "error")
        self.assertTrue(result["data"]["checkpoint_completed"])
        self.assertEqual(result["data"]["checkpoint"], completed["result"])
        self.assertEqual(result["data"]["continuation_safety"], "safe")
        self.assertEqual(result["data"]["source_publication_state"], "published")
        self.assertEqual(
            result["data"]["source_handoff_failure_code"],
            "checkpoint_source_invalid",
        )

    def test_host_bridge_retains_exact_semantic_validation_location(self) -> None:
        epoch, epoch_id = _epoch_projection()
        calls: list[object] = []
        facade = SimpleNamespace(
            current_epoch=lambda: epoch,
            execute_semantic_operation=lambda request, *, executive_epoch_id: calls.append(
                (request, executive_epoch_id)
            ),
        )
        payload = {
            "request": _request(
                "record_candidate",
                {
                    "candidate_id": "candidate:missing-standing-basis",
                    "proposal_kind": "lemma",
                    "exact_statement": "A bounded candidate statement.",
                    "standing": {"status": "open", "basis": ""},
                },
            ),
            "binding": {
                "rootThreadId": "thread.root",
                "executiveEpochId": epoch_id,
            },
        }

        exit_code, result = self._run_bridge(
            _bridge_request("execute_semantic_operation", payload),
            facade,
        )

        self.assertEqual(exit_code, 1)
        self.assertEqual(calls, [])
        self.assertEqual(
            result["errors"][0]["code"], "mission_operation_request_invalid"
        )
        self.assertEqual(
            result["errors"][0]["location"], "$.input.standing.basis"
        )
        self.assertIn("targeted usage guide", result["errors"][0]["retry_hint"])

    def test_host_bridge_rejects_record_context_retrieval_handles_at_exact_field(self) -> None:
        epoch, epoch_id = _epoch_projection()
        calls: list[object] = []
        facade = SimpleNamespace(
            current_epoch=lambda: epoch,
            execute_semantic_operation=lambda request, *, executive_epoch_id: calls.append(
                (request, executive_epoch_id)
            ),
        )
        payload = {
            "request": _request(
                "record_context",
                {
                    "context_id": "context:shared-research-question",
                    "subject": "One exact retained question.",
                    "question": "Which obstruction survives?",
                    "material": [
                        {
                            "id": "evidence:current-obstruction@1",
                            "why": "A retrieval handle is not a current-owner id.",
                        }
                    ],
                },
            ),
            "binding": {
                "rootThreadId": "thread.root",
                "executiveEpochId": epoch_id,
            },
        }

        exit_code, result = self._run_bridge(
            _bridge_request("execute_semantic_operation", payload),
            facade,
        )

        self.assertEqual(exit_code, 1)
        self.assertEqual(calls, [])
        self.assertEqual(
            result["errors"][0]["code"], "mission_operation_request_invalid"
        )
        self.assertEqual(
            result["errors"][0]["location"], "$.input.material[0].id"
        )
        self.assertIn("targeted usage guide", result["errors"][0]["retry_hint"])

    def test_host_binding_reads_only_direct_current_epoch_facts(self) -> None:
        epoch, epoch_id = _epoch_projection()
        binding = TOOL._current_epoch_binding(
            SimpleNamespace(current_epoch=lambda: epoch)
        )
        self.assertEqual(
            binding,
            {
                "state": "open",
                "rootThreadId": "thread.root",
                "executiveEpochId": epoch_id,
                "workspaceRoot": "C:\\rh-mission\\workspace",
            },
        )

        stopped, _handle = _epoch_projection(state="closed")
        with self.assertRaisesRegex(
            TOOL.MissionInterfaceError,
            "not bound to an allowed current executive epoch",
        ):
            TOOL._current_epoch_binding(SimpleNamespace(current_epoch=lambda: stopped))

    def test_direct_lifecycle_actions_reject_legacy_aliases_and_open_shapes(
        self,
    ) -> None:
        facade = SimpleNamespace()
        invalid_requests = (
            _bridge_request(
                "open_executive_epoch",
                {
                    "role": "predecessor",
                    "openingDisposition": "initial",
                    "rootThreadId": "thread.root",
                    "objective": "Legacy opening prose.",
                    "workspaceRoot": "C:\\rh-mission\\workspace",
                },
            ),
            _bridge_request("authorize_executive_epoch", {"role": "host"}),
            _bridge_request(
                "bind_executive_epoch",
                {
                    "executiveEpochId": "epoch.1",
                    "rootThreadId": "thread.root",
                },
            ),
            _bridge_request(
                "record_failed_executive_epoch",
                {
                    "context": {"reason": "legacy"},
                    "binding": {
                        "role": "predecessor",
                        "executiveEpochId": "epoch.1",
                    },
                },
            ),
            _bridge_request(
                "record_direct_failed_executive_epoch",
                {
                    "executiveEpochId": "epoch.1",
                    "reconciliation": {},
                },
            ),
        )
        for request in invalid_requests:
            with self.subTest(action=request["action"]):
                exit_code, result = self._run_bridge(request, facade)
                self.assertEqual(exit_code, 1, result)
                self.assertEqual(
                    result["errors"][0]["code"],
                    "mission_host_bridge_request_invalid",
                )

    def test_direct_failure_remains_dispatchable_after_mission_fence(
        self,
    ) -> None:
        epoch, epoch_id = _epoch_projection(state="mission_fenced")
        reconciliation = {
            "stage": "goal_runtime",
            "failure_reason": "goal ended without a checkpoint",
        }
        calls: list[object] = []
        facade = SimpleNamespace(
            current_epoch=lambda: epoch,
            record_direct_failed_executive_epoch_from_owner=lambda value: (
                calls.append(value)
                or {
                    "executive_epoch_id": epoch_id,
                    "state": "failed_before_checkpoint",
                }
            ),
            execute_semantic_operation=lambda _request, *, executive_epoch_id: {},
        )
        failed_payload = {
            "executiveEpochId": epoch_id,
            "reconciliation": reconciliation,
        }
        exit_code, result = self._run_bridge(
            _bridge_request(
                "record_direct_failed_executive_epoch",
                failed_payload,
            ),
            facade,
        )
        self.assertEqual(exit_code, 0, result)
        self.assertEqual(calls, [failed_payload])
        self.assertEqual(
            result["data"],
            {
                "executive_epoch_id": epoch_id,
                "state": "failed_before_checkpoint",
            },
        )

        semantic_payload = {
            "request": _request("orient", {}),
            "binding": {
                "rootThreadId": "thread.root",
                "executiveEpochId": epoch_id,
            },
        }
        exit_code, result = self._run_bridge(
            _bridge_request("execute_semantic_operation", semantic_payload),
            facade,
        )
        self.assertEqual(exit_code, 1, result)
        self.assertEqual(
            result["errors"][0]["code"],
            "mission_host_bridge_binding_mismatch",
        )

    def test_mission_fence_lost_response_remains_dispatchable(self) -> None:
        epoch, epoch_id = _epoch_projection(state="mission_fenced")
        calls: list[object] = []

        def fence(
            value: object,
            *,
            executive_epoch_id: str,
        ) -> dict[str, object]:
            calls.append(
                {
                    "context": value,
                    "executive_epoch_id": executive_epoch_id,
                }
            )
            return {"mission_id": "mission.1", "state": "fenced"}

        context = {
            "threadId": "thread.root",
            "reason": "unknown_effect",
            "containmentScope": "mission_fence",
        }
        facade = SimpleNamespace(
            current_epoch=lambda: epoch,
            fence_mission_from_owner=fence,
        )
        exit_code, result = self._run_bridge(
            _bridge_request(
                "fence_mission",
                {
                    "context": context,
                    "binding": {"executiveEpochId": epoch_id},
                },
            ),
            facade,
        )
        self.assertEqual(exit_code, 0, result)
        self.assertEqual(
            result["data"],
            {"mission_id": "mission.1", "state": "fenced"},
        )
        self.assertEqual(
            calls,
            [{"context": context, "executive_epoch_id": epoch_id}],
        )

    def test_mission_fence_preserves_fixed_failure_details_without_error_text(self) -> None:
        epoch, epoch_id = _epoch_projection()
        private_text = "UNRESTRICTED_ERROR_TEXT_MUST_NOT_ENTER_SAFE_CODES"
        cases = (
            (TOOL.StaleCommandError(private_text), "owner", "stale_command", None),
            (TOOL.CommandConflictError(private_text), "store", "command_conflict", None),
            (TypeError(private_text), "owner", "type", None),
            (ValueError(private_text), "store", "value", None),
            (
                TOOL.MissionOwnerError("mission_contract_invalid", private_text, private_text),
                "owner", "mission_owner", "mission_fence_mission_contract_invalid",
            ),
            (
                TOOL.MissionOwnerError(private_text, private_text, private_text),
                "owner", "mission_owner", None,
            ),
            (
                TOOL.MissionFenceStaleCommandError(
                    private_text,
                    diagnostic_code="mission_fence_store_authorized_root_stale",
                ),
                "store", "stale_command", "mission_fence_store_authorized_root_stale",
            ),
        )
        for error, stage, category, condition in cases:
            with self.subTest(stage=stage, category=category, condition=condition):
                def fence(*_args: object, **_kwargs: object) -> object:
                    with TOOL.mission_fence_diagnostic_stage(stage):
                        raise error

                facade = SimpleNamespace(
                    current_epoch=lambda: epoch, fence_mission_from_owner=fence
                )
                exit_code, result = self._run_bridge(
                    _bridge_request("fence_mission", {
                        "context": {
                            "threadId": "thread.root", "reason": "mission_consistency_failure",
                            "containmentScope": "mission_fence",
                        },
                        "binding": {"executiveEpochId": epoch_id},
                    }),
                    facade,
                )
                self.assertEqual(exit_code, 2, result)
                codes = [item["code"] for item in result["errors"]]
                expected = [
                    "invalid_invocation", f"mission_fence_stage_{stage}",
                    f"mission_fence_error_{category}",
                ]
                if condition is not None:
                    expected.append(condition)
                self.assertEqual(codes, expected)
                self.assertNotIn(private_text, json.dumps(result["errors"][1:]))
                self.assertNotIn(private_text, json.dumps(codes))
                # The original protected tool response and exception are unchanged.
                self.assertEqual(result["errors"][0]["message"], private_text)
                self.assertEqual(str(error), private_text)

        with self.assertRaises(ValueError):
            TOOL.MissionFenceStaleCommandError(private_text, diagnostic_code=private_text)

    def test_mission_fence_host_binding_stage_remains_fail_closed(self) -> None:
        epoch, epoch_id = _epoch_projection(state="closed")
        fence = unittest.mock.Mock()
        exit_code, result = self._run_bridge(
            _bridge_request("fence_mission", {
                "context": {
                    "threadId": "thread.root", "reason": "mission_consistency_failure",
                    "containmentScope": "mission_fence",
                },
                "binding": {"executiveEpochId": epoch_id},
            }),
            SimpleNamespace(current_epoch=lambda: epoch, fence_mission_from_owner=fence),
        )
        self.assertEqual(exit_code, 1, result)
        self.assertEqual([item["code"] for item in result["errors"]], [
            "mission_host_bridge_binding_mismatch",
            "mission_fence_stage_host_binding", "mission_fence_error_mission_interface",
        ])
        fence.assert_not_called()

    def test_non_fence_failure_has_no_fence_diagnostic_codes(self) -> None:
        def fail_reconstruct() -> object:
            raise ValueError("ordinary diagnostic")

        exit_code, result = self._run_bridge(
            _bridge_request("reconstruct", {}),
            SimpleNamespace(reconstruct=fail_reconstruct),
        )
        self.assertEqual(exit_code, 2, result)
        self.assertEqual([item["code"] for item in result["errors"]], ["invalid_invocation"])

    def test_owner_model_migration_validates_closed_request_before_owner_call(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            request_path = root / "migration.json"
            request = {
                "schema_version": "mathematical_research.mission_model_policy_migration_request.v1",
                "project_id": "project.rh", "mission_id": "mission.1",
                "workspace_root": str(root), "target_release_sha": "a" * 40,
                "expected_mission_revision": 2,
                "expected_mission_payload_sha256": "b" * 64,
                "expected_canonical_authority_digest": "c" * 64,
            }
            calls = []
            def migrate(**kwargs):
                calls.append(kwargs)
                return {"schema_version": "mathematical_research.mission_model_policy_migration_result.v1", "model": "gpt-6-astra"}
            facade = SimpleNamespace(migrate_model_policy_from_owner=migrate)
            argv = ["owner-migrate-model-policy", "--workspace-root", str(root),
                    "--project-id", "project.rh", "--mission-id", "mission.1",
                    "--request", str(request_path), "--format", "json"]
            mutations = [None, {"extra": True}, {"project_id": "other"},
                         {"mission_id": "other"}, {"workspace_root": "relative"},
                         {"target_release_sha": "d" * 40}, {"expected_mission_revision": True},
                         {"expected_mission_revision": 0}, {"expected_mission_payload_sha256": "x" * 64},
                         {"expected_canonical_authority_digest": "c" * 64 + "\n"}]
            for mutation in mutations:
                with self.subTest(mutation=mutation):
                    request_path.write_text(json.dumps({**request, **(mutation or {})}), encoding="utf-8")
                    output = io.StringIO()
                    with patch.object(TOOL, "_read_owner_release_commit", return_value="a" * 40), \
                         patch.object(TOOL.MissionInterface, "open", autospec=True, return_value=facade) as opened, \
                         patch.object(TOOL, "load_canonical_snapshot") as canonical_load, \
                         redirect_stdout(output):
                        code = TOOL.main(argv)
                    result = json.loads(output.getvalue())
                    canonical_load.assert_not_called()
                    if mutation is None:
                        self.assertEqual(code, 0, result)
                        self.assertEqual(result["verb"], "owner-migrate-model-policy")
                        opened.assert_called_once_with(root, expected_project_id="project.rh", expected_mission_id="mission.1")
                    else:
                        self.assertNotEqual(code, 0, result)
                        opened.assert_not_called()
            self.assertEqual(calls, [{
                "expected_mission_revision": 2,
                "expected_mission_payload_sha256": "b" * 64,
                "expected_canonical_authority_digest": "c" * 64,
            }])
            self.assertNotIn("owner-migrate-model-policy", TOOL._HOST_BRIDGE_ACTIONS)

    def test_owner_reauthorization_validates_closed_incident_request_before_owner_call(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            other_root = root / "other"
            other_root.mkdir()
            request_path = root / "reauthorization.json"
            request = {
                "schema_version": "mathematical_research.mission_reauthorization_request.v1",
                "project_id": "project.rh", "mission_id": "mission.1",
                "workspace_root": str(root), "target_release_sha": "a" * 40,
                "expected_mission_revision": 2,
                "expected_mission_payload_sha256": "b" * 64,
                "executive_epoch_id": "epoch.incident", "root_thread_id": "thread.incident",
                "expected_terminal_event_sha256": "d" * 64,
                "expected_canonical_authority_digest": "c" * 64,
            }
            owner_result = {
                "schema_version": "mathematical_research.mission_reauthorization_result.v1",
                "idempotent": True,
                "source_mission_ref": {"revision": 2, "payload_sha256": "b" * 64},
                "target_mission_ref": {"revision": 3, "payload_sha256": "e" * 64},
            }
            reauthorize = unittest.mock.Mock(return_value=owner_result)
            facade = SimpleNamespace(reauthorize_mission_from_owner=reauthorize)
            argv = ["owner-reauthorize-mission", "--workspace-root", str(root),
                    "--project-id", "project.rh", "--mission-id", "mission.1",
                    "--request", str(request_path), "--format", "json"]
            mutations = [
                {"extra": True}, {"schema_version": "unrecognized.v1"},
                {"project_id": "other"}, {"mission_id": "other"},
                {"workspace_root": "relative"}, {"workspace_root": str(other_root)},
                {"target_release_sha": "f" * 40}, {"target_release_sha": "A" * 40},
                {"expected_mission_revision": True}, {"expected_mission_revision": 0},
                {"expected_mission_revision": "2"},
                {"expected_mission_payload_sha256": "x" * 64},
                {"executive_epoch_id": ""}, {"executive_epoch_id": " epoch.incident"},
                {"root_thread_id": None}, {"root_thread_id": "thread.incident\n"},
                {"expected_terminal_event_sha256": "D" * 64},
                {"expected_terminal_event_sha256": 7},
                {"expected_canonical_authority_digest": "c" * 64 + "\n"},
            ]
            cases = [("valid", request)]
            cases.extend((str(mutation), {**request, **mutation}) for mutation in mutations)
            cases.extend(
                (f"missing {name}", {key: value for key, value in request.items() if key != name})
                for name in request
            )
            for label, payload in cases:
                with self.subTest(case=label):
                    request_path.write_text(json.dumps(payload), encoding="utf-8")
                    output = io.StringIO()
                    with patch.object(TOOL, "_read_owner_release_commit", return_value="a" * 40), \
                         patch.object(TOOL.MissionInterface, "open", autospec=True, return_value=facade) as opened, \
                         patch.object(TOOL, "load_canonical_snapshot") as canonical_load, \
                         redirect_stdout(output):
                        code = TOOL.main(argv)
                    result = json.loads(output.getvalue())
                    canonical_load.assert_not_called()
                    if label == "valid":
                        self.assertEqual(code, 0, result)
                        self.assertEqual(result["verb"], "owner-reauthorize-mission")
                        self.assertEqual(result["data"], owner_result)
                        opened.assert_called_once_with(root, expected_project_id="project.rh", expected_mission_id="mission.1")
                    else:
                        self.assertEqual(code, 2, result)
                        self.assertEqual([item["code"] for item in result["errors"]], ["invalid_invocation"])
                        opened.assert_not_called()
            reauthorize.assert_called_once_with(
                expected_mission_revision=2,
                expected_mission_payload_sha256="b" * 64,
                executive_epoch_id="epoch.incident",
                root_thread_id="thread.incident",
                expected_terminal_event_sha256="d" * 64,
                expected_canonical_authority_digest="c" * 64,
            )
            self.assertNotIn("owner-reauthorize-mission", TOOL._HOST_BRIDGE_ACTIONS)
            self.assertNotIn("owner-reauthorize-mission", [item["verb"] for item in TOOL._CLI_PROJECTION["verbs"]])

    def test_owner_scientific_context_binding_validates_before_owner_access(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            other_root = root / "other"
            other_root.mkdir()
            request_path = root / "scientific-context-binding.json"
            request = {
                "schema_version": "mathematical_research.mission_scientific_context_binding_request.v1",
                "project_id": "project.rh",
                "mission_id": "mission.1",
                "workspace_root": str(root),
                "target_release_sha": "a" * 40,
                "expected_mission_revision": 2,
                "expected_mission_payload_sha256": "b" * 64,
                "expected_canonical_authority_digest": "c" * 64,
                "context_id": "science.rh",
                "expected_context_revision": 4,
                "expected_context_payload_sha256": "d" * 64,
            }
            owner_result = {
                "schema_version": "mathematical_research.mission_scientific_context_binding_result.v1",
                "idempotent": True,
                "source_mission_ref": {"revision": 2, "payload_sha256": "b" * 64},
                "target_mission_ref": {"revision": 3, "payload_sha256": "e" * 64},
                "scientific_context_ref": {
                    "context_id": "science.rh", "revision": 4, "payload_sha256": "d" * 64,
                },
            }
            bind = Mock(return_value=owner_result)
            facade = SimpleNamespace(bind_scientific_context_from_owner=bind)
            argv = [
                "owner-bind-scientific-context", "--workspace-root", str(root),
                "--project-id", "project.rh", "--mission-id", "mission.1",
                "--request", str(request_path), "--format", "json",
            ]
            mutations = [
                {"extra": True}, {"schema_version": "unrecognized.v1"},
                {"project_id": "other"}, {"mission_id": "other"},
                {"workspace_root": "relative"}, {"workspace_root": str(other_root)},
                {"target_release_sha": "f" * 40}, {"target_release_sha": "A" * 40},
                {"expected_mission_revision": True}, {"expected_mission_revision": 0},
                {"expected_mission_revision": "2"},
                {"expected_mission_payload_sha256": "x" * 64},
                {"expected_mission_payload_sha256": "B" * 64},
                {"expected_canonical_authority_digest": "c" * 64 + "\n"},
                {"expected_context_revision": True}, {"expected_context_revision": 0},
                {"expected_context_revision": -1}, {"expected_context_revision": "4"},
                {"expected_context_payload_sha256": "D" * 64},
                {"expected_context_payload_sha256": "d" * 63},
                {"expected_context_payload_sha256": None},
                {"context_id": ""}, {"context_id": " science.rh"},
                {"context_id": "science.rh\n"}, {"context_id": "context:science.rh"},
                {"context_id": "science.rh@4"}, {"context_id": "Context title"},
                {"context_id": "science/rh"}, {"context_id": r"C:\science\rh"},
                {"context_id": None}, {"context_id": {"context_id": "science.rh"}},
            ]
            cases = [("valid", request)]
            cases.extend((str(mutation), {**request, **mutation}) for mutation in mutations)
            cases.extend(
                (f"missing {name}", {key: value for key, value in request.items() if key != name})
                for name in request
            )
            for label, payload in cases:
                with self.subTest(case=label):
                    request_path.write_text(json.dumps(payload), encoding="utf-8")
                    output = io.StringIO()
                    with patch.object(TOOL, "_read_owner_release_commit", return_value="a" * 40), \
                         patch.object(TOOL.MissionInterface, "open", autospec=True, return_value=facade) as opened, \
                         patch.object(TOOL, "load_canonical_snapshot") as canonical_load, \
                         redirect_stdout(output):
                        code = TOOL.main(argv)
                    result = json.loads(output.getvalue())
                    canonical_load.assert_not_called()
                    if label == "valid":
                        self.assertEqual(code, 0, result)
                        self.assertEqual(result["verb"], "owner-bind-scientific-context")
                        self.assertEqual(result["data"], owner_result)
                        opened.assert_called_once_with(
                            root, expected_project_id="project.rh", expected_mission_id="mission.1"
                        )
                    else:
                        self.assertEqual(code, 2, result)
                        self.assertEqual(
                            [item["code"] for item in result["errors"]], ["invalid_invocation"]
                        )
                        opened.assert_not_called()
            bind.assert_called_once_with(
                expected_mission_revision=2,
                expected_mission_payload_sha256="b" * 64,
                expected_canonical_authority_digest="c" * 64,
                context_id="science.rh",
                expected_context_revision=4,
                expected_context_payload_sha256="d" * 64,
            )
            self.assertNotIn("owner-bind-scientific-context", TOOL._HOST_BRIDGE_ACTIONS)
            self.assertNotIn(
                "owner-bind-scientific-context", [item["verb"] for item in TOOL._CLI_PROJECTION["verbs"]]
            )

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
            native_index = payload["data"]["native_index"]
            self.assertEqual((native_index["project_id"], native_index["witness_version"],
                              native_index["current_project_commit"]),
                             ("project.riemann_hypothesis", 4, 1))
            self.assertEqual(native_index["format_id"], "rhx-temporal-frontcoded-v3")
            self.assertEqual(
                {key: value for key, value in payload["data"].items() if key != "native_index"},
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
            self.assertEqual(reopened.current_epoch()["state"], "not_opened")
            with reopened._store.snapshot_connection() as connection:
                mission_rows = tuple(
                    connection.execute(
                        "SELECT revision, payload_json FROM mission_revision "
                        "WHERE object_id = ? ORDER BY revision",
                        ("mission.example.rh.fixture6",),
                    )
                )
                branch_rows = tuple(
                    connection.execute(
                        "SELECT revision, payload_json FROM branch_revision "
                        "WHERE object_id = ? ORDER BY revision",
                        ("branch.rh.primary.6",),
                    )
                )
                strategy_rows = tuple(
                    connection.execute(
                        "SELECT revision, payload_json FROM strategy_revision "
                        "WHERE object_id = ? ORDER BY revision",
                        ("strategy.rh.primary.6",),
                    )
                )
                aggregate_rows = connection.execute(
                    "SELECT COUNT(*) FROM mission_bundle_snapshot"
                ).fetchone()[0]
                writer_rows = connection.execute(
                    "SELECT COUNT(*) FROM writer_epoch"
                ).fetchone()[0]
                epoch_rows = connection.execute(
                    "SELECT COUNT(*) FROM executive_epoch_event"
                ).fetchone()[0]
                metadata = connection.execute(
                    "SELECT canonical_authority_json, canonical_authority_digest "
                    "FROM workspace_metadata WHERE singleton = 1"
                ).fetchone()
            self.assertEqual(tuple(row["revision"] for row in mission_rows), (1,))
            self.assertEqual(
                json.loads(mission_rows[0]["payload_json"]), seed["mission"]
            )
            self.assertEqual(tuple(row["revision"] for row in branch_rows), (1,))
            self.assertEqual(tuple(row["revision"] for row in strategy_rows), (1,))
            self.assertEqual(
                json.loads(branch_rows[0]["payload_json"]),
                seed["opening_branch"],
            )
            self.assertEqual(
                json.loads(strategy_rows[0]["payload_json"]), seed["strategy"]
            )
            self.assertEqual(aggregate_rows, 0)
            self.assertEqual(writer_rows, 1)
            self.assertEqual(epoch_rows, 0)
            authority = json.loads(metadata["canonical_authority_json"])
            self.assertEqual(
                set(authority),
                {
                    "binding_version",
                    "source_class",
                    "canonical_state_path",
                    "canonical_state_sha256",
                    "source_commit",
                },
            )
            self.assertEqual(authority["binding_version"], 2)
            self.assertEqual(authority["source_commit"], source_commit)
            self.assertEqual(
                hashlib.sha256(
                    metadata["canonical_authority_json"].encode("utf-8")
                ).hexdigest(),
                metadata["canonical_authority_digest"],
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
            _bridge_request("reconstruct", {}),
            facade,
        )
        self.assertEqual(exit_code, 2)
        self.assertEqual(payload["errors"][0]["code"], "workspace_error")
        self.assertEqual(payload["errors"][0]["owner_error_type"], "WorkspaceIntegrityError")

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
        expected = _orientation_result()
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
        orient_result = _orientation_result()

        class Facade:
            @staticmethod
            def current_epoch() -> dict[str, object]:
                return epoch

            @staticmethod
            def authorize_executive_epoch_from_owner(
                value: object,
            ) -> dict[str, object]:
                calls.append(("authorize", value))
                return {
                    "executive_epoch_id": epoch_handle,
                    "state": "authorized",
                }

            @staticmethod
            def validate_suspended_epoch_cut_from_owner(
                value: object,
            ) -> dict[str, object]:
                calls.append(("validate_suspended", value))
                return {
                    "executive_epoch_id": epoch_handle,
                    "root_thread_id": "thread.root",
                    "state": "bound",
                    "cut_validated": True,
                }

            @staticmethod
            def bind_executive_epoch_from_owner(value: object) -> dict[str, object]:
                calls.append(("bind", value))
                return {
                    "executive_epoch_id": epoch_handle,
                    "state": "bound",
                }

            @staticmethod
            def execute_semantic_operation(
                value: object, *, executive_epoch_id: str
            ) -> dict[str, object]:
                calls.append(
                    (
                        "execute",
                        {
                            "request": value,
                            "executive_epoch_id": executive_epoch_id,
                        },
                    )
                )
                return orient_result

            @staticmethod
            def reconstruct() -> dict[str, object]:
                calls.append(("reconstruct", None))
                return {"state": "reconstructed"}

            @staticmethod
            def capture_native_material_observation(
                value: object, *, executive_epoch_id: str
            ) -> dict[str, object]:
                calls.append(
                    (
                        "capture",
                        {
                            "observation": value,
                            "executive_epoch_id": executive_epoch_id,
                        },
                    )
                )
                return {"status": "captured"}

            @staticmethod
            def fence_mission_from_owner(
                value: object, *, executive_epoch_id: str
            ) -> dict[str, object]:
                calls.append(
                    (
                        "fence",
                        {
                            "context": value,
                            "executive_epoch_id": executive_epoch_id,
                        },
                    )
                )
                return {"status": "fenced"}

            @staticmethod
            def record_direct_failed_executive_epoch_from_owner(
                value: object,
            ) -> dict[str, object]:
                calls.append(("failed", value))
                return {
                    "executive_epoch_id": epoch_handle,
                    "state": "failed_before_checkpoint",
                }

        facade = Facade()
        authorize_payload: dict[str, object] = {
            "expected_cut": {
                "project_commit": 7,
                "current_root_digest": "a" * 64,
                "transition_head_digest": "b" * 64,
                "canonical_authority_digest": "c" * 64,
            }
        }
        bind_payload: dict[str, object] = {
            "executiveEpochId": epoch_handle,
            "rootThreadId": "thread.root",
            "workspaceRoot": "C:\\rh-mission\\workspace",
        }
        suspended_payload: dict[str, object] = {
            **bind_payload,
            "expected_cut": authorize_payload["expected_cut"],
        }
        semantic_request = _request("orient", {})
        semantic_binding: dict[str, object] = {
            "rootThreadId": "thread.root",
            "executiveEpochId": epoch_handle,
        }
        observation: dict[str, object] = {
            "observationId": "observation.1",
            "materialKind": "output",
            "content": "Exact investigator output.",
            "rootThreadId": "thread.root",
            "parentThreadId": "thread.root",
            "childThreadId": "thread.child.1",
        }
        epoch_binding: dict[str, object] = {
            "rootThreadId": "thread.root",
            "executiveEpochId": epoch_handle,
        }
        context: dict[str, object] = {
            "threadId": "thread.child.1",
            "reason": "goal_failed",
            "containmentScope": "goal_local",
        }
        fence_binding: dict[str, object] = {
            "executiveEpochId": epoch_handle,
        }
        fence_context = {
            **context,
            "reason": "unknown_effect",
            "containmentScope": "mission_fence",
        }
        failed_payload: dict[str, object] = {
            "executiveEpochId": epoch_handle,
            "reconciliation": {
                "stage": "goal_runtime",
                "failure_reason": "goal ended without a checkpoint",
            },
        }
        cases = [
            (
                "authorize_executive_epoch",
                authorize_payload,
                {
                    "executive_epoch_id": epoch_handle,
                    "state": "authorized",
                },
            ),
            (
                "validate_suspended_epoch_cut",
                suspended_payload,
                {
                    "executive_epoch_id": epoch_handle,
                    "root_thread_id": "thread.root",
                    "state": "bound",
                    "cut_validated": True,
                },
            ),
            (
                "bind_executive_epoch",
                bind_payload,
                {"executive_epoch_id": epoch_handle, "state": "bound"},
            ),
            (
                "execute_semantic_operation",
                {"request": semantic_request, "binding": semantic_binding},
                orient_result,
            ),
            (
                "reconstruct",
                {},
                {"state": "reconstructed"},
            ),
            (
                "capture_native_material_observation",
                {"observation": observation, "binding": epoch_binding},
                {"status": "captured"},
            ),
            (
                "fence_mission",
                {"context": fence_context, "binding": fence_binding},
                {"status": "fenced"},
            ),
            (
                "record_direct_failed_executive_epoch",
                failed_payload,
                {
                    "executive_epoch_id": epoch_handle,
                    "state": "failed_before_checkpoint",
                },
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
                ("authorize", authorize_payload),
                ("validate_suspended", suspended_payload),
                ("bind", bind_payload),
                (
                    "execute",
                    {
                        "request": semantic_request,
                        "executive_epoch_id": epoch_handle,
                    },
                ),
                ("reconstruct", None),
                (
                    "capture",
                    {
                        "observation": observation,
                        "executive_epoch_id": epoch_handle,
                    },
                ),
                (
                    "fence",
                    {
                        "context": fence_context,
                        "executive_epoch_id": epoch_handle,
                    },
                ),
                ("failed", failed_payload),
            ],
        )

    def test_host_bridge_executes_shared_research_reads_for_workers_and_helpers(self) -> None:
        epoch, epoch_handle = _epoch_projection()
        query_context = {"cursor_mac_key": "ce" * 32}
        calls: list[dict[str, object]] = []
        selections = (
            {"mode": "history_inventory", "purpose": "Find retained sources.", "page_size": 1},
            {"mode": "history_search", "purpose": "Find retained sources.",
             "query": "retained bridge", "fields": ["content"]},
            {"mode": "history_read", "purpose": "Read exact retained sources.",
             "ids": ["branch:branch.history@1"], "include_raw_bodies": True},
            {"mode": "history_traverse", "purpose": "Follow exact retained relationships.",
             "ids": ["branch:branch.history@1"], "relationship_kinds": ["revision_predecessor"]},
        )

        class Facade:
            @staticmethod
            def current_epoch() -> dict[str, object]:
                return epoch

            @staticmethod
            def execute_research_read(
                request: object, *, binding: object, research_query_context: object
            ) -> dict[str, object]:
                calls.append({"request": request, "binding": binding,
                              "research_query_context": research_query_context})
                return {
                    "schema_version": "mathematical_research.research_read_result.v2",
                    "project_id": "project.rh", "mission_id": "mission.1",
                    "executive_epoch_id": epoch_handle,
                    "child_thread_id": binding["actual_child_thread_id"],
                    "mode": "retrieve", "project_commit_cut": 7,
                    "result": {
                        "view": "historical", "purpose": request["selection"]["purpose"],
                        "mode": request["selection"]["mode"], "project_commit_cut": 7,
                        "source_families": ["branches", "evidence"],
                        "coverage": {"meaning": "Retained items at this query cut.",
                                     "omissions": [], "limits": []},
                        "orientation": None,
                        "items": [], "next_cursor": None,
                    },
                }

        for child, parent, depth in (
            ("thread.research", "thread.root", 1),
            ("thread.helper", "thread.research", 2),
            ("thread.a1-review", "thread.root", 1),
        ):
            causal = {
                "rootThreadId": "thread.root", "executiveEpochId": epoch_handle,
                "callerThreadId": child, "parentThreadId": parent,
                "depth": depth,
            }
            owner_binding = {
                "project_id": "project.rh", "mission_id": "mission.1",
                "executive_epoch_id": epoch_handle, "root_thread_id": "thread.root",
                "actual_child_thread_id": child, "actual_parent_thread_id": parent,
                "actual_depth": depth,
            }
            for selection in selections:
                request = {"mode": "retrieve", "selection": selection}
                with self.subTest(child=child, mode=selection["mode"]):
                    exit_code, result = self._run_bridge(
                        _bridge_request("execute_research_read", {
                            "request": request, "binding": causal,
                            "research_query_context": query_context,
                        }), Facade(),
                    )
                    self.assertEqual(exit_code, 0, result)
                    self.assertEqual(result["data"]["result"]["mode"], selection["mode"])
                    self.assertEqual(calls[-1], {"request": request, "binding": owner_binding,
                                                "research_query_context": query_context})
                    self.assertNotIn("grant_id", result["data"])
                    self.assertNotIn("assignment_id", result["data"])

        for changed in ({"rootThreadId": "thread.other"}, {"depth": 0}):
            with self.subTest(invalid_binding=changed):
                exit_code, result = self._run_bridge(
                    _bridge_request("execute_research_read", {
                        "request": {"mode": "retrieve", "selection": selections[0]},
                        "binding": {**causal, **changed},
                        "research_query_context": query_context,
                    }), Facade(),
                )
                self.assertEqual(exit_code, 1, result)

        for invalid in ({"mode": "record_strategy"}, _strategy_request()):
            with self.subTest(write_request=invalid):
                exit_code, result = self._run_bridge(
                    _bridge_request("execute_research_read", {
                        "request": invalid, "binding": causal,
                        "research_query_context": query_context,
                    }), Facade(),
                )
                self.assertEqual(exit_code, 1, result)

    def test_host_bridge_issues_and_executes_exact_candidate_a1_review(self) -> None:
        epoch, epoch_handle = _epoch_projection()
        grant_request = {
            "child_thread_id": "thread.a1-review",
            "assignment": "Independently reconstruct the frozen Candidate A1.",
            "context": {"id": "context:a1-review", "revision": 3},
            "candidate_ref": {
                "id": "candidate:purported-rh-proof",
                "revision": 2,
                "payload_sha256": "a" * 64,
            },
        }
        grant_binding = {
            "rootThreadId": "thread.root",
            "executiveEpochId": epoch_handle,
            "childThreadId": "thread.a1-review",
            "parentThreadId": "thread.root",
            "depth": 1,
        }
        grant = {
            "schema_version": "mathematical_research.candidate_a1_review_grant.v1",
            "grant_id": "b" * 64,
            "grant_digest_sha256": "b" * 64,
        }
        review_request = {
            "mode": "submit",
            "disposition": "admission_ready",
            "review_finding": "No remaining material objection was identified.",
            "no_remaining_material_objection": True,
        }
        review_binding = {
            "rootThreadId": "thread.root",
            "executiveEpochId": epoch_handle,
            "callerThreadId": "thread.a1-review",
            "parentThreadId": "thread.root",
            "depth": 1,
            "turnId": "turn.a1-review.1",
        }
        owner_binding = {
            "project_id": "project.rh",
            "mission_id": "mission.1",
            "executive_epoch_id": epoch_handle,
            "root_thread_id": "thread.root",
            "actual_child_thread_id": "thread.a1-review",
            "actual_parent_thread_id": "thread.root",
            "actual_depth": 1,
        }
        submission = {
            "schema_version": (
                "mathematical_research.candidate_a1_review_submission.v1"
            ),
            "status": "completed",
            "canonical_effect": "none",
            "public_effect": "none",
        }
        calls: list[tuple[str, object]] = []

        class Facade:
            @staticmethod
            def current_epoch() -> dict[str, object]:
                return epoch

            @staticmethod
            def issue_candidate_a1_review_grant(
                request: object, *, binding: object
            ) -> dict[str, object]:
                calls.append(("grant", {"request": request, "binding": binding}))
                return grant

            @staticmethod
            def execute_candidate_a1_review(
                request: object, *, grant: object, binding: object
            ) -> dict[str, object]:
                calls.append(
                    (
                        "review",
                        {"request": request, "grant": grant, "binding": binding},
                    )
                )
                return submission

        facade = Facade()
        exit_code, result = self._run_bridge(
            _bridge_request(
                "issue_candidate_a1_review_grant",
                {"request": grant_request, "binding": grant_binding},
            ),
            facade,
        )
        self.assertEqual(exit_code, 0, result)
        self.assertEqual(result["data"], grant)

        exit_code, result = self._run_bridge(
            _bridge_request(
                "execute_candidate_a1_review",
                {
                    "request": review_request,
                    "grant": grant,
                    "binding": review_binding,
                },
            ),
            facade,
        )
        self.assertEqual(exit_code, 0, result)
        self.assertEqual(result["data"], submission)
        self.assertEqual(
            calls,
            [
                ("grant", {"request": grant_request, "binding": owner_binding}),
                (
                    "review",
                    {
                        "request": review_request,
                        "grant": grant,
                        "binding": owner_binding,
                    },
                ),
            ],
        )

        self_asserting = json.loads(
            json.dumps(
                {
                    "request": {
                        **review_request,
                        "reviewer_thread_id": "thread.a1-review",
                    },
                    "grant": grant,
                    "binding": review_binding,
                }
            )
        )
        exit_code, result = self._run_bridge(
            _bridge_request("execute_candidate_a1_review", self_asserting),
            facade,
        )
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            result["errors"][0]["code"], "candidate_a1_review_request_invalid"
        )

    def test_host_bridge_exposes_exact_role_scoped_complete_claim_admission(self) -> None:
        epoch, epoch_handle = _epoch_projection()
        case_request = {
            "candidate_ref": {
                "id": "candidate:purported-rh-proof",
                "revision": 2,
                "payload_sha256": "a" * 64,
            }
        }
        case_result = {
            "schema_version": (
                "mathematical_research.complete_claim_admission_case_result.v1"
            ),
            "status": "opened",
            "case_ref": {
                "id": "evidence:admission-case",
                "revision": 1,
                "payload_sha256": "b" * 64,
            },
            "canonical_effect": "none",
            "public_effect": "none",
        }
        grant_request = {
            "child_thread_id": "thread.admission-reviewer",
            "assignment": "Independently reconstruct the frozen Admission Case.",
            "context": {"id": "context:admission", "revision": 3},
            "case_ref": case_result["case_ref"],
        }
        grant_binding = {
            "rootThreadId": "thread.root",
            "executiveEpochId": epoch_handle,
            "childThreadId": "thread.admission-reviewer",
            "parentThreadId": "thread.root",
            "depth": 1,
        }
        review_grant = {
            "schema_version": (
                "mathematical_research.complete_claim_admission_grant.v1"
            ),
            "grant_id": "c" * 64,
            "role": "independent_complete_claim_admission_reviewer",
        }
        decision_grant_request = {
            **grant_request,
            "child_thread_id": "thread.admission-admitter",
            "assignment": "Make the role-disjoint exact Admission decision.",
        }
        decision_grant_binding = {
            **grant_binding,
            "childThreadId": "thread.admission-admitter",
        }
        decision_grant = {
            "schema_version": (
                "mathematical_research.complete_claim_admission_grant.v1"
            ),
            "grant_id": "d" * 64,
            "role": "independent_complete_claim_admitter",
        }
        review_request = {"mode": "retrieve"}
        review_binding = {
            "rootThreadId": "thread.root",
            "executiveEpochId": epoch_handle,
            "callerThreadId": "thread.admission-reviewer",
            "parentThreadId": "thread.root",
            "depth": 1,
            "turnId": "turn.admission-reviewer.1",
        }
        decision_request = {
            "mode": "submit",
            "disposition": "authorize_exact_delta",
            "decision_basis": "The frozen exact claim and independent review qualify.",
        }
        decision_binding = {
            **review_binding,
            "callerThreadId": "thread.admission-admitter",
            "turnId": "turn.admission-admitter.1",
        }
        calls: list[tuple[str, object]] = []

        class Facade:
            @staticmethod
            def current_epoch() -> dict[str, object]:
                return epoch

            @staticmethod
            def open_complete_claim_admission_case(
                request: object, *, executive_epoch_id: str
            ) -> dict[str, object]:
                calls.append(
                    (
                        "open",
                        {
                            "request": request,
                            "executive_epoch_id": executive_epoch_id,
                        },
                    )
                )
                return case_result

            @staticmethod
            def issue_admission_review_grant(
                request: object, *, binding: object
            ) -> dict[str, object]:
                calls.append(("review_grant", {"request": request, "binding": binding}))
                return review_grant

            @staticmethod
            def issue_admission_decision_grant(
                request: object, *, binding: object
            ) -> dict[str, object]:
                calls.append(("decision_grant", {"request": request, "binding": binding}))
                return decision_grant

            @staticmethod
            def execute_admission_review(
                request: object, *, grant: object, binding: object
            ) -> dict[str, object]:
                calls.append(
                    (
                        "review",
                        {"request": request, "grant": grant, "binding": binding},
                    )
                )
                return {"mode": "retrieve", "canonical_effect": "none"}

            @staticmethod
            def execute_admission_decision(
                request: object, *, grant: object, binding: object
            ) -> dict[str, object]:
                calls.append(
                    (
                        "decision",
                        {"request": request, "grant": grant, "binding": binding},
                    )
                )
                return {
                    "status": "completed",
                    "disposition": "authorize_exact_delta",
                    "canonical_effect": "none",
                    "public_effect": "none",
                }

        facade = Facade()
        for action, payload, expected in (
            (
                "open_complete_claim_admission_case",
                {
                    "request": case_request,
                    "binding": {
                        "rootThreadId": "thread.root",
                        "executiveEpochId": epoch_handle,
                    },
                },
                case_result,
            ),
            (
                "issue_admission_review_grant",
                {"request": grant_request, "binding": grant_binding},
                review_grant,
            ),
            (
                "issue_admission_decision_grant",
                {
                    "request": decision_grant_request,
                    "binding": decision_grant_binding,
                },
                decision_grant,
            ),
            (
                "execute_admission_review",
                {
                    "request": review_request,
                    "grant": review_grant,
                    "binding": review_binding,
                },
                {"mode": "retrieve", "canonical_effect": "none"},
            ),
            (
                "execute_admission_decision",
                {
                    "request": decision_request,
                    "grant": decision_grant,
                    "binding": decision_binding,
                },
                {
                    "status": "completed",
                    "disposition": "authorize_exact_delta",
                    "canonical_effect": "none",
                    "public_effect": "none",
                },
            ),
        ):
            exit_code, result = self._run_bridge(
                _bridge_request(action, payload), facade
            )
            self.assertEqual(exit_code, 0, result)
            self.assertEqual(result["data"], expected)

        reviewer_owner_binding = {
            "project_id": "project.rh",
            "mission_id": "mission.1",
            "executive_epoch_id": epoch_handle,
            "root_thread_id": "thread.root",
            "actual_child_thread_id": "thread.admission-reviewer",
            "actual_parent_thread_id": "thread.root",
            "actual_depth": 1,
        }
        admitter_owner_binding = {
            **reviewer_owner_binding,
            "actual_child_thread_id": "thread.admission-admitter",
        }
        self.assertEqual(
            calls,
            [
                (
                    "open",
                    {"request": case_request, "executive_epoch_id": epoch_handle},
                ),
                (
                    "review_grant",
                    {"request": grant_request, "binding": reviewer_owner_binding},
                ),
                (
                    "decision_grant",
                    {
                        "request": decision_grant_request,
                        "binding": admitter_owner_binding,
                    },
                ),
                (
                    "review",
                    {
                        "request": review_request,
                        "grant": review_grant,
                        "binding": reviewer_owner_binding,
                    },
                ),
                (
                    "decision",
                    {
                        "request": decision_request,
                        "grant": decision_grant,
                        "binding": admitter_owner_binding,
                    },
                ),
            ],
        )

        wrong_child = json.loads(
            json.dumps(
                {
                    "request": decision_request,
                    "grant": decision_grant,
                    "binding": {
                        **decision_binding,
                        "parentThreadId": "thread.unrelated-parent",
                    },
                }
            )
        )
        exit_code, result = self._run_bridge(
            _bridge_request("execute_admission_decision", wrong_child), facade
        )
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            result["errors"][0]["code"], "mission_host_bridge_binding_mismatch"
        )
        self.assertEqual(len(calls), 5)

        self_asserting_role = json.loads(
            json.dumps(
                {
                    "request": {**review_request, "role": "admitter"},
                    "grant": review_grant,
                    "binding": review_binding,
                }
            )
        )
        exit_code, result = self._run_bridge(
            _bridge_request("execute_admission_review", self_asserting_role), facade
        )
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            result["errors"][0]["code"], "admission_review_request_invalid"
        )
        self.assertEqual(len(calls), 5)

    def test_formal_host_action_keeps_runtime_facts_server_owned_and_maps_control(
        self,
    ) -> None:
        epoch, epoch_handle = _epoch_projection()
        authority = object()
        store = object()
        cas = object()
        lease = object()
        adapter = object()
        factual_result = {
            "schema": "mr.formal_attempt_reconciliation.v1",
            "session_id": "session.formal.1",
            "attempt_id": "attempt.formal.1",
            "attempt_state": "cancelled",
            "provider_effect_certainty": "known",
            "result_digest_sha256": "b" * 64,
            "raw_capture": None,
            "session_was_terminal": False,
            "session_is_terminal": True,
            "result_bound_to_session": True,
            "terminal_transition_replayed": False,
        }

        class Facade:
            _store = store
            _cas = cas

            @staticmethod
            def current_epoch() -> dict[str, object]:
                return epoch

            @staticmethod
            def _direct_epoch_authority(value: str) -> object:
                self.assertEqual(value, epoch_handle)
                return authority

            @staticmethod
            def _writer_lease() -> object:
                return lease

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            release_root = root / "release"
            codex_home = root / "codex-home"
            release_root.mkdir()
            codex_home.mkdir()
            runtime_payload = {
                "release_root": str(release_root),
                "release_commit": "a" * 40,
                "state_root": str(root / "formal-state"),
                "codex_executable": str(Path(sys.executable).resolve()),
                "codex_home": str(codex_home),
                "outer_containment_id": "rh-host-boundary.1",
                "trusted_mcp_server_ids": ["mcp.readonly"],
                "trusted_app_ids": ["app.readonly"],
                "polling_cadence_seconds": 0.125,
            }
            payload = {
                "request": {
                    "selected_bet_sha256": "c" * 64,
                    "correction_basis": None,
                },
                "binding": {
                    "rootThreadId": "thread.root",
                    "executiveEpochId": epoch_handle,
                },
                "runtime": runtime_payload,
            }
            for requested, force_signal in (("cancel", None), ("force_stop", 99)):
                with self.subTest(requested=requested):
                    installed: dict[int, object] = {}

                    def install(signum: int, handler: object) -> None:
                        installed[int(signum)] = handler

                    def execute(*args: object, **kwargs: object) -> object:
                        self.assertEqual(args, (store,))
                        control = kwargs["control"]
                        signum = (
                            int(TOOL.signal.SIGTERM)
                            if force_signal is None
                            else force_signal
                        )
                        handler = installed[signum]
                        assert callable(handler)
                        handler(signum, None)
                        self.assertEqual(control.requested, requested)
                        runtime = kwargs["runtime"]
                        self.assertEqual(runtime.release_root, release_root)
                        self.assertEqual(runtime.state_root, root / "formal-state")
                        self.assertEqual(runtime.trusted_mcp_server_ids, ("mcp.readonly",))
                        self.assertEqual(runtime.trusted_app_ids, ("app.readonly",))
                        self.assertEqual(kwargs["authority"], authority)
                        self.assertEqual(kwargs["adapter"], adapter)
                        self.assertEqual(kwargs["lease"], lease)
                        self.assertEqual(kwargs["selected_bet_sha256"], "c" * 64)
                        self.assertIsNone(kwargs["correction_basis"])
                        return SimpleNamespace(to_payload=lambda: factual_result)

                    signal_patch = (
                        patch.object(TOOL.signal, "SIGUSR2", force_signal, create=True)
                        if force_signal is not None
                        else patch.object(TOOL.signal, "SIGUSR2", None, create=True)
                    )
                    with (
                        patch.object(
                            TOOL,
                            "build_formal_attempt_adapter",
                            return_value=adapter,
                        ) as built,
                        patch.object(
                            TOOL,
                            "execute_formal_attempt_operation",
                            side_effect=execute,
                        ),
                        patch.object(TOOL.signal, "getsignal", return_value="prior"),
                        patch.object(TOOL.signal, "signal", side_effect=install),
                        signal_patch,
                    ):
                        exit_code, result = self._run_bridge(
                            _bridge_request("execute_formal_attempt", payload),
                            Facade(),
                        )
                    self.assertEqual(exit_code, 0, result)
                    self.assertEqual(result["data"], factual_result)
                    built.assert_called_once()

            model_injected = json.loads(json.dumps(payload))
            model_injected["request"]["provider_id"] = "model-selected-provider"
            exit_code, result = self._run_bridge(
                _bridge_request("execute_formal_attempt", model_injected),
                Facade(),
            )
            self.assertEqual(exit_code, 1)
            self.assertEqual(
                result["errors"][0]["code"],
                "mission_host_bridge_request_invalid",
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
            def capture_native_material_observation(
                value: object, *, executive_epoch_id: str
            ) -> dict[str, object]:
                self.assertEqual(executive_epoch_id, epoch_handle)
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
            "parentThreadId": "thread.root",
            "childThreadId": "thread.child.large",
        }
        binding = {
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
            _bridge_request("reconstruct", {}),
            Facade(),
        )
        self.assertEqual(exit_code, 0, result)
        self.assertEqual(result["data"]["ordinary_large_read"], large_text)

    def test_native_capture_uses_historical_epoch_binding_not_current_authority(
        self,
    ) -> None:
        observation = {
            "observationId": "observation.late",
            "materialKind": "output",
            "content": "Late immutable material from a completed predecessor.",
            "rootThreadId": "thread.predecessor",
            "parentThreadId": "thread.predecessor",
            "childThreadId": "thread.child.late",
        }
        captured: list[object] = []

        def capture(
            value: object, *, executive_epoch_id: str
        ) -> dict[str, object]:
            captured.append(
                {
                    "observation": value,
                    "executive_epoch_id": executive_epoch_id,
                }
            )
            return {"status": "captured", "canonical_effect": "none"}

        facade = SimpleNamespace(
            current_epoch=lambda: (_ for _ in ()).throw(
                AssertionError("historical capture must not query current authority")
            ),
            capture_native_material_observation=capture,
        )
        binding = {
            "rootThreadId": "thread.predecessor",
            "executiveEpochId": "epoch.predecessor",
        }
        exit_code, result = self._run_bridge(
            _bridge_request(
                "capture_native_material_observation",
                {"observation": observation, "binding": binding},
            ),
            facade,
        )
        self.assertEqual(exit_code, 0, result)
        self.assertEqual(
            captured,
            [
                {
                    "observation": observation,
                    "executive_epoch_id": "epoch.predecessor",
                }
            ],
        )

    def test_host_bridge_surfaces_sqlite_busy_without_automatic_replay(self) -> None:
        request = _bridge_request("reconstruct", {})
        for error_code in (
            sqlite3.SQLITE_BUSY,
            sqlite3.SQLITE_BUSY_RECOVERY,
            sqlite3.SQLITE_BUSY_SNAPSHOT,
        ):
            with self.subTest(error_code=error_code):
                busy = sqlite3.OperationalError("database is busy")
                busy.sqlite_errorcode = error_code
                busy.sqlite_errorname = "SQLITE_BUSY_EXTENDED"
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
                            side_effect=busy,
                        ) as opened,
                        self.assertRaises(TOOL.MissionInterfaceError) as raised,
                    ):
                        TOOL._run_host_bridge(arguments, options)
                self.assertEqual(raised.exception.code, "mission_operation_unavailable")
                self.assertIn("no automatic replay occurred", str(raised.exception))
                opened.assert_called_once_with(
                    "C:\\rh-mission\\workspace", "project.rh", "mission.1"
                )

    def test_host_bridge_does_not_retry_sqlite_locked(self) -> None:
        request = _bridge_request("reconstruct", {})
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
                self.assertRaises(sqlite3.OperationalError) as raised,
            ):
                TOOL._run_host_bridge(arguments, options)
        self.assertIs(raised.exception, locked)
        opened.assert_called_once_with(
            "C:\\rh-mission\\workspace", "project.rh", "mission.1"
        )

    def test_host_bridge_busy_failure_diagnostic_is_opt_in_private_and_stage_bound(self) -> None:
        epoch, epoch_handle = _epoch_projection()
        base_request = _bridge_request("execute_research_read", {
            "request": {"mode": "retrieve", "selection": {
                "mode": "read", "purpose": "Read exact retained fixture.",
                "ids": ["evidence:fixture@1"],
            }},
            "binding": {
                "rootThreadId": "thread.root", "executiveEpochId": epoch_handle,
                "callerThreadId": "thread.worker", "parentThreadId": "thread.root",
                "depth": 1,
            },
            "research_query_context": {"cursor_mac_key": "ce" * 32},
        })
        public_failure = None
        for stage in ("owner_open", "host_binding", "owner_execution"):
            for name in ("SQLITE_BUSY", "SQLITE_BUSY_RECOVERY", "SQLITE_BUSY_SNAPSHOT"):
                for opt_in in (None, False, True):
                    with self.subTest(stage=stage, name=name, opt_in=opt_in):
                        busy = sqlite3.OperationalError("Do not emit SQL or request contents.")
                        busy.sqlite_errorcode = getattr(sqlite3, name)
                        busy.sqlite_errorname = name
                        current_epoch = Mock(
                            return_value=epoch,
                            side_effect=busy if stage == "host_binding" else None,
                        )
                        execute_read = Mock(side_effect=busy)
                        facade = SimpleNamespace(
                            current_epoch=current_epoch, execute_research_read=execute_read,
                        )
                        request = dict(base_request)
                        if opt_in is not None:
                            request["include_owner_failure_diagnostic"] = opt_in
                        stderr = io.StringIO()
                        with redirect_stderr(stderr):
                            code, result = self._run_bridge(
                                request, facade,
                                open_error=busy if stage == "owner_open" else None,
                            )
                        self.assertEqual(code, 1)
                        self.assertEqual(stderr.getvalue(), "")
                        self.assertEqual(result["errors"][0]["code"], "mission_operation_unavailable")
                        self.assertIn("no automatic replay occurred", result["errors"][0]["message"])
                        self.assertNotIn("Do not emit SQL", json.dumps(result))
                        diagnostic = result.pop("owner_failure_diagnostic", None)
                        self.assertEqual(diagnostic, {
                            "stage": stage,
                            "sqlite_errorcode": busy.sqlite_errorcode,
                            "sqlite_errorname": name,
                        } if opt_in is True else None)
                        if public_failure is None:
                            public_failure = result
                        self.assertEqual(result, public_failure)
                        self.assertEqual(current_epoch.call_count, int(stage != "owner_open"))
                        self.assertEqual(execute_read.call_count, int(stage == "owner_execution"))

    def test_host_bridge_busy_failure_diagnostic_omits_unknown_names_and_preserves_outcome(self) -> None:
        for error_code, error_name in (
            (sqlite3.SQLITE_BUSY, "SQLITE_BUSY_SNAPSHOT"),
            (sqlite3.SQLITE_BUSY, "Do not emit arbitrary exception metadata."),
            (sqlite3.SQLITE_BUSY, None),
            (sqlite3.SQLITE_BUSY | (4 << 8), "SQLITE_BUSY_FUTURE"),
        ):
            with self.subTest(error_code=error_code, error_name=error_name):
                busy = sqlite3.OperationalError("Do not emit exception text.")
                busy.sqlite_errorcode = error_code
                busy.sqlite_errorname = error_name
                reconstruct = Mock(side_effect=busy)
                code, result = self._run_bridge({
                    **_bridge_request("reconstruct", {}),
                    "include_owner_failure_diagnostic": True,
                    "include_owner_stage_timings": True,
                }, SimpleNamespace(reconstruct=reconstruct))
                self.assertEqual(code, 1)
                reconstruct.assert_called_once_with()
                self.assertEqual(result["owner_failure_diagnostic"], {
                    "stage": "owner_execution", "sqlite_errorcode": error_code,
                    "sqlite_errorname": None,
                })
                self.assertEqual(result["errors"][0]["code"], "mission_operation_unavailable")
                self.assertEqual(result["owner_stage_timings"]["bridge_dispatch"]["failed_calls"], 1)
                self.assertNotIn("Do not emit", json.dumps(result))

        class UnavailableDiagnostic(dict):
            def update(self, *_args, **_kwargs):
                raise OSError("Optional diagnostic sink unavailable.")

        busy = sqlite3.OperationalError("database is busy")
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
        busy.sqlite_errorname = "SQLITE_BUSY"
        with (
            patch.object(TOOL.MissionInterface, "open", side_effect=busy) as opened,
            self.assertRaises(TOOL.MissionInterfaceError) as raised,
        ):
            TOOL._run_validated_host_bridge(
                workspace_root="C:\\rh-mission\\workspace", project_id="project.rh",
                mission_id="mission.1", action="reconstruct", payload={}, warnings=None,
                owner_failure_diagnostic=UnavailableDiagnostic(),
            )
        self.assertEqual(raised.exception.code, "mission_operation_unavailable")
        self.assertIs(raised.exception.__cause__, busy)
        opened.assert_called_once()

    def test_host_bridge_busy_failure_diagnostic_opt_in_is_closed_and_invocation_local(self) -> None:
        for invalid in (None, 0, 1, "true", {}, []):
            with self.subTest(invalid=invalid), patch.object(TOOL.MissionInterface, "open") as opened:
                with self.assertRaises(TOOL.MissionInterfaceError) as raised:
                    TOOL._parse_host_bridge_request({
                        **_bridge_request("reconstruct", {}),
                        "include_owner_failure_diagnostic": invalid,
                    }, project_id="project.rh", mission_id="mission.1")
                self.assertEqual(raised.exception.code, "mission_host_bridge_request_invalid")
                opened.assert_not_called()

        busy = sqlite3.OperationalError("database is busy")
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
        busy.sqlite_errorname = "SQLITE_BUSY"
        diagnostic = {}
        owner_data = {"preserved": "exact owner result"}
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "bridge.json"
            path.write_text(json.dumps({
                **_bridge_request("reconstruct", {}),
                "include_owner_failure_diagnostic": True,
            }), encoding="utf-8")
            arguments = SimpleNamespace(request=str(path.resolve()))
            options = {"workspace_root": "C:\\rh-mission\\workspace",
                       "project_id": "project.rh", "mission_id": "mission.1"}
            reconstruct = Mock(side_effect=[busy, owner_data])
            with patch.object(TOOL.MissionInterface, "open", return_value=SimpleNamespace(reconstruct=reconstruct)):
                with self.assertRaises(TOOL.MissionInterfaceError):
                    TOOL._run_host_bridge(arguments, options, owner_failure_diagnostic=diagnostic)
                self.assertEqual(diagnostic["sqlite_errorcode"], sqlite3.SQLITE_BUSY)
                self.assertEqual(
                    TOOL._run_host_bridge(arguments, options, owner_failure_diagnostic=diagnostic),
                    owner_data,
                )
            self.assertEqual(diagnostic, {})
            self.assertEqual(reconstruct.call_count, 2)

        for opt_in in (None, False, True):
            with self.subTest(success_opt_in=opt_in):
                request = _bridge_request("reconstruct", {})
                if opt_in is not None:
                    request["include_owner_failure_diagnostic"] = opt_in
                code, result = self._run_bridge(request, SimpleNamespace(reconstruct=Mock(return_value=owner_data)))
                self.assertEqual(code, 0)
                self.assertEqual(result["data"], owner_data)
                self.assertNotIn("owner_failure_diagnostic", result)

    def test_host_bridge_pure_preflight_uses_semantic_owner_without_opening_workspace(self) -> None:
        from research_core.mission_operation_contract import project_model_usage
        valid = _strategy_request()
        evidence = TOOL.deep_thaw(project_model_usage(for_operation="interpret_material"))["examples"][0]["call"]["input"]
        evidence["expected_head"] = None
        invalid = _request("interpret_material", evidence)
        with tempfile.TemporaryDirectory() as temporary:
            request_path = Path(temporary) / "preflight.json"
            arguments = SimpleNamespace(request=str(request_path.resolve()))
            options = {"workspace_root": str(Path(temporary) / "absent-workspace"),
                       "project_id": "project.rh", "mission_id": "mission.1"}
            with patch.object(TOOL.MissionInterface, "open", side_effect=AssertionError("preflight opened Store")) as opened:
                request_path.write_text(json.dumps(_bridge_request("validate_semantic_request", {"request": valid})), encoding="utf-8")
                self.assertEqual(TOOL._run_host_bridge(arguments, options), {"valid": True})
                request_path.write_text(json.dumps(_bridge_request("validate_semantic_request", {"request": invalid})), encoding="utf-8")
                with self.assertRaises(TOOL.MissionOperationContractError) as rejected:
                    TOOL._run_host_bridge(arguments, options)
                self.assertEqual(rejected.exception.code, "mission_operation_request_invalid")
                self.assertIn("scientific_continuation and expected_head together", str(rejected.exception))
                source = TOOL.deep_thaw(project_model_usage(for_operation="interpret_material"))["examples"][1]["call"]["input"]
                source["capture_scopes"][0]["adopted_root_material"].update({
                    "channel": "native_output",
                    "native_lineage": {"parent_thread_id": "parent", "child_thread_id": "child", "material_kind": "output"},
                })
                legacy = _request("interpret_material", source)
                request_path.write_text(json.dumps(_bridge_request("validate_semantic_request", {"request": legacy})), encoding="utf-8")
                self.assertEqual(TOOL._run_host_bridge(arguments, options), {"valid": True})
                for action, payload in (
                    ("validate_semantic_request", {"request": legacy, "participant": True}),
                    ("execute_participant_semantic_operation", {"request": legacy, "binding": {
                        "participant_id": "p", "execution_id": "e", "native_thread_id": "t"}}),
                ):
                    with self.subTest(action=action):
                        request_path.write_text(json.dumps(_bridge_request(action, payload)), encoding="utf-8")
                        with self.assertRaises(TOOL.MissionOperationContractError) as invalid_shape:
                            TOOL._run_host_bridge(arguments, options)
                        self.assertEqual(invalid_shape.exception.location, "$.input.capture_scopes[0].adopted_root_material.native_lineage")
                        self.assertIn("captured_material_id", invalid_shape.exception.message)
                opened.assert_not_called()

    def test_host_bridge_stage_timings_are_private_and_leave_semantic_data_unchanged(self) -> None:
        owner_data = {"preserved": "exact scientific result"}
        closed_keys = {"schema_version", "tool_id", "status", "verb", "summary", "data", "warnings", "errors"}
        for opt_in in (None, False, True):
            for failed in (False, True):
                with self.subTest(opt_in=opt_in, failed=failed):
                    request = _bridge_request("reconstruct", {})
                    if opt_in is not None:
                        request["include_owner_stage_timings"] = opt_in
                    error = TOOL.MissionInterfaceError("fixture_owner_failure", "Owner failure unchanged.")
                    reconstruct = Mock(side_effect=error if failed else None, return_value=owner_data)
                    with patch.object(TOOL, "capture_operation_timing", wraps=TOOL.capture_operation_timing) as capture:
                        code, result = self._run_bridge(request, SimpleNamespace(reconstruct=reconstruct))
                    self.assertEqual(code, 1 if failed else 0)
                    self.assertEqual(result["status"], "error" if failed else "ok")
                    self.assertEqual(capture.call_count, int(opt_in is True))
                    self.assertEqual(set(result), closed_keys | ({"owner_stage_timings"} if opt_in else set()))
                    self.assertNotIn("owner_stage_timings", result["data"])
                    if opt_in:
                        stage = result["owner_stage_timings"]["bridge_dispatch"]
                        self.assertEqual(set(stage), {"calls", "failed_calls", "wall_inclusive_seconds", "cpu_inclusive_seconds"})
                        self.assertEqual(stage["calls"], 1)
                        self.assertEqual(stage["failed_calls"], int(failed))
                    if failed:
                        self.assertEqual(result["errors"][0]["code"], "fixture_owner_failure")
                    else:
                        self.assertEqual(result["data"], owner_data)

        for invalid in (None, 0, 1, "true", {}, []):
            with self.subTest(invalid=invalid), patch.object(TOOL.MissionInterface, "open") as opened:
                request = {**_bridge_request("reconstruct", {}), "include_owner_stage_timings": invalid}
                with self.assertRaises(TOOL.MissionInterfaceError) as rejected:
                    TOOL._parse_host_bridge_request(request, project_id="project.rh", mission_id="mission.1")
                self.assertEqual(rejected.exception.code, "mission_host_bridge_request_invalid")
                opened.assert_not_called()

    def test_host_bridge_rejects_shape_identity_and_epoch_mismatches(self) -> None:
        epoch, epoch_handle = _epoch_projection()
        facade = SimpleNamespace(
            current_epoch=lambda: epoch,
            execute_semantic_operation=lambda _request, *, executive_epoch_id: {},
        )
        valid_payload = {
            "request": _request("orient", {}),
            "binding": {
                "rootThreadId": "thread.root",
                "executiveEpochId": epoch_handle,
            },
        }
        mismatched_root_payload = json.loads(json.dumps(valid_payload))
        mismatched_root_payload["binding"]["rootThreadId"] = "thread.other"
        mismatched_root = _bridge_request(
            "execute_semantic_operation", mismatched_root_payload
        )
        exit_code, result = self._run_bridge(mismatched_root, facade)
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            result["errors"][0]["code"], "mission_host_bridge_binding_mismatch"
        )

        mismatched_epoch_payload = json.loads(json.dumps(valid_payload))
        mismatched_epoch_payload["binding"]["executiveEpochId"] = "epoch.other"
        mismatched_epoch = _bridge_request(
            "execute_semantic_operation", mismatched_epoch_payload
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

        missing_epoch_payload = json.loads(json.dumps(valid_payload))
        missing_epoch_payload["binding"].pop("executiveEpochId")
        missing_epoch = _bridge_request(
            "execute_semantic_operation", missing_epoch_payload
        )
        exit_code, result = self._run_bridge(missing_epoch, facade)
        self.assertEqual(exit_code, 1)
        self.assertEqual(
            result["errors"][0]["code"], "mission_host_bridge_request_invalid"
        )

        obsolete_role_payload = json.loads(json.dumps(valid_payload))
        obsolete_role_payload["binding"]["role"] = "predecessor"
        obsolete_role = _bridge_request(
            "execute_semantic_operation", obsolete_role_payload
        )
        exit_code, result = self._run_bridge(obsolete_role, facade)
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

        obsolete_reconstruct_role = _bridge_request(
            "reconstruct",
            {
                "role": "host",
            },
        )
        exit_code, result = self._run_bridge(obsolete_reconstruct_role, facade)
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
        }

        def reject_owner(
            _observation: object, *, executive_epoch_id: str
        ) -> dict[str, object]:
            self.assertEqual(executive_epoch_id, epoch_handle)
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

    def test_host_bridge_distinguishes_confirmed_shared_capture_integrity_loss(
        self,
    ) -> None:
        epoch, epoch_handle = _epoch_projection()
        observation = {
            "observationId": "observation.shared-integrity",
            "materialKind": "output",
            "content": "Exact observed material.",
            "rootThreadId": "thread.root",
            "parentThreadId": "thread.root",
            "childThreadId": "thread.child.shared-integrity",
        }
        request = _bridge_request(
            "capture_native_material_observation",
            {
                "observation": observation,
                "binding": {
                    "rootThreadId": "thread.root",
                    "executiveEpochId": epoch_handle,
                },
            },
        )

        for failure in (
            TOOL.WorkspaceIntegrityError("shared Store integrity changed"),
            TOOL.IntegrityFreeze("blob_conflict", "shared CAS bytes conflict"),
        ):
            with self.subTest(failure=type(failure).__name__):
                def reject_integrity(
                    _observation: object,
                    *,
                    executive_epoch_id: str,
                    captured_failure: Exception = failure,
                ) -> dict[str, object]:
                    self.assertEqual(executive_epoch_id, epoch_handle)
                    raise captured_failure

                facade = SimpleNamespace(
                    current_epoch=lambda: epoch,
                    capture_native_material_observation=reject_integrity,
                )
                exit_code, result = self._run_bridge(request, facade)
                self.assertEqual(exit_code, 1)
                self.assertEqual(
                    result["errors"][0]["code"],
                    "mission_shared_integrity_failure",
                )

    def test_host_bridge_dispatches_callable_without_capability_self_description(
        self,
    ) -> None:
        request = _bridge_request(
            "reconstruct",
            {},
        )
        self.assertFalse(hasattr(TOOL.MissionInterface, "capabilities"))
        exit_code, result = self._run_bridge(
            request,
            SimpleNamespace(reconstruct=lambda: {"state": "reconstructed"}),
        )
        self.assertEqual(exit_code, 0, result)
        self.assertEqual(result["data"], {"state": "reconstructed"})

    def test_host_bridge_reconstructs_exact_selected_readback_handles(self) -> None:
        handles = [
            "strategy:strategy.rh.mission-wide.6@1",
            "capture-artifact:capture.output.1:0",
        ]
        observed: list[list[str]] = []

        def reconstruct(*, selected_readback_handles: list[str]) -> dict[str, object]:
            observed.append(selected_readback_handles)
            return {"selected_readback": selected_readback_handles}

        exit_code, result = self._run_bridge(
            _bridge_request(
                "reconstruct",
                {"selected_readback_handles": handles},
            ),
            SimpleNamespace(reconstruct=reconstruct),
        )
        self.assertEqual(exit_code, 0, result)
        self.assertEqual(observed, [handles])
        self.assertEqual(result["data"]["selected_readback"], handles)

    def test_private_root_query_context_is_forwarded_separately_and_rejected_closed(self) -> None:
        epoch, epoch_id = _epoch_projection()
        key = "ab" * 32
        calls = []
        def execute(request, **options):
            calls.append((request, options))
            return _orientation_result()
        facade = SimpleNamespace(current_epoch=lambda: epoch, execute_semantic_operation=execute)
        payload = {"request": _request("orient", {}), "binding": {"rootThreadId": "thread.root", "executiveEpochId": epoch_id}, "root_query_context": {"cursor_mac_key": key}}
        exit_code, result = self._run_bridge(_bridge_request("execute_semantic_operation", payload), facade)
        self.assertEqual(exit_code, 0, result)
        self.assertEqual(calls, [(payload["request"], {"executive_epoch_id": epoch_id, "root_query_context": {"cursor_mac_key": key}})])
        self.assertNotIn(key, json.dumps(result))
        self.assertNotIn("root_query_context", payload["request"])
        for context in ({"cursor_mac_key": key, "root_thread_id": "other"}, {"cursor_mac_key": "not-a-key"}, {"signing_key": key}):
            with self.subTest(context_keys=tuple(context)):
                exit_code, rejected = self._run_bridge(_bridge_request("execute_semantic_operation", {**payload, "root_query_context": context}), facade)
                self.assertEqual(exit_code, 1)
                self.assertEqual(rejected["errors"][0]["code"], "mission_host_bridge_request_invalid")
                self.assertNotIn(key, json.dumps(rejected))
        self.assertEqual(len(calls), 1)
        model_injection = {**payload, "request": _request("orient", {"root_query_context": {"cursor_mac_key": key}})}
        exit_code, rejected = self._run_bridge(_bridge_request("execute_semantic_operation", model_injection), facade)
        self.assertEqual(exit_code, 1)
        self.assertNotIn(key, json.dumps(rejected))
        self.assertEqual(len(calls), 1)

    def test_host_snapshot_canonical_source_is_read_only_private_open_dependency(self) -> None:
        calls = []
        source = {"repo_root": str(REPO_ROOT.parent / ("b" * 40)), "release_sha": "b" * 40}
        snapshot = {
            "schema_version": "mathematical_research.mission_host_snapshot.v4",
            "authorization_cut": {
                "project_commit": 7,
                "current_root_digest": "a" * 64,
                "transition_head_digest": "b" * 64,
                "canonical_authority_digest": "c" * 64,
            },
            "current_state": {"private": "unchanged"},
            "executive_orientation": _orientation_result()["result"]["orientation"],
        }
        facade = SimpleNamespace(host_snapshot=lambda: calls.append("snapshot") or snapshot)
        with patch.object(TOOL, "load_canonical_snapshot") as loaded, patch.object(TOOL.MissionInterface, "open", return_value=facade) as opened:
            result = TOOL._dispatch_host_bridge_attempt(workspace_root="C:\\rh-mission\\workspace", project_id="project.rh", mission_id="mission.1", action="host_snapshot", payload={"canonical_source": source})
        self.assertEqual(result, snapshot)
        loaded.assert_not_called()
        opened.assert_called_once_with("C:\\rh-mission\\workspace", "project.rh", "mission.1", canonical_repo_root=source["repo_root"])
        self.assertEqual(calls, ["snapshot"])
        for invalid in (
            {"repo_root": "relative", "release_sha": "b" * 40},
            {**source, "effect": "write"},
            {**source, "source_commit": "a" * 40},
            {**source, "authority_vector": {}},
            {**source, "state_path": "research_state.json"},
            {**source, "release_sha": "main"},
            {**source, "release_sha": "c" * 40},
            {"repo_root": source["repo_root"], "source_commit": "b" * 40},
        ):
            with patch.object(TOOL, "load_canonical_snapshot") as not_loaded:
                exit_code, rejected = self._run_bridge(_bridge_request("host_snapshot", {"canonical_source": invalid}), facade)
                self.assertEqual(exit_code, 1)
                self.assertEqual(rejected["errors"][0]["code"], "mission_host_bridge_request_invalid")
                not_loaded.assert_not_called()
        exit_code, rejected = self._run_bridge(_bridge_request("reconstruct", {"canonical_source": source}), facade)
        self.assertEqual(exit_code, 1)
        self.assertEqual(calls, ["snapshot"])

    def test_private_mission_observation_dispatches_without_executive_or_writer_authority(self) -> None:
        key = "d7" * 32
        source = {
            "repo_root": str((REPO_ROOT.parent / ("b" * 40)).resolve()),
            "release_sha": "b" * 40,
        }
        binding = {
            "project_id": "project.rh", "mission_id": "mission.1",
            "root_identity": "synthetic-observation-root", "project_commit": 7,
            "root_digest": "a" * 64, "transition_head_digest": "b" * 64,
            "canonical_authority_digest": "c" * 64,
        }
        requests = (
            ({"operation": "current_decision"}, {"operation": "current_decision"}),
            ({"operation": "decision_history", "collection": "strategies"},
             {"operation": "decision_history", "collection": "strategies", "page_size": 25}),
            ({"operation": "exact_record", "handle": "evidence:fixture@1", "source_binding": binding},
             {"operation": "exact_record", "handle": "evidence:fixture@1", "source_binding": binding,
              "offset_bytes": 0, "max_bytes": 65536}),
        )
        forbidden = Mock(side_effect=AssertionError("observation acquired executive/writer authority"))
        for request, normalized in requests:
            with self.subTest(operation=request["operation"]):
                # This adapter fixture proves transport only. Core tests own the
                # semantic content and same-cut source/revision assertions.
                owner_result = {
                    "schema_version": "mathematical_research.mission_observation.v1",
                    "operation": request["operation"], "source_binding": binding,
                    "state": "empty", "reason": None, "completeness": "exhausted",
                    "items": [], "next_cursor": None, "coverage": None,
                }
                observed = Mock(return_value=owner_result)
                facade = SimpleNamespace(
                    observe_mission=observed, current_epoch=forbidden,
                    _direct_epoch_authority=forbidden, _writer_lease=forbidden,
                    execute_semantic_operation=forbidden,
                )
                payload = {"request": request, "cursor_mac_key": key, "canonical_source": source}
                action, parsed = TOOL._parse_host_bridge_request(
                    _bridge_request("observe_mission", payload),
                    project_id="project.rh", mission_id="mission.1",
                )
                with patch.object(TOOL, "load_canonical_snapshot") as loaded, patch.object(
                    TOOL.MissionInterface, "open", return_value=facade,
                ) as opened, patch.object(
                    TOOL, "_validate_current_epoch_causality", side_effect=forbidden,
                ):
                    result = TOOL._dispatch_host_bridge_attempt(
                        workspace_root="C:\\rh-mission\\workspace", project_id="project.rh",
                        mission_id="mission.1", action=action, payload=parsed,
                    )
                opened.assert_called_once_with(
                    "C:\\rh-mission\\workspace", "project.rh", "mission.1",
                    canonical_repo_root=source["repo_root"],
                )
                loaded.assert_not_called()
                observed.assert_called_once_with(normalized, cursor_mac_key=key)
                self.assertEqual(result, owner_result)
                self.assertNotIn(key, json.dumps(result))
                self.assertNotIn("canonical_source", result)
                self.assertNotIn("cursor_mac_key", parsed["request"])

        # Preserve the private response-file route, including a present empty
        # observation result; no JSON/key is written to ordinary stdout.
        observed = Mock(return_value=owner_result)
        exit_code, transported = self._run_bridge(
            _bridge_request("observe_mission", {"request": request, "cursor_mac_key": key}),
            SimpleNamespace(observe_mission=observed, current_epoch=forbidden, _writer_lease=forbidden),
        )
        self.assertEqual(exit_code, 0, transported)
        self.assertEqual(transported["data"], owner_result)
        observed.assert_called_once_with(normalized, cursor_mac_key=key)
        self.assertNotIn(key, json.dumps(transported))
        forbidden.assert_not_called()

    def test_private_sealed_fixture_source_selects_only_the_sealed_operator_reader(self) -> None:
        source = {"repo_root": str((REPO_ROOT.parent / ("b" * 40)).resolve()), "release_sha": "b" * 40}
        key = "d7" * 32
        for action, extra in (
            ("host_snapshot", {}),
            ("observe_mission", {"request": {"operation": "current_decision"}, "cursor_mac_key": key}),
        ):
            with self.subTest(action=action):
                result = {"fixture": "exact retained read"}
                method = Mock(return_value=result)
                facade = SimpleNamespace(**{action: method})
                payload = {**extra, "canonical_source": source, "read_source": "sealed_fixture"}
                parsed_action, parsed = TOOL._parse_host_bridge_request(
                    _bridge_request(action, payload), project_id="project.rh", mission_id="mission.1",
                )
                with patch.object(TOOL.MissionInterface, "open_sealed_read_only", return_value=facade) as sealed, \
                     patch.object(TOOL.MissionInterface, "open", side_effect=AssertionError("sealed fixture entered live Store opening")), \
                     patch.object(TOOL.MissionInterface, "open_read_setup", side_effect=AssertionError("sealed fixture entered WAL setup")), \
                     patch.object(TOOL, "_validate_current_epoch_causality", side_effect=AssertionError("sealed fixture borrowed an Epoch")):
                    actual = TOOL._dispatch_host_bridge_attempt(
                        workspace_root="/exact/protected/fixture", project_id="project.rh", mission_id="mission.1",
                        action=parsed_action, payload=parsed,
                    )
                sealed.assert_called_once_with("/exact/protected/fixture", "project.rh", "mission.1",
                                               canonical_repo_root=source["repo_root"])
                self.assertEqual(actual, result)
                self.assertNotIn("read_source", json.dumps(actual))
                if action == "observe_mission":
                    method.assert_called_once_with({"operation": "current_decision"}, cursor_mac_key=key)
                else:
                    method.assert_called_once_with()

        invalid = [
            ("host_snapshot", {"read_source": "sealed_fixture"}),
            ("host_snapshot", {"canonical_source": source, "read_source": "live"}),
            ("host_snapshot", {"canonical_source": source, "read_source": None}),
            ("host_snapshot", {"canonical_source": source, "read_source": {"path": "/unselected"}}),
            ("reconstruct", {"canonical_source": source, "read_source": "sealed_fixture"}),
            ("observe_mission", {"canonical_source": source, "cursor_mac_key": key,
                "request": {"operation": "current_decision", "read_source": "sealed_fixture"}}),
            ("execute_semantic_operation", {"request": _request("orient", {}),
                "binding": {"rootThreadId": "root", "executiveEpochId": "epoch"}, "read_source": "sealed_fixture"}),
        ]
        for action, payload in invalid:
            with self.subTest(action=action, payload=payload), self.assertRaises(TOOL.MissionInterfaceError) as raised:
                TOOL._parse_host_bridge_request(_bridge_request(action, payload),
                    project_id="project.rh", mission_id="mission.1")
            self.assertEqual(raised.exception.code, "mission_host_bridge_request_invalid")

    def test_sealed_mission_constructor_preserves_canonical_authority_and_store_reader(self) -> None:
        from systems.mathematical_research.packages.research_core.tests import test_mission_interface_direct as fixtures
        from research_core.research_model import deep_thaw

        fixture = fixtures.DirectMissionInterfaceTests()
        fixture.setUpClass()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        selected_root = (Path(fixture.temporary.name) / "releases" / ("b" * 40)).resolve()
        canonical_file = selected_root / "systems/mathematical_research/projects/riemann_hypothesis/research_state.json"
        canonical_file.parent.mkdir(parents=True)
        canonical_file.write_bytes(fixture.canonical.authorized_path.read_bytes())
        before = deep_thaw(fixture.store.read_metadata())
        # NativeStoreColdOpenTests owns real protected DELETE/sidecar/takeover
        # qualification. This test isolates the new facade seam and exercises
        # real Mission/canonical reads against the existing small Store fixture.
        with patch.object(TOOL.WorkspaceStore, "open_sealed_read_only", return_value=fixture.store) as sealed, \
             patch.object(TOOL.WorkspaceStore, "open", side_effect=AssertionError("sealed constructor opened a live Store")):
            interface = TOOL.MissionInterface.open_sealed_read_only(
                fixture.store.paths.root, "project.rh", "mission.1", canonical_repo_root=selected_root,
            )
        self.assertEqual(sealed.call_count, 1)
        self.assertEqual(sealed.call_args.args[0], fixture.store.paths)
        self.assertEqual(sealed.call_args.kwargs["expected_project_id"], "project.rh")
        self.assertIs(interface._store, fixture.store)
        self.assertEqual(interface._canonical_repo_root, selected_root)
        self.assertEqual(interface._cas.paths, fixture.store.paths)
        snapshot = deep_thaw(interface.host_snapshot())
        self.assertEqual(snapshot["current_state"]["canonical_authority"]["source_commit"], "a" * 40)
        observed = interface.observe_mission({"operation": "current_decision"}, cursor_mac_key="d7" * 32)
        self.assertEqual(observed["state"], "present")
        self.assertEqual(observed["source_binding"]["canonical_authority_digest"], before["canonical_authority_digest"])
        canonical_file.write_bytes(canonical_file.read_bytes() + b"\n")
        with self.assertRaises(TOOL.WorkspaceIntegrityError):
            interface.host_snapshot()
        self.assertEqual(deep_thaw(fixture.store.read_metadata()), before)

    def test_private_mission_observation_rejects_invalid_input_before_workspace_open(self) -> None:
        key = "d7" * 32
        source = {
            "repo_root": str((REPO_ROOT.parent / ("b" * 40)).resolve()),
            "release_sha": "b" * 40,
        }
        payload = {"request": {"operation": "current_decision"}, "cursor_mac_key": key}
        invalid_payloads = (
            {"request": payload["request"]},
            {**payload, "cursor_mac_key": "invalid-private-key"},
            {**payload, "cursor_mac_key": "D7" * 32},
            {**payload, "cursor_mac_key": None},
            {**payload, "binding": {"executiveEpochId": "epoch.1", "rootThreadId": "thread.root"}},
            {**payload, "request": {"operation": "record_strategy", "private_input": key}},
            {**payload, "request": {"operation": "current_decision", "cursor_mac_key": key}},
            {**payload, "request": {"operation": "decision_history", "collection": "strategies", "page_size": 51}},
            {**payload, "request": {"operation": "decision_history", "collection": "strategies", "cursor": "unbound"}},
            {**payload, "request": {"operation": "exact_record", "handle": "evidence:fixture@1"}},
            {**payload, "request": {"operation": "current_decision", "source_binding": {"root_identity": key}}},
            {**payload, "canonical_source": {**source, "repo_root": "relative"}},
            {**payload, "canonical_source": {**source, "release_sha": "main"}},
            {**payload, "canonical_source": {**source, "release_sha": "c" * 40}},
            {**payload, "canonical_source": {**source, "source_commit": "a" * 40}},
            {**payload, "canonical_source": {**source, "state_path": "research_state.json"}},
        )
        with tempfile.TemporaryDirectory() as temporary:
            request_path = Path(temporary) / "request.json"
            for index, invalid in enumerate(invalid_payloads):
                with self.subTest(case=index):
                    response_path = Path(temporary) / f"response-{index}.json"
                    request_path.write_text(
                        json.dumps(_bridge_request("observe_mission", invalid)), encoding="utf-8",
                    )
                    stream = io.StringIO()
                    with patch.object(TOOL.MissionInterface, "open") as opened, patch.object(
                        TOOL, "load_canonical_snapshot",
                    ) as loaded, redirect_stdout(stream):
                        exit_code = TOOL.main([
                            "host-bridge", "--workspace-root", "C:\\rh-mission\\workspace",
                            "--project-id", "project.rh", "--mission-id", "mission.1",
                            "--request", str(request_path.resolve()), "--response", str(response_path.resolve()),
                            "--format", "json",
                        ])
                    self.assertEqual(exit_code, 1)
                    opened.assert_not_called()
                    loaded.assert_not_called()
                    self.assertEqual(stream.getvalue(), "")
                    rejected = json.loads(response_path.read_text(encoding="utf-8"))
                    self.assertEqual(rejected["errors"][0]["code"], "mission_host_bridge_request_invalid")
                    self.assertNotIn(key, json.dumps(rejected))
                    self.assertNotIn("invalid-private-key", json.dumps(rejected))

    def test_root_cursor_survives_two_real_bridge_subprocesses_and_capture_write(self) -> None:
        import test_mission_interface_direct as fixtures
        from research_core.mission_operation_contract import validate_semantic_result, validate_mission_host_snapshot
        from research_core.research_model import deep_thaw
        fixture = fixtures.DirectMissionInterfaceTests()
        fixture.setUpClass()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        epoch_id = fixture._authorize()
        fixture._bind(epoch_id)
        key = "bc" * 32
        binding = {"rootThreadId": fixture.goal_thread_id, "executiveEpochId": epoch_id}
        def run(action, payload):
            with tempfile.TemporaryDirectory() as temporary:
                request = Path(temporary) / "request.json"
                response = Path(temporary) / "response.json"
                request.write_text(json.dumps(_bridge_request(action, payload)), encoding="utf-8")
                before = deep_thaw(fixture.store.read_metadata())
                executed = self._run("host-bridge", "--workspace-root", str(fixture.store.paths.root), "--project-id", "project.rh", "--mission-id", "mission.1", "--request", str(request), "--response", str(response), "--format", "json")
                self.assertEqual(executed.returncode, 0, executed.stderr)
                self.assertEqual(executed.stdout, "")
                value = json.loads(response.read_text(encoding="utf-8"))
                self.assertNotIn(key, json.dumps(value) + executed.stderr)
                self.assertEqual(before, deep_thaw(fixture.store.read_metadata()))
                return value["data"]
        query = {"mode": "inventory", "purpose": "Select exact current owners.", "page_size": 1}
        first = run("execute_semantic_operation", {"request": _request("retrieve", query), "binding": binding, "root_query_context": {"cursor_mac_key": key}})
        validate_semantic_result("retrieve", first)
        self.assertIsNotNone(first["result"]["next_cursor"])
        fixture._capture_pending_material(epoch_id)
        second = run("execute_semantic_operation", {"request": _request("retrieve", {**query, "cursor": first["result"]["next_cursor"]}), "binding": binding, "root_query_context": {"cursor_mac_key": key}})
        validate_semantic_result("retrieve", second)
        self.assertNotEqual(first["result"]["items"][0]["id"], second["result"]["items"][0]["id"])
        selected_sha = "b" * 40
        selected_root = (Path(fixture.temporary.name) / "releases" / selected_sha).resolve()
        selected_bytes = selected_root / "systems/mathematical_research/projects/riemann_hypothesis/research_state.json"
        selected_bytes.parent.mkdir(parents=True)
        selected_bytes.write_bytes(fixture.canonical.authorized_path.read_bytes())
        snapshot = run("host_snapshot", {"canonical_source": {"repo_root": str(selected_root), "release_sha": selected_sha}})
        validate_mission_host_snapshot(snapshot)
        self.assertEqual(
            snapshot["current_state"]["schema_version"],
            "mathematical_research.mission_host_current_state.v2",
        )
        self.assertEqual(
            snapshot["current_state"]["latest_executive_epoch"],
            deep_thaw(fixture.interface.reconstruct())["latest_executive_epoch"],
        )
        self.assertEqual(snapshot["executive_orientation"], deep_thaw(fixture.interface.executive_orientation()))
        self.assertEqual(snapshot["current_state"]["canonical_authority"]["source_commit"], "a" * 40)
        self.assertNotIn("reconstruction", snapshot)
        self.assertNotIn("host_recovery_facts", snapshot)

    def test_host_bridge_requires_the_mapped_owner_method_to_be_callable(self) -> None:
        request = _bridge_request("reconstruct", {})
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


class OwnerContentStorageMaintenanceAdapterTests(unittest.TestCase):
    """Private adapter checks with a fake Store; no database conversion."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.release = "a" * 40
        self.request = {
            "schema_version": "mathematical_research.owner_content_storage_maintenance_request.v1",
            "project_id": TOOL.DOT6_PROJECT_ID, "mission_id": TOOL.DOT6_MISSION_ID,
            "workspace_root": str(self.root), "target_release_sha": self.release,
            "expected_project_commit": 7, "expected_root_digest": "b" * 64,
            "expected_canonical_authority_digest": "c" * 64, "compact": True,
        }
        self.report = {"phase": "complete", "converted_rows": 9, "committed_batches": 1}
        self.store = Mock()
        self.store.read_metadata.return_value = {"current_writer_epoch": None}
        self.store.maintain_owner_content_storage.return_value.to_mapping.return_value = self.report
        self.constructor = self.enterContext(patch.object(TOOL, "WorkspaceStore", return_value=self.store))
        self.enterContext(patch.object(TOOL, "_read_request", side_effect=lambda _: dict(self.request)))
        self.enterContext(patch.object(TOOL, "_read_owner_release_commit", return_value=self.release))
        self.enterContext(patch.object(TOOL.MissionInterface, "open", side_effect=AssertionError("must not open the Mission")))
        self.principal = object()
        self.attest = self.enterContext(patch.object(TOOL, "attest_current_principal", return_value=self.principal))

    def invoke(self):
        output, error = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            exit_code = TOOL.main([
                "owner-maintain-owner-content-storage", "--request", str(self.root / "private-request.json"),
                "--workspace-root", str(self.root), "--project-id", TOOL.DOT6_PROJECT_ID,
                "--mission-id", TOOL.DOT6_MISSION_ID, "--format", "json",
            ])
        self.assertEqual(error.getvalue(), "")
        return exit_code, json.loads(output.getvalue())

    def test_exact_selected_owner_forwards_only_store_maintenance_arguments(self):
        exit_code, result = self.invoke()
        self.assertEqual((exit_code, result["status"], result["data"]), (0, "ok", self.report))
        self.constructor.assert_called_once()
        self.assertEqual(self.constructor.call_args.args[1], TOOL.DOT6_PROJECT_ID)
        self.store.maintain_owner_content_storage.assert_called_once_with(
            expected_project_commit=7, expected_root_digest="b" * 64,
            expected_canonical_authority_digest="c" * 64, compact=True, retained_writer_lease=None,
        )
        self.attest.assert_not_called()
        self.store.reissue_writer_lease.assert_not_called()
        self.assertNotIn("owner-maintain-owner-content-storage", TOOL._HOST_BRIDGE_ACTIONS)
        self.assertNotIn("owner-maintain-owner-content-storage", [item["verb"] for item in TOOL._CLI_PROJECTION["verbs"]])

    def test_stopped_owner_reissues_only_same_principal_retained_writer(self):
        self.store.read_metadata.return_value = {"current_writer_epoch": 197}
        lease = self.store.reissue_writer_lease.return_value
        exit_code, result = self.invoke()
        self.assertEqual((exit_code, result["status"]), (0, "ok"))
        self.attest.assert_called_once_with()
        self.store.reissue_writer_lease.assert_called_once_with(self.principal)
        self.store.maintain_owner_content_storage.assert_called_once_with(
            expected_project_commit=7, expected_root_digest="b" * 64,
            expected_canonical_authority_digest="c" * 64, compact=True, retained_writer_lease=lease,
        )
        self.store.claim_writer.assert_not_called()
        self.store.release_writer.assert_not_called()

    def test_changed_selected_release_or_nonclosed_request_never_constructs_store(self):
        for field, value in (("target_release_sha", "d" * 40), ("expected_project_commit", True),
                             ("expected_root_digest", "B" * 64), ("compact", "true"), ("unowned", 1)):
            with self.subTest(field=field):
                original = dict(self.request)
                self.request[field] = value
                exit_code, result = self.invoke()
                self.assertEqual((exit_code, result["status"]), (2, "error"))
                self.constructor.assert_not_called()
                self.request = original

    def test_partial_failure_preserves_safe_progress_and_never_prints_original_exception(self):
        from research_core.workspace_store import OwnerContentStorageMaintenanceReport

        report = OwnerContentStorageMaintenanceReport(
            project_id=TOOL.DOT6_PROJECT_ID, root_identity="d" * 64, project_commit=7,
            root_digest="b" * 64, canonical_authority_digest="c" * 64,
            phase="conversion", converted_rows=256, committed_batches=1,
            database_bytes_before=1048576, database_bytes_after=1048576,
        )
        failure = TOOL.OwnerContentStorageMaintenanceError(
            report=report, cause=RuntimeError("PRIVATE SQLite node body must never appear"),
        )
        self.store.maintain_owner_content_storage.side_effect = failure
        exit_code, result = self.invoke()
        self.assertEqual((exit_code, result["status"]), (1, "error"))
        self.assertEqual(result["data"]["converted_rows"], 256)
        self.assertEqual(result["data"]["committed_batches"], 1)
        self.assertEqual(result["errors"][0]["code"], failure.code)
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.store.maintain_owner_content_storage.assert_called_once()


if __name__ == "__main__":
    unittest.main()
