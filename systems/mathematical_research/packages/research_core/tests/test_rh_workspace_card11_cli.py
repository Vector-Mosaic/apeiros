from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parents[5]
SCRIPT = REPO_ROOT / "scripts/tools/rh_workspace_card11.py"
SPEC = importlib.util.spec_from_file_location("rh_workspace_card11_tool", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
TOOL = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = TOOL
SPEC.loader.exec_module(TOOL)


class RhWorkspaceCard11CliTests(unittest.TestCase):
    def _run(self, *args: str, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=REPO_ROOT,
            input=input_text,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_safe_no_arg_and_json_usage_expose_no_live_activation(self) -> None:
        no_arg = self._run()
        self.assertEqual(no_arg.returncode, 0, no_arg.stderr)
        self.assertIn("verbs: usage, preview, inspect, qualify", no_arg.stdout)

        usage = self._run("--format", "json", "usage")
        self.assertEqual(usage.returncode, 0, usage.stderr)
        payload = json.loads(usage.stdout)
        self.assertEqual(payload["tool_id"], TOOL.TOOL_ID)
        self.assertEqual(
            [item["name"] for item in payload["verbs"]],
            ["usage", "preview", "inspect", "qualify"],
        )
        self.assertFalse(payload["restrictions"]["live_activate_verb"])
        self.assertFalse(payload["restrictions"]["live_root_selector"])
        self.assertEqual(payload["restrictions"]["retry_policy"], "none")
        self.assertFalse(payload["proof_boundary"]["may_change_proof_state"])
        self.assertEqual(len(payload["docs"]), 2)
        self.assertTrue(payload["errors"])
        self.assertIn(
            "Workstation Approval Broker local artifact root",
            payload["side_effects"]["writes_paths"],
        )

        catalog = json.loads(
            (REPO_ROOT / "scripts/tool_catalog.manifest.json").read_text(encoding="utf-8")
        )
        entry = next(item for item in catalog["tools"] if item["id"] == TOOL.TOOL_ID)
        interface = entry["agent_interface"]
        self.assertNotIn("qualify", interface["canonical_verbs"])
        self.assertEqual(
            interface["domain_command_families"]["disposable_qualification"],
            ["qualify"],
        )

    def test_source_commit_candidate_is_only_routed_to_math_owner(self) -> None:
        commit = "a" * 40
        outputs = iter([str(REPO_ROOT), commit])
        with patch.object(TOOL, "_git_output", side_effect=lambda *_args: next(outputs)):
            self.assertEqual(TOOL._source_commit_candidate(REPO_ROOT), commit)

        outputs = iter([str(REPO_ROOT), "not-a-commit"])
        with patch.object(TOOL, "_git_output", side_effect=lambda *_args: next(outputs)):
            with self.assertRaisesRegex(TOOL.Card11OperatorError, "exact Git commit"):
                TOOL._source_commit_candidate(REPO_ROOT)

        with tempfile.TemporaryDirectory() as other_checkout:
            with self.assertRaisesRegex(
                TOOL.Card11OperatorError, "exact checkout containing this operator"
            ):
                TOOL._source_commit_candidate(Path(other_checkout))

    def test_json_invalid_invocation_uses_tool_result_envelope(self) -> None:
        result = self._run("--format", "json", "preview")
        self.assertEqual(result.returncode, 2, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["schema_version"], "tool_result.v1")
        self.assertEqual(payload["status"], "error")
        self.assertEqual(payload["errors"][0]["code"], "invalid_invocation")
        self.assertEqual(payload["data"]["mathematical_effect"], "none")

    def test_inspect_is_read_only_and_fixed_beneath_disposable_base(self) -> None:
        source_commit = "b" * 40
        snapshot = {
            "snapshot_sha256": "c" * 64,
            "project_id": "project.rh",
            "source_commit": source_commit,
        }
        request = json.dumps(
            {
                "schema_version": "mathematical_research.card11_inspection_request.v1",
                "source_commit": source_commit,
                "project_id": "project.rh",
                "canonical_authority": {"v": 1},
            }
        )
        with tempfile.TemporaryDirectory() as temporary:
            expected_root = Path(temporary) / "fixed-card11-root"
            paths = SimpleNamespace(workspace=SimpleNamespace(root=expected_root))
            with patch.object(TOOL.sys, "stdin", io.StringIO(request)), patch.object(
                TOOL, "_source_commit_candidate", return_value=source_commit
            ), patch.object(
                TOOL, "resolve_disposable_card11_workspace_paths", return_value=paths
            ), patch.object(
                TOOL, "inspect_card11_snapshot", return_value=snapshot
            ) as inspect:
                data = TOOL._run_inspect(
                    repo_root=REPO_ROOT,
                    disposable_base=Path(temporary),
                    request_stdin=True,
                )
            inspect.assert_called_once_with(
                workspace_root=expected_root,
                project_id="project.rh",
                canonical_authority={"v": 1},
            )
        self.assertEqual(data["snapshot"], snapshot)
        self.assertEqual(data["mathematical_effect"], "none")

    def test_inspect_rejects_persisted_snapshot_from_another_commit(self) -> None:
        source_commit = "b" * 40
        request = json.dumps(
            {
                "schema_version": "mathematical_research.card11_inspection_request.v1",
                "source_commit": source_commit,
                "project_id": "project.rh",
                "canonical_authority": {"v": 1},
            }
        )
        with tempfile.TemporaryDirectory() as temporary:
            paths = SimpleNamespace(
                workspace=SimpleNamespace(root=Path(temporary) / "fixed-card11-root")
            )
            mismatched = {
                "snapshot_sha256": "c" * 64,
                "project_id": "project.rh",
                "source_commit": "d" * 40,
            }
            with patch.object(TOOL.sys, "stdin", io.StringIO(request)), patch.object(
                TOOL, "_source_commit_candidate", return_value=source_commit
            ), patch.object(
                TOOL, "resolve_disposable_card11_workspace_paths", return_value=paths
            ), patch.object(
                TOOL, "inspect_card11_snapshot", return_value=mismatched
            ):
                with self.assertRaisesRegex(
                    TOOL.Card11OperatorError, "different source commit"
                ):
                    TOOL._run_inspect(
                        repo_root=REPO_ROOT,
                        disposable_base=Path(temporary),
                        request_stdin=True,
                    )

    def test_local_human_approval_is_exactly_subject_bound(self) -> None:
        review_packet = {
            "schema_version": "mathematical_research.card11_pre_activation_packet.v1",
            "requested_action": {"operator_command": "qualify"},
            "mathematical_effect": "none",
        }
        packet_sha256 = TOOL.hashlib.sha256(
            TOOL._canonical_bytes(review_packet)
        ).hexdigest()
        subject = TOOL.ApprovalPacketSubject(
            packet_sha256=packet_sha256,
            source_commit="e" * 40,
            host_principal_ref="principal-attestation:" + "f" * 64,
            expires_at="2030-01-01T00:00:00.000Z",
            nonce="card11.0123456789abcdef",
        )
        request_id = "approval.card11-test"
        pending = {
            "ok": True,
            "approval": {
                "requestId": request_id,
                "subject": subject.to_api_dict(),
                "status": "pending",
            },
        }
        approved = {
            "ok": True,
            "approval": {
                "requestId": request_id,
                "subject": subject.to_api_dict(),
                "status": "resolved",
                "terminalStatus": "approved",
                "decision": {"kind": "approve"},
            },
        }
        with patch.object(TOOL, "_broker_post", side_effect=[pending, approved]) as post:
            actual = TOOL._approved_request(
                base_url=TOOL.DEFAULT_BROKER_URL,
                bearer_secret="not-emitted",
                request_id=request_id,
                subject=subject,
                review_packet=review_packet,
                timeout_seconds=30,
            )
        self.assertEqual(actual, request_id)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(
            post.call_args_list[0].kwargs["body"]["subject"],
            subject.to_api_dict(),
        )
        self.assertEqual(
            post.call_args_list[0].kwargs["body"]["reviewPacket"], review_packet
        )

    def test_preview_preserves_exact_review_packet_and_rejects_digest_mismatch(
        self,
    ) -> None:
        review_packet = {
            "schema_version": "mathematical_research.card11_pre_activation_packet.v1",
            "nested": {"z": 2, "a": [True, None, "theta"]},
            "mathematical_effect": "none",
        }
        packet_sha256 = TOOL.hashlib.sha256(
            TOOL._canonical_bytes(review_packet)
        ).hexdigest()
        plan = SimpleNamespace(
            document={"approval_packet_digest": packet_sha256},
            digest_sha256="e" * 64,
        )
        envelope = {
            "schema_version": "mathematical_research.card11_review_envelope.v1",
            "review_packet": review_packet,
            "packet_sha256": packet_sha256,
            "plan_sha256": "e" * 64,
        }
        safe = TOOL._safe_preview(plan, envelope)
        self.assertEqual(safe["review_packet"], review_packet)
        self.assertEqual(safe["packet_sha256"], packet_sha256)

        with self.assertRaisesRegex(
            TOOL.Card11OperatorError, "review packet or plan digest binding"
        ):
            TOOL._safe_preview(
                plan,
                {**envelope, "review_packet": {**review_packet, "extra": True}},
            )

    def test_qualify_uses_callback_free_math_execution_and_redacted_result(self) -> None:
        commit = "1" * 40
        packet = "2" * 64
        operation_id = "card11-qualification-0123456789abcdef"
        plan = SimpleNamespace(
            document={
                "source_commit": commit,
                "approval_packet_digest": packet,
                "expires_at": "2030-01-01T00:00:00.000Z",
                "operation_id": operation_id,
            }
        )
        paths = object()
        principal = SimpleNamespace(sha256="3" * 64)
        review_packet = {
            "schema_version": "mathematical_research.card11_pre_activation_packet.v1",
            "mathematical_effect": "none",
        }
        safe_preview = {
            "review_packet": review_packet,
            "packet_sha256": packet,
            "plan_sha256": "c" * 64,
            "mathematical_effect": "none",
        }
        permit = SimpleNamespace(
            approval_checkpoint_ref="approval-checkpoint:test:capability",
            approval_capability_digest="4" * 64,
        )
        result = SimpleNamespace(
            bootstrap_classification="completed",
            root_identity="5" * 64,
            activation_plan_digest="6" * 64,
            source_snapshot_digest="7" * 64,
            research_control_digest="8" * 64,
            backup_manifest_digest="9" * 64,
            restore_verification_digest="a" * 64,
            readback_body=SimpleNamespace(
                document={"fresh_process_snapshot_digests": ["b" * 64, "b" * 64]}
            ),
        )

        issuance_calls: list[tuple[object, object]] = []

        class FakeClient:
            def __init__(self, _url: str, _secret: str) -> None:
                pass

            def issue_card11_checkpoint_capability(self, request_id, subject):
                issuance_calls.append((request_id, subject))
                return object()

        with patch.dict(os.environ, {TOOL.BROKER_SECRET_ENV: "safe-test-secret"}), patch.object(
            TOOL,
            "_build_preview",
            return_value=(plan, paths, principal, {}, safe_preview),
        ), patch.object(TOOL, "ApprovalBrokerClient", FakeClient), patch.object(
            TOOL, "_approved_request", return_value="approved"
        ) as approved, patch.object(
            TOOL, "authorize_card11_disposable_qualification", return_value=permit
        ) as authorize, patch.object(
            TOOL, "execute_card11_disposable_qualification", return_value=result
        ) as execute:
            data = TOOL._run_qualify(
                repo_root=REPO_ROOT,
                disposable_base=REPO_ROOT,
                validity_minutes=30,
                approval_timeout_seconds=60,
                broker_url=TOOL.DEFAULT_BROKER_URL,
            )

        self.assertEqual(
            set(execute.call_args.kwargs),
            {"repo_root", "paths", "plan", "permit", "principal_attestation"},
        )
        self.assertEqual(approved.call_count, 1)
        self.assertEqual(approved.call_args.kwargs["review_packet"], review_packet)
        self.assertEqual(authorize.call_count, 1)
        self.assertEqual(execute.call_count, 1)
        self.assertEqual(len(issuance_calls), 1)
        self.assertEqual(
            data["fresh_process_snapshot_digests"], ["b" * 64, "b" * 64]
        )
        self.assertNotIn("principal_name", data)
        self.assertNotIn("capabilityToken", json.dumps(data))
        self.assertEqual(data["retry_count"], 0)
        self.assertEqual(data["mathematical_effect"], "none")

    def test_reused_or_misbound_capability_stops_before_math_execution(self) -> None:
        plan = SimpleNamespace(
            document={
                "source_commit": "1" * 40,
                "approval_packet_digest": "2" * 64,
                "expires_at": "2030-01-01T00:00:00.000Z",
                "operation_id": "card11-qualification-reuse-test",
            }
        )
        principal = SimpleNamespace(sha256="3" * 64)
        safe_preview = {
            "review_packet": {"mathematical_effect": "none"},
            "packet_sha256": "2" * 64,
        }

        class FakeClient:
            def __init__(self, _url: str, _secret: str) -> None:
                pass

            def issue_card11_checkpoint_capability(self, _request_id, _subject):
                return object()

        for failure in (
            "approval checkpoint capability was already consumed",
            "owner capability readback is bound to a different packet",
        ):
            with self.subTest(failure=failure), patch.dict(
                os.environ, {TOOL.BROKER_SECRET_ENV: "safe-test-secret"}
            ), patch.object(
                TOOL,
                "_build_preview",
                return_value=(plan, object(), principal, {}, safe_preview),
            ), patch.object(TOOL, "ApprovalBrokerClient", FakeClient), patch.object(
                TOOL, "_approved_request", return_value="approved"
            ), patch.object(
                TOOL,
                "authorize_card11_disposable_qualification",
                side_effect=RuntimeError(failure),
            ), patch.object(
                TOOL, "execute_card11_disposable_qualification"
            ) as execute:
                with self.assertRaisesRegex(RuntimeError, re.escape(failure)):
                    TOOL._run_qualify(
                        repo_root=REPO_ROOT,
                        disposable_base=REPO_ROOT,
                        validity_minutes=30,
                        approval_timeout_seconds=60,
                        broker_url=TOOL.DEFAULT_BROKER_URL,
                    )
            execute.assert_not_called()

    def test_error_envelope_redacts_broker_secret(self) -> None:
        secret = "card11-super-secret-value"
        output = io.StringIO()
        with patch.dict(os.environ, {TOOL.BROKER_SECRET_ENV: secret}), patch.object(
            TOOL,
            "_run_qualify",
            side_effect=TOOL.Card11OperatorError(
                "synthetic_failure", f"failure accidentally contained {secret}"
            ),
        ), tempfile.TemporaryDirectory() as temporary, redirect_stdout(output):
            code = TOOL.main(
                [
                    "qualify",
                    "--disposable-base",
                    temporary,
                    "--format",
                    "json",
                ]
            )
        self.assertEqual(code, 2)
        rendered = output.getvalue()
        self.assertNotIn(secret, rendered)
        payload = json.loads(rendered)
        self.assertEqual(payload["errors"][0]["code"], "synthetic_failure")
        self.assertIn("[REDACTED]", payload["errors"][0]["message"])
        self.assertEqual(payload["data"]["mathematical_effect"], "none")


if __name__ == "__main__":
    unittest.main()
