from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from systems.workstation_control.packages.research_attempt_adapter import (
    AppSelection,
    BrowserCapabilityMode,
    CodexExecProvider,
    LocalCapabilityRoot,
    McpServerSelection,
    NetworkPolicy,
    ProviderExecutionSpec,
    ProviderObservation,
    ProviderRequest,
    ProviderState,
    ResourceRequest,
    SandboxPolicy,
    SelectedCapabilities,
    StagedInputAttachment,
    VerifiedOuterContainment,
    canonical_json_bytes,
    sha256_bytes,
)
from systems.workstation_control.packages.research_attempt_adapter.codex_attempt_worker import (
    _TopLevelFacts,
)
from systems.workstation_control.packages.research_attempt_adapter.durable_supervisor import (
    collect_complete_artifacts,
)
from systems.workstation_control.packages.research_attempt_adapter.errors import (
    ContractError,
    ProviderEffectUnknownError,
    ProviderRejectedError,
)
from systems.workstation_control.packages.research_attempt_adapter.provider import (
    LaunchRequest,
)


def _digest(character: str) -> str:
    return character * 64


class _Worker:
    def __init__(self, pid: int = 4242) -> None:
        self.pid = pid


class CodexExecProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.source = self.root / "source"
        self.scratch = self.root / "scratch" / "attempt-1"
        self.output = self.root / "output" / "attempt-1"
        self.staged = self.root / "staged" / "attempt-1"
        self.state = self.root / "state"
        self.codex_home = self.root / "protected-codex-home"
        for path in (
            self.source,
            self.scratch,
            self.output,
            self.staged,
            self.codex_home,
        ):
            path.mkdir(parents=True)
        self.model_catalog = self.source / "codex-model-catalog.0.144.1.json"
        self.model_catalog.write_text(
            json.dumps(
                {
                    "models": [
                        {
                            "slug": "gpt-5.6-sol",
                            "truncation_policy": {
                                "mode": "tokens",
                                "limit": 9223372036854775807,
                            },
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        context = self.staged / "context.txt"
        context.write_bytes(b"exact staged context")
        self.attachment = StagedInputAttachment(
            logical_name="context.txt",
            staged_path=str(context),
            sha256=sha256_bytes(context.read_bytes()),
            byte_length=context.stat().st_size,
            media_type="text/plain",
            encoding="utf-8",
        )
        manifest = self.staged / "bootstrap.manifest.json"
        manifest.write_bytes(b'{"schema":"wc.formal_context_manifest.v1"}')
        self.manifest = manifest
        self.containment = VerifiedOuterContainment(
            boundary_id="outer-1",
            boundary_digest=_digest("9"),
            public_only_egress=True,
            private_network_denied=True,
            metadata_denied=True,
            inbound_denied=True,
        )
        self.spec = ProviderExecutionSpec(
            attempt_id="attempt-1",
            session_id="session-1",
            session_digest=_digest("1"),
            fence_id="fence-1",
            provider_id="codex_exec",
            provider_profile="codex-provider.v2",
            model_profile="gpt-5.6-sol",
            reasoning_effort="ultra",
            sandbox_policy=SandboxPolicy.FORMAL_WORKSPACE,
            network_policy=NetworkPolicy.PUBLIC,
            outer_containment=self.containment,
            resource_request=ResourceRequest(vcpu=4, memory_mb=8192),
            baseline_capabilities=("shell", "web_search", "native_delegation"),
            source_working_directory=str(self.source),
            scratch_directory=str(self.scratch),
            output_directory=str(self.output),
            input_staging_root=str(self.staged),
            bootstrap_manifest_path=str(self.manifest),
            bootstrap_manifest_sha256=sha256_bytes(self.manifest.read_bytes()),
            staged_attachments=(self.attachment,),
            protected_root=str(self.codex_home),
        )
        self.bootstrap = canonical_json_bytes(
            {
                "schema": "wc.formal_attempt_bootstrap.v2",
                "attempt_id": "attempt-1",
                "session_id": "session-1",
                "manifest_path": str(self.manifest),
                "output_root": str(self.output),
                "scratch_root": str(self.scratch),
                "instruction": "Read the immutable manifest and preserve raw output.",
            }
        )
        self.launch_request = self._launch_request(self.spec)
        self.identity = {
            "platform": "test",
            "pid": 4242,
            "birth_identity": "exact-worker-1",
        }
        self.launch_calls: list[dict[str, object]] = []

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _launch_request(self, spec: ProviderExecutionSpec) -> LaunchRequest:
        return LaunchRequest(
            attempt_id="attempt-1",
            session_id="session-1",
            fence_id="fence-1",
            execution_spec=spec,
            bootstrap_bytes=self.bootstrap,
            bootstrap_sha256=sha256_bytes(self.bootstrap),
        )

    def _provider(self, **overrides) -> CodexExecProvider:
        def launch(**kwargs):
            self.launch_calls.append(kwargs)
            return _Worker()

        values = {
            "state_root": self.state,
            "model_catalog_path": self.model_catalog,
            "executable": sys.executable,
            "environment": {
                "PATH": os.environ.get("PATH", ""),
                "CODEX_HOME": str(self.codex_home),
                "OPENAI_API_KEY": "must-not-be-inherited",
            },
            "outer_containment": self.containment,
            "worker_launcher": launch,
            "identity_reader": lambda _pid: dict(self.identity),
            "identity_matcher": lambda value: value == self.identity,
        }
        values.update(overrides)
        return CodexExecProvider(**values)

    def _provider_request(self, spec: ProviderExecutionSpec | None = None) -> ProviderRequest:
        spec = spec or self.spec
        return ProviderRequest(
            attempt_id="attempt-1",
            session_id="session-1",
            provider_ref="codex:attempt-1",
            execution_spec_sha256=spec.digest,
            output_directory=str(self.output),
            scratch_directory=str(self.scratch),
            input_staging_root=str(self.staged),
            bootstrap_manifest_path=str(self.manifest),
            bootstrap_manifest_sha256=sha256_bytes(self.manifest.read_bytes()),
            staged_attachments=(self.attachment,),
        )

    def _write_completion(
        self, observation: ProviderObservation, spec: ProviderExecutionSpec | None = None
    ) -> None:
        spec = spec or self.spec
        launch = json.loads(
            (self.state / "attempt-1" / "launch.json").read_text(encoding="utf-8")
        )
        payload = {
            "schema": "wc.codex_attempt_completion.v3",
            "attempt_id": "attempt-1",
            "execution_spec_sha256": spec.digest,
            "launch_binding_sha256": sha256_bytes(canonical_json_bytes(launch)),
            "observation": observation.as_dict(),
        }
        (self.state / "attempt-1" / "completion.json").write_bytes(
            canonical_json_bytes(payload)
        )

    def _write_real_worker_state(self, app_server_argv: list[str]) -> Path:
        state = self.state / "attempt-1"
        state.mkdir(parents=True)
        thread_params = {
            "cwd": str(self.scratch),
            "approvalPolicy": "never",
            "model": "gpt-5.6-sol",
            "modelProvider": "openai",
            "allowProviderModelFallback": False,
            "config": {},
            "environments": [{"environmentId": "local", "cwd": str(self.scratch)}],
            "selectedCapabilityRoots": [],
            "runtimeWorkspaceRoots": [str(self.scratch), str(self.output)],
            "permissions": "wc_formal_attempt",
            "ephemeral": True,
        }
        worker_request = {
            "schema": "wc.codex_attempt_worker_request.v1",
            "attempt_id": "attempt-1",
            "session_id": "session-1",
            "provider_ref": "codex:attempt-1",
            "execution_spec_sha256": self.spec.digest,
            "execution_spec": self.spec.as_dict(),
            "bootstrap_sha256": sha256_bytes(self.bootstrap),
            "bootstrap_base64": __import__("base64").b64encode(self.bootstrap).decode("ascii"),
            "app_server_argv": app_server_argv,
            "thread_start_params": thread_params,
            "polling_cadence_seconds": 0.01,
        }
        (state / "worker-request.json").write_bytes(canonical_json_bytes(worker_request))
        launch = {
            "schema": "wc.codex_attempt_launch.v3",
            "attempt_id": "attempt-1",
            "session_id": "session-1",
            "provider_ref": "codex:attempt-1",
            "execution_spec_sha256": self.spec.digest,
            "bootstrap_sha256": sha256_bytes(self.bootstrap),
            "bootstrap_manifest_sha256": self.spec.bootstrap_manifest_sha256,
            "staged_inventory_sha256": "not-used-by-worker",
            "worker_request_sha256": sha256_bytes(canonical_json_bytes(worker_request)),
        }
        (state / "launch.json").write_bytes(canonical_json_bytes(launch))
        return state

    @staticmethod
    def _run_real_worker(state: Path) -> subprocess.CompletedProcess[str]:
        command = [
            sys.executable,
            "-m",
            "systems.workstation_control.packages.research_attempt_adapter.codex_attempt_worker",
            "--state-directory",
            str(state),
        ]
        kwargs = {
            "args": command,
            "cwd": str(Path(__file__).resolve().parents[5]),
            "capture_output": True,
            "text": True,
            "check": False,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200
            )
        else:
            kwargs["start_new_session"] = True
        return subprocess.run(**kwargs)

    def test_app_server_policy_has_no_research_or_transport_ceiling(self) -> None:
        provider = self._provider()
        argv = provider.build_argv(self.launch_request)
        joined = " ".join(argv)
        self.assertEqual(argv[1:4], ["app-server", "--stdio", "--strict-config"])
        self.assertIn('model="gpt-5.6-sol"', joined)
        self.assertIn('model_provider="openai"', joined)
        self.assertIn('model_reasoning_effort="ultra"', joined)
        self.assertIn(
            "model_catalog_json="
            + json.dumps(str(self.model_catalog.resolve()).replace("\\", "/")),
            argv,
        )
        self.assertIn('shell_environment_policy.inherit="none"', joined)
        self.assertIn('web_search="live"', joined)
        self.assertIn("features.skill_mcp_dependency_install=false", joined)
        self.assertIn("features.plugins=false", joined)
        self.assertIn(
            "features.multi_agent_v2.max_concurrent_threads_per_session=9223372036854775807",
            joined,
        )
        self.assertNotIn("10000", joined)
        self.assertIn(str(self.codex_home).replace("\\", "/"), joined)
        for forbidden in (
            "timeout",
            "max_output",
            "max_prompt",
            "token_budget=true",
            "max_attempt",
            "shutdown_timeout",
        ):
            self.assertNotIn(forbidden, joined)

    def test_model_catalog_constructor_rejects_non_absolute_or_unsafe_files(
        self,
    ) -> None:
        missing = self.source / "missing-catalog.json"
        directory = self.source / "catalog-directory"
        directory.mkdir()
        hardlink_source = self.source / "hardlink-source.json"
        hardlink_alias = self.source / "hardlink-alias.json"
        hardlink_source.write_text("{}", encoding="utf-8")
        os.link(hardlink_source, hardlink_alias)
        invalid = (
            Path("relative-catalog.json"),
            missing,
            directory,
            hardlink_alias,
        )
        for candidate in invalid:
            with self.subTest(candidate=candidate):
                with self.assertRaisesRegex(ContractError, "model_catalog_path"):
                    self._provider(model_catalog_path=candidate)

    def test_model_catalog_constructor_rejects_link(self) -> None:
        link = self.source / "linked-catalog.json"
        try:
            link.symlink_to(self.model_catalog)
        except OSError as exc:
            self.skipTest(f"symlink creation unavailable: {exc}")
        with self.assertRaisesRegex(ContractError, "model_catalog_path"):
            self._provider(model_catalog_path=link)

    def test_model_catalog_must_remain_inside_execution_source_release(self) -> None:
        outside = self.root / "outside-catalog.json"
        outside.write_text("{}", encoding="utf-8")
        provider = self._provider(model_catalog_path=outside)
        with self.assertRaisesRegex(
            ProviderRejectedError, "inside the immutable release"
        ):
            provider.build_argv(self.launch_request)

    def test_model_catalog_is_revalidated_when_execution_policy_is_checked(
        self,
    ) -> None:
        provider = self._provider()
        replacement = self.source / "replacement-catalog.json"
        replacement.write_text("{}", encoding="utf-8")
        self.model_catalog.unlink()
        os.link(replacement, self.model_catalog)
        with self.assertRaisesRegex(ProviderRejectedError, "no longer one safe"):
            provider.build_argv(self.launch_request)

    def test_exact_selected_capabilities_are_server_bound_without_flat_tool_ceiling(self) -> None:
        skill = self.source / "capabilities" / "proof-skill"
        plugin = self.source / "capabilities" / "search-plugin"
        skill.mkdir(parents=True)
        plugin.mkdir(parents=True)
        many_tools = tuple(f"tool-{index}" for index in range(100))
        selected = SelectedCapabilities(
            local_roots=(
                LocalCapabilityRoot("skill", "proof.skill", "capabilities/proof-skill"),
                LocalCapabilityRoot("plugin", "search.plugin", "capabilities/search-plugin"),
            ),
            mcp_servers=(McpServerSelection("sources", many_tools),),
            apps=(AppSelection("papers", ("lookup", "download")),),
            browser=BrowserCapabilityMode.ISOLATED_EPHEMERAL_UNAUTHENTICATED,
        )
        spec = replace(self.spec, selected_capabilities=selected)
        provider = self._provider(
            trusted_mcp_server_ids=("sources", "unselected-server"),
            trusted_app_ids=("papers", "unselected-app"),
        )
        observation = provider.launch(self._launch_request(spec))
        self.assertEqual(observation.state, ProviderState.RUNNING)
        request = json.loads(
            (self.state / "attempt-1" / "worker-request.json").read_text(
                encoding="utf-8"
            )
        )
        params = request["thread_start_params"]
        self.assertEqual(len(params["selectedCapabilityRoots"]), 2)
        config = params["config"]
        self.assertTrue(config['mcp_servers."sources".enabled'])
        self.assertEqual(
            len(config['mcp_servers."sources".enabled_tools']), len(many_tools)
        )
        self.assertFalse(config['mcp_servers."unselected-server".enabled'])
        self.assertFalse(config['apps."unselected-app".enabled'])
        self.assertTrue(config["features.browser_use_external"])
        self.assertTrue(config["features.plugins"])
        self.assertFalse(config["features.skill_mcp_dependency_install"])
        serialized = canonical_json_bytes(request)
        self.assertNotIn(b"OPENAI_API_KEY", serialized)
        self.assertNotIn(b"must-not-be-inherited", serialized)

    def test_zero_extra_selections_disable_every_extra_capability(self) -> None:
        provider = self._provider(
            trusted_mcp_server_ids=("sources",), trusted_app_ids=("papers",)
        )
        provider.launch(self.launch_request)
        request = json.loads(
            (self.state / "attempt-1" / "worker-request.json").read_text(
                encoding="utf-8"
            )
        )
        params = request["thread_start_params"]
        config = params["config"]
        self.assertEqual(params["selectedCapabilityRoots"], [])
        self.assertFalse(config["orchestrator.skills.enabled"])
        self.assertFalse(config["orchestrator.mcp.enabled"])
        self.assertFalse(config["features.apps"])
        self.assertFalse(config["features.plugins"])
        self.assertFalse(config["features.browser_use"])
        self.assertFalse(config['mcp_servers."sources".enabled'])
        self.assertFalse(config['apps."papers".enabled'])

    def test_restart_observes_same_running_worker_and_never_relaunches(self) -> None:
        first = self._provider()
        first.launch(self.launch_request)
        self.assertEqual(len(self.launch_calls), 1)
        second = self._provider(
            worker_launcher=lambda **_kwargs: self.fail("restart attempted a relaunch")
        )
        observation = second.reconcile(self._provider_request())
        self.assertEqual(observation.state, ProviderState.RUNNING)
        self.assertEqual(observation.resource_facts["worker_pid"], 4242)
        replay = second.launch(self.launch_request)
        self.assertEqual(replay.state, ProviderState.RUNNING)
        self.assertEqual(len(self.launch_calls), 1)

    def test_restart_reads_atomic_terminal_record(self) -> None:
        self._provider().launch(self.launch_request)
        result_file = self.output / "nested" / "result.txt"
        result_file.parent.mkdir()
        result_file.write_text("result", encoding="utf-8")
        artifacts = collect_complete_artifacts(self.output, self.scratch)
        terminal = ProviderObservation(
            provider_id="codex_exec",
            provider_ref="codex:attempt-1",
            state=ProviderState.SUCCEEDED,
            detail_code="codex_succeeded",
            exit_code=0,
            artifacts=artifacts,
        )
        self._write_completion(terminal)
        restarted = self._provider(
            identity_matcher=lambda _value: self.fail(
                "terminal reconciliation must not need a live PID"
            )
        )
        observed = restarted.reconcile(self._provider_request())
        self.assertEqual(observed, terminal)

    def test_cancel_and_force_are_distinct_durable_requests_after_restart(self) -> None:
        self._provider().launch(self.launch_request)
        restarted = self._provider()
        cancelled = restarted.request_cancel(self._provider_request())
        self.assertEqual(cancelled.detail_code, "codex_cancel_requested")
        cancel_path = self.state / "attempt-1" / "cancel.request.json"
        force_path = self.state / "attempt-1" / "force_stop.request.json"
        self.assertTrue(cancel_path.is_file())
        self.assertFalse(force_path.exists())
        forced = restarted.force_stop(self._provider_request())
        self.assertEqual(forced.detail_code, "codex_force_stop_requested")
        self.assertTrue(force_path.is_file())
        self.assertNotEqual(cancel_path.read_bytes(), force_path.read_bytes())

    def test_dead_or_reused_worker_identity_is_unknown_not_attributed(self) -> None:
        self._provider().launch(self.launch_request)
        restarted = self._provider(identity_matcher=lambda _value: False)
        observation = restarted.reconcile(self._provider_request())
        self.assertEqual(observation.state, ProviderState.UNKNOWN)
        self.assertEqual(
            observation.detail_code, "codex_worker_exited_without_terminal_record"
        )

    def test_recursive_inventory_covers_output_and_scratch_without_caps(self) -> None:
        (self.output / "nested" / "deeper").mkdir(parents=True)
        (self.scratch / "proof" / "cases").mkdir(parents=True)
        (self.output / "nested" / "deeper" / "large.bin").write_bytes(
            b"x" * (8 * 1024 * 1024)
        )
        for index in range(257):
            (self.scratch / "proof" / "cases" / f"case-{index}.txt").write_text(
                str(index), encoding="utf-8"
            )
        artifacts = collect_complete_artifacts(self.output, self.scratch)
        self.assertEqual(len(artifacts), 258)
        origins = {(item.custody_root, item.relative_path) for item in artifacts}
        self.assertIn(("output", "nested/deeper/large.bin"), origins)
        self.assertIn(("scratch", "proof/cases/case-256.txt"), origins)
        self.assertGreater(sum(item.size_bytes for item in artifacts), 8 * 1024 * 1024)

    def test_inventory_rejects_hardlinks_instead_of_silently_omitting_them(self) -> None:
        first = self.output / "first.bin"
        second = self.output / "second.bin"
        first.write_bytes(b"same inode")
        os.link(first, second)
        with self.assertRaises(ProviderEffectUnknownError):
            collect_complete_artifacts(self.output, self.scratch)

    def test_only_top_level_terminal_envelopes_classify_attempt_failure(self) -> None:
        facts = _TopLevelFacts()
        facts.observe(
            {
                "method": "item/completed",
                "params": {
                    "item": {
                        "type": "mcpToolCall",
                        "status": "failed",
                        "error": {"message": "handled tool error"},
                        "result": {
                            "content": [{"type": "text", "text": '{"type":"error"}'}]
                        },
                    }
                },
            }
        )
        self.assertIsNone(facts.failure_detail)
        facts.observe(
            {
                "method": "turn/completed",
                "params": {"threadId": "t", "turn": {"id": "u", "status": "failed"}},
            }
        )
        self.assertEqual(facts.turn_status, "failed")
        separate = _TopLevelFacts()
        separate.observe({"method": "error", "params": {"message": "provider failed"}})
        self.assertEqual(separate.failure_detail, "codex_top_level_error")

    def test_real_detached_worker_runs_fake_app_server_and_retains_nested_error(self) -> None:
        fake_server = self.root / "fake_app_server.py"
        fake_server.write_text(
            """
import json
import pathlib
import sys

for line in sys.stdin:
    request = json.loads(line)
    method = request.get("method")
    if method == "initialize":
        result = {"codexHome": "protected", "platformFamily": "test", "platformOs": "test", "userAgent": "fake"}
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
    elif method == "thread/start":
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": {"thread": {"id": "thread-1"}}}), flush=True)
    elif method == "turn/start":
        bootstrap = json.loads(request["params"]["input"][0]["text"])
        output = pathlib.Path(bootstrap["output_root"]) / "worker" / "result.txt"
        scratch = pathlib.Path(bootstrap["scratch_root"]) / "worker" / "trace.txt"
        output.parent.mkdir(parents=True, exist_ok=True)
        scratch.parent.mkdir(parents=True, exist_ok=True)
        output.write_text("result", encoding="utf-8")
        scratch.write_text("trace", encoding="utf-8")
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": {"turn": {"id": "turn-1"}}}), flush=True)
        print(json.dumps({"method": "item/completed", "params": {"threadId": "thread-1", "turnId": "turn-1", "item": {"type": "mcpToolCall", "status": "failed", "error": {"message": "handled"}}}}), flush=True)
        print(json.dumps({"method": "item/completed", "params": {"threadId": "thread-1", "turnId": "turn-1", "item": {"type": "agentMessage", "phase": "final_answer", "text": "finished"}}}), flush=True)
        print(json.dumps({"method": "turn/completed", "params": {"threadId": "thread-1", "turn": {"id": "turn-1", "status": "completed"}}}), flush=True)
""".lstrip(),
            encoding="utf-8",
        )
        state = self._write_real_worker_state([sys.executable, str(fake_server)])
        completed = self._run_real_worker(state)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        terminal = json.loads((state / "completion.json").read_text(encoding="utf-8"))
        observation = ProviderObservation.from_dict(terminal["observation"])
        self.assertEqual(observation.state, ProviderState.SUCCEEDED)
        origins = {(item.custody_root, item.relative_path) for item in observation.artifacts}
        self.assertIn(("output", "worker/result.txt"), origins)
        self.assertIn(("scratch", "worker/trace.txt"), origins)
        self.assertIn(("output", "provider-final-message.txt"), origins)

    def test_real_worker_records_top_level_rpc_error_as_atomic_failure(self) -> None:
        fake_server = self.root / "failing_app_server.py"
        fake_server.write_text(
            """
import json
import sys

for line in sys.stdin:
    request = json.loads(line)
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "error": {"code": -32000, "message": "top-level provider failure"}}), flush=True)
""".lstrip(),
            encoding="utf-8",
        )
        state = self._write_real_worker_state([sys.executable, str(fake_server)])
        completed = self._run_real_worker(state)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertFalse((state / "worker-error.json").exists())
        terminal = json.loads((state / "completion.json").read_text(encoding="utf-8"))
        observation = ProviderObservation.from_dict(terminal["observation"])
        self.assertEqual(observation.state, ProviderState.FAILED)
        self.assertEqual(observation.detail_code, "codex_top_level_error")
        origins = {(item.custody_root, item.relative_path) for item in observation.artifacts}
        self.assertIn(("output", "app-server-events.jsonl"), origins)

    def test_untrusted_connectors_and_different_containment_are_rejected(self) -> None:
        selected = SelectedCapabilities(
            mcp_servers=(McpServerSelection("untrusted", ("lookup",)),)
        )
        with self.assertRaisesRegex(ProviderRejectedError, "trusted preconfiguration"):
            self._provider().build_argv(
                self._launch_request(replace(self.spec, selected_capabilities=selected))
            )
        other = VerifiedOuterContainment(
            boundary_id="outer-2",
            boundary_digest=_digest("8"),
            public_only_egress=True,
            private_network_denied=True,
            metadata_denied=True,
            inbound_denied=True,
        )
        with self.assertRaisesRegex(ProviderRejectedError, "verified outer boundary"):
            self._provider(outer_containment=other).build_argv(self.launch_request)


if __name__ == "__main__":
    unittest.main()
