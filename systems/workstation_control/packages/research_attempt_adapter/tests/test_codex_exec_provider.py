from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from systems.workstation_control.packages.research_attempt_adapter import (
    AppSelection,
    BrowserCapabilityMode,
    CodexExecProvider,
    CodexReleaseModelBinding,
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
    _RpcFailure,
    _TopLevelFacts,
    run_worker,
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
        self.model_catalog = self.source / "codex-model-catalog.0.153.4.json"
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
                "PATH": "/usr/bin:/bin",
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

    def _write_real_worker_state(
        self, app_server_argv: list[str], *,
        model_binding: CodexReleaseModelBinding | None = None,
        state_name: str = "attempt-1",
    ) -> Path:
        state = self.state / state_name
        state.mkdir(parents=True)
        provider = self._provider(
            model_catalog_path=self.model_catalog if model_binding is None else model_binding.catalog_path,
            model_binding=model_binding,
        )
        thread_params = provider._thread_start_params(self.spec, ())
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
        if model_binding is not None:
            worker_request["schema"] = "wc.codex_attempt_worker_request.v2"
            worker_request["model_binding"] = model_binding.as_dict()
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

    def _release_model_fixture(
        self, *, commit_character: str = "a", model: str = "fixture-future-model",
        reasoning_effort: str = "ultra", helper_reasoning_effort: str | None = None,
    ) -> CodexReleaseModelBinding:
        release = self.root / (commit_character * 40)
        assets = release / "systems/workstation_control/services/rh-mission-host/assets"
        assets.mkdir(parents=True)
        catalog = assets / "fixture-selected-catalog.json"
        catalog.write_bytes(canonical_json_bytes({"models": [{"slug": model}]}))
        version = "v1" if helper_reasoning_effort is None else "v2"
        profile = assets / f"model-runtime-profile.{version}.json"
        profile.write_bytes(canonical_json_bytes({
            "schema_version": f"workstation_control.rh_model_runtime_profile.{version}",
            "provider": "openai", "model": model, "reasoning_effort": reasoning_effort,
            **({"helper_reasoning_effort": helper_reasoning_effort} if helper_reasoning_effort is not None else {}),
            "native_cli_version": "0.153.4",
            "catalog_relative_path": str(catalog.relative_to(release)),
            "catalog_sha256": sha256_bytes(catalog.read_bytes()),
        }))
        return CodexReleaseModelBinding(
            release_root=str(release), release_commit=release.name,
            profile_path=str(profile), profile_sha256=sha256_bytes(profile.read_bytes()),
            model=model, reasoning_effort=reasoning_effort,
            catalog_path=str(catalog), catalog_sha256=sha256_bytes(catalog.read_bytes()),
            helper_reasoning_effort=helper_reasoning_effort,
        )

    def _release_spec(self, binding: CodexReleaseModelBinding) -> ProviderExecutionSpec:
        return replace(
            self.spec, provider_profile="codex-provider.v3", model_profile=binding.model,
            reasoning_effort=binding.reasoning_effort, source_working_directory=binding.release_root,
            helper_reasoning_effort=binding.helper_reasoning_effort,
        )

    @staticmethod
    def _rewrite_worker_request(state: Path, request: dict[str, object]) -> None:
        request_path = state / "worker-request.json"
        request_path.write_bytes(canonical_json_bytes(request))
        launch_path = state / "launch.json"
        launch = json.loads(launch_path.read_text(encoding="utf-8"))
        launch["worker_request_sha256"] = sha256_bytes(request_path.read_bytes())
        launch_path.write_bytes(canonical_json_bytes(launch))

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
            # The owned native launch must enforce its frozen role selections
            # even when the worker inherits conflicting controller settings.
            "env": {**os.environ, "CODEX_RH_ROOT_REASONING_EFFORT": "low",
                    "CODEX_RH_HELPER_REASONING_EFFORT": "low"},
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
        self.assertIn("tool_output_token_limit=9223372036854775807", argv)
        self.assertIn(
            "model_catalog_json="
            + json.dumps(str(self.model_catalog.resolve()).replace("\\", "/")),
            argv,
        )
        self.assertIn('shell_environment_policy.inherit="none"', joined)
        self.assertIn(
            'shell_environment_policy.set.PATH="/usr/bin:/bin"', joined
        )
        self.assertIn('web_search="live"', joined)
        self.assertIn("features.skill_mcp_dependency_install=false", joined)
        self.assertIn("features.plugins=false", joined)
        self.assertIn("features.multi_agent_v2.enabled=false", joined)
        self.assertIn("agents.enabled=true", argv)
        self.assertIn("agents.max_depth=2", joined)
        self.assertIn("agents.max_threads=9223372036854775807", joined)
        self.assertNotIn("max_concurrent_threads_per_session", joined)
        self.assertNotIn("10000", joined)
        self.assertIn(str(self.codex_home).replace("\\", "/"), joined)
        self.assertNotIn('":tmpdir" = "deny"', joined)
        self.assertNotIn('":slash_tmp" = "deny"', joined)
        self.assertNotIn(str(self.scratch / ".codex").replace("\\", "/"), joined)
        self.assertNotIn(str(self.scratch / ".agents").replace("\\", "/"), joined)
        for forbidden in (
            "timeout",
            "max_output",
            "max_prompt",
            "token_budget=true",
            "max_attempt",
            "shutdown_timeout",
        ):
            self.assertNotIn(forbidden, joined)

    def test_formal_worker_receives_only_fixed_path_and_protected_codex_home(
        self,
    ) -> None:
        observation = self._provider().launch(self.launch_request)

        self.assertEqual(observation.state, ProviderState.RUNNING)
        self.assertEqual(len(self.launch_calls), 1)
        self.assertEqual(
            self.launch_calls[0]["env"],
            {
                "PATH": "/usr/bin:/bin",
                "CODEX_HOME": str(self.codex_home),
            },
        )

    def test_each_supported_model_remains_exact_in_argv_thread_and_observations(self) -> None:
        provider = self._provider()
        for model in ("gpt-5.6-sol", "gpt-6-astra"):
            with self.subTest(model=model):
                spec = replace(self.spec, model_profile=model)
                argv = provider.build_argv(self._launch_request(spec))
                self.assertIn(f'model="{model}"', argv)
                self.assertIn('model_reasoning_effort="ultra"', argv)
                self.assertIn(f'agents.default_subagent_model="{model}"', argv)
                self.assertIn('agents.default_subagent_reasoning_effort="ultra"', argv)
                params = provider._thread_start_params(spec, ())
                self.assertEqual(params["model"], model)
                self.assertEqual(params["modelProvider"], "openai")
                self.assertIs(params["allowProviderModelFallback"], False)
                self.assertEqual(params["config"]["agents.default_subagent_model"], model)
                self.assertEqual(params["config"]["agents.default_subagent_reasoning_effort"], "ultra")
                facts = _TopLevelFacts(2, model=model, reasoning_effort="ultra")
                facts.register_root_thread("root")
                facts.observe({"method": "thread/settings/updated", "params": {
                    "threadId": "root", "threadSettings": {
                        "model": model, "modelProvider": "openai", "reasoningEffort": "ultra",
                    },
                }})
                self.assertIsNone(facts.failure_detail)
                other = "gpt-6-astra" if model == "gpt-5.6-sol" else "gpt-5.6-sol"
                facts.observe({"method": "thread/settings/updated", "params": {
                    "threadId": "root", "threadSettings": {"model": other},
                }})
                self.assertEqual(facts.failure_detail, "codex_model_reroute_forbidden")
                rerouted = _TopLevelFacts(2, model=model, reasoning_effort="ultra")
                rerouted.observe({"method": "model/rerouted", "params": {}})
                self.assertEqual(rerouted.failure_detail, "codex_model_reroute_forbidden")

    def test_unknown_model_and_non_ultra_are_rejected_before_launch(self) -> None:
        for changes in ({"model_profile": "latest"}, {"model_profile": "gpt-other"},
                        {"reasoning_effort": "high"}):
            with self.subTest(changes=changes):
                with self.assertRaises(ProviderRejectedError) as rejected:
                    self._provider().launch(self._launch_request(replace(self.spec, **changes)))
                self.assertEqual(rejected.exception.code, "codex_cognitive_policy_mismatch")
        self.assertEqual(self.launch_calls, [])
        self.assertFalse((self.state / "attempt-1").exists())

    def test_release_model_binding_is_closed_and_checks_exact_file_custody(self) -> None:
        binding = self._release_model_fixture()
        self.assertEqual(CodexReleaseModelBinding.from_dict(binding.as_dict()), binding)
        invalid = [
            {**binding.as_dict(), "extra": "not-owned"},
            {**binding.as_dict(), "schema_version": "wc.codex_release_model_binding.v2"},
            {key: value for key, value in binding.as_dict().items() if key != "catalog_sha256"},
        ]
        for payload in invalid:
            with self.subTest(payload=payload), self.assertRaises(ContractError):
                CodexReleaseModelBinding.from_dict(payload)
        changes = (
            {"release_commit": "b" * 40}, {"release_commit": 12},
            {"release_root": "relative"}, {"profile_path": str(self.model_catalog)},
            {"catalog_path": str(Path(binding.release_root) / "absent.json")},
            {"profile_sha256": "0" * 64}, {"catalog_sha256": "0" * 64},
            {"model": "fixture future"}, {"model": " fixture-future-model"},
            {"model": "fixture\x85model"}, {"reasoning_effort": "high"},
        )
        for change in changes:
            with self.subTest(change=change), self.assertRaises(ContractError):
                replace(binding, **change)
        with self.assertRaises(ContractError):
            self._provider(model_binding=binding.as_dict())
        for name in ("profile_path", "catalog_path"):
            original = Path(getattr(binding, name))
            hardlink = original.with_name(name + "-hardlink.json")
            os.link(original, hardlink)
            try:
                with self.assertRaises(ContractError):
                    binding.verify_files()
            finally:
                hardlink.unlink()
            symlink = original.with_name(name + "-symlink.json")
            try:
                symlink.symlink_to(original)
            except OSError as exc:
                self.skipTest(f"symlink creation unavailable: {exc}")
            with self.assertRaises(ContractError):
                replace(binding, **{name: str(symlink)})

    def test_v3_requires_exact_release_binding_before_dispatch(self) -> None:
        binding = self._release_model_fixture()
        spec = self._release_spec(binding)
        provider = self._provider(model_catalog_path=binding.catalog_path, model_binding=binding)
        argv = provider.build_argv(self._launch_request(spec))
        self.assertIn('model="fixture-future-model"', argv)
        self.assertIn('model_reasoning_effort="ultra"', argv)
        self.assertIn("tool_output_token_limit=9223372036854775807", argv)
        self.assertIn("model_catalog_json=" + json.dumps(binding.catalog_path.replace("\\", "/")), argv)
        for change in ({"model_profile": "gpt-6-astra"}, {"reasoning_effort": "high"},
                       {"source_working_directory": str(self.source)}):
            with self.subTest(change=change), self.assertRaises(ProviderRejectedError):
                provider.launch(self._launch_request(replace(spec, **change)))
        with self.assertRaises(ProviderRejectedError):
            self._provider(model_catalog_path=binding.catalog_path).launch(self._launch_request(spec))
        with self.assertRaises(ProviderRejectedError):
            self._provider(model_binding=binding).launch(self._launch_request(spec))
        with self.assertRaises(ProviderRejectedError):
            provider.launch(self._launch_request(replace(spec, resource_request=ResourceRequest(
                vcpu=4, memory_mb=8192, provider_parameters={"model_binding": json.dumps(binding.as_dict())},
            ))))
        self.assertEqual(self.launch_calls, [])
        self.assertFalse((self.state / "attempt-1").exists())

    def test_versioned_binding_freezes_independent_root_and_helper_efforts(self) -> None:
        binding = self._release_model_fixture(reasoning_effort="max", helper_reasoning_effort="ultra")
        payload = binding.as_dict()
        self.assertEqual(payload["schema_version"], "wc.codex_release_model_binding.v2")
        self.assertEqual(CodexReleaseModelBinding.from_dict(payload), binding)
        for change in ({"helper_reasoning_effort": None}, {"helper_reasoning_effort": "adaptive"},
                       {"reasoning_effort": "turbo"}, {"schema_version": "wc.codex_release_model_binding.v1"}):
            with self.subTest(change=change), self.assertRaises(ContractError):
                CodexReleaseModelBinding.from_dict({**payload, **change})
        persistent_binding = CodexReleaseModelBinding.from_dict({
            **payload, "reasoning_effort": "persistent", "helper_reasoning_effort": "persistent",
        })
        self.assertEqual((persistent_binding.reasoning_effort, persistent_binding.helper_reasoning_effort),
                         ("persistent", "persistent"))
        spec = self._release_spec(binding)
        provider = self._provider(model_catalog_path=binding.catalog_path, model_binding=binding)
        argv = provider.build_argv(self._launch_request(spec))
        self.assertIn('model_reasoning_effort="max"', argv)
        self.assertIn('agents.default_subagent_reasoning_effort="ultra"', argv)
        self.assertEqual(provider._thread_start_params(spec, ())["config"]["agents.default_subagent_reasoning_effort"], "ultra")
        for change in ({"reasoning_effort": "ultra"}, {"helper_reasoning_effort": "max"},
                       {"helper_reasoning_effort": None}):
            with self.subTest(change=change), self.assertRaises(ProviderRejectedError):
                provider.launch(self._launch_request(replace(spec, **change)))
        self.assertEqual(self.launch_calls, [])

    def test_settings_readback_resolves_root_and_helper_efforts_by_actual_parentage(self) -> None:
        facts = _TopLevelFacts(2, model="fixture-model", reasoning_effort="max", helper_reasoning_effort="ultra")
        for thread_id, effort in (("root", "max"), ("helper", "ultra")):
            facts.observe({"method": "thread/settings/updated", "params": {
                "threadId": thread_id, "threadSettings": {"reasoningEffort": effort},
            }})
        facts.register_root_thread("root")
        facts.observe({"method": "thread/started", "params": {
            "thread": {"id": "helper", "parentThreadId": "root"},
        }})
        facts.finalize_parentage()
        self.assertIsNone(facts.failure_detail)
        facts.observe({"method": "thread/settings/updated", "params": {
            "threadId": "helper", "threadSettings": {"reasoningEffort": "max"},
        }})
        self.assertEqual(facts.failure_detail, "codex_model_reroute_forbidden")

    def test_v3_rehashes_both_owner_files_before_dispatch(self) -> None:
        binding = self._release_model_fixture()
        provider = self._provider(model_catalog_path=binding.catalog_path, model_binding=binding)
        request = self._launch_request(self._release_spec(binding))
        for name in ("profile_path", "catalog_path"):
            path = Path(getattr(binding, name))
            original = path.read_bytes()
            path.write_bytes(original + b" ")
            try:
                with self.subTest(name=name), self.assertRaises(ProviderRejectedError):
                    provider.launch(request)
            finally:
                path.write_bytes(original)
        self.assertEqual(self.launch_calls, [])
        self.assertFalse((self.state / "attempt-1").exists())

    def test_v3_request_carries_binding_under_original_launch_digest_and_replays(self) -> None:
        binding = self._release_model_fixture()
        spec = self._release_spec(binding)
        provider = self._provider(model_catalog_path=binding.catalog_path, model_binding=binding)
        provider.launch(self._launch_request(spec))
        state = self.state / "attempt-1"
        original = (state / "worker-request.json").read_bytes()
        request = json.loads(original)
        self.assertEqual(request["schema"], "wc.codex_attempt_worker_request.v2")
        self.assertEqual(request["model_binding"], binding.as_dict())
        self.assertEqual(request["execution_spec"], spec.as_dict())
        self.assertEqual(json.loads((state / "launch.json").read_bytes())["worker_request_sha256"],
                         sha256_bytes(original))
        self.assertEqual(provider.launch(self._launch_request(spec)).state, ProviderState.RUNNING)
        self.assertEqual(len(self.launch_calls), 1)
        self.assertEqual((state / "worker-request.json").read_bytes(), original)
        # Observation of an existing job does not select or re-launch its model.
        next_owner = self._provider()
        self.assertEqual(next_owner.reconcile(self._provider_request(spec)).state, ProviderState.RUNNING)
        self.assertEqual((state / "worker-request.json").read_bytes(), original)

    def test_replacement_provider_recovers_v3_without_old_release_files_or_model_selection(self) -> None:
        original_binding = self._release_model_fixture()
        spec = self._release_spec(original_binding)
        provider = self._provider(model_catalog_path=original_binding.catalog_path, model_binding=original_binding)
        provider.launch(self._launch_request(spec))
        state = self.state / "attempt-1"
        original_request = (state / "worker-request.json").read_bytes()
        original_launch = (state / "launch.json").read_bytes()
        replacement = self._release_model_fixture(commit_character="b", model="fixture-next-model")
        next_owner = self._provider(model_catalog_path=replacement.catalog_path, model_binding=replacement)
        Path(original_binding.profile_path).unlink()
        Path(original_binding.catalog_path).unlink()
        self.assertEqual(next_owner.launch(self._launch_request(spec)).state, ProviderState.RUNNING)
        self.assertEqual(next_owner.reconcile(self._provider_request(spec)).state, ProviderState.RUNNING)
        self.assertEqual(next_owner.request_cancel(self._provider_request(spec)).detail_code, "codex_cancel_requested")
        self.assertEqual(next_owner.force_stop(self._provider_request(spec)).detail_code, "codex_force_stop_requested")
        observation = ProviderObservation(
            provider_id="codex_exec", provider_ref="codex:attempt-1",
            state=ProviderState.SUCCEEDED, detail_code="fixture_completed",
        )
        self._write_completion(observation, spec)
        self.assertEqual(next_owner.launch(self._launch_request(spec)), observation)
        self.assertEqual(next_owner.reconcile(self._provider_request(spec)), observation)
        self.assertEqual(len(self.launch_calls), 1)
        self.assertEqual((state / "worker-request.json").read_bytes(), original_request)
        self.assertEqual((state / "launch.json").read_bytes(), original_launch)

    def test_optional_release_binding_keeps_v2_worker_request_bytes_unchanged(self) -> None:
        binding = self._release_model_fixture()
        self._provider().launch(self.launch_request)
        old = (self.state / "attempt-1" / "worker-request.json").read_bytes()
        other_state = self.root / "other-state"
        self._provider(state_root=other_state, model_binding=binding).launch(self.launch_request)
        new = (other_state / "attempt-1" / "worker-request.json").read_bytes()
        self.assertEqual(old, new)
        self.assertEqual(json.loads(new)["schema"], "wc.codex_attempt_worker_request.v1")
        self.assertNotIn("model_binding", json.loads(new))

    def test_v3_worker_rejects_malformed_binding_and_policy_before_app_server(self) -> None:
        binding = self._release_model_fixture()
        self.spec = self._release_spec(binding)
        provider = self._provider(model_catalog_path=binding.catalog_path, model_binding=binding)
        state = self._write_real_worker_state(provider.build_argv(self._launch_request(self.spec)), model_binding=binding)
        original = json.loads((state / "worker-request.json").read_bytes())
        cases = ["missing_binding", "legacy_schema", "unknown_binding_field", "wrong_model", "wrong_effort",
                 "wrong_catalog_digest", "wrong_profile_digest", "wrong_source", "argv_model", "argv_effort",
                 "argv_catalog", "argv_duplicate", "argv_profile", "thread_model", "thread_subagent_model",
                 "thread_subagent_effort", "thread_override"]
        worker_module = "systems.workstation_control.packages.research_attempt_adapter.codex_attempt_worker"
        identity = {"platform": "test", "pid": os.getpid(), "process_group": os.getpid()}
        for case in cases:
            request = json.loads(json.dumps(original))
            if case == "missing_binding":
                del request["model_binding"]
            elif case == "legacy_schema":
                request["schema"] = "wc.codex_attempt_worker_request.v1"
            elif case == "unknown_binding_field":
                request["model_binding"]["extra"] = "unowned"
            elif case.startswith("wrong_"):
                key, value = {
                    "wrong_model": ("model", "another-fixture-model"),
                    "wrong_effort": ("reasoning_effort", "high"),
                    "wrong_catalog_digest": ("catalog_sha256", "0" * 64),
                    "wrong_profile_digest": ("profile_sha256", "0" * 64),
                    "wrong_source": ("release_root", str(self.source)),
                }[case]
                request["model_binding"][key] = value
            elif case in {"argv_model", "argv_effort", "argv_catalog"}:
                key, value = {"argv_model": ("model", "another-fixture-model"),
                              "argv_effort": ("model_reasoning_effort", "high"),
                              "argv_catalog": ("model_catalog_json", str(self.model_catalog))}[case]
                request["app_server_argv"] = [key + "=" + json.dumps(value) if arg.startswith(key + "=") else arg
                                               for arg in request["app_server_argv"]]
            elif case == "argv_duplicate":
                request["app_server_argv"].extend(["--config", 'model="another-fixture-model"'])
            elif case == "argv_profile":
                request["app_server_argv"].extend(["--config", 'profile="unowned"'])
            elif case == "thread_model":
                request["thread_start_params"]["model"] = "another-fixture-model"
            else:
                key, value = {
                    "thread_subagent_model": ("agents.default_subagent_model", "another-fixture-model"),
                    "thread_subagent_effort": ("agents.default_subagent_reasoning_effort", "high"),
                    "thread_override": ("model_reasoning_effort", "high"),
                }[case]
                request["thread_start_params"]["config"][key] = value
            self._rewrite_worker_request(state, request)
            # A fresh worker can inspect each independently malformed immutable
            # fixture. No worker or App Server has run for any of these requests.
            (state / "worker-owner.json").unlink(missing_ok=True)
            with (self.subTest(case=case),
                  patch(f"{worker_module}.process_identity", return_value=identity),
                  patch(f"{worker_module}._AppServer") as app_server,
                  self.assertRaises((_RpcFailure, ContractError, ProviderRejectedError))):
                run_worker(state)
            app_server.assert_not_called()
            self.assertFalse((state / "app-server-owner.json").exists())

    def test_v3_worker_rehashes_binding_after_provider_preparation(self) -> None:
        binding = self._release_model_fixture()
        self.spec = self._release_spec(binding)
        provider = self._provider(model_catalog_path=binding.catalog_path, model_binding=binding)
        state = self._write_real_worker_state(provider.build_argv(self._launch_request(self.spec)), model_binding=binding)
        worker_module = "systems.workstation_control.packages.research_attempt_adapter.codex_attempt_worker"
        identity = {"platform": "test", "pid": os.getpid(), "process_group": os.getpid()}
        for name in ("profile_path", "catalog_path"):
            path = Path(getattr(binding, name))
            original = path.read_bytes()
            path.write_bytes(original + b" ")
            try:
                with (self.subTest(name=name),
                      patch(f"{worker_module}.process_identity", return_value=identity),
                      patch(f"{worker_module}._AppServer") as app_server,
                      self.assertRaises(ContractError)):
                    run_worker(state)
                app_server.assert_not_called()
            finally:
                path.write_bytes(original)

    def test_worker_rejects_model_request_differing_from_bound_spec_before_process(self) -> None:
        state = self._write_real_worker_state([sys.executable, "unused.py"])
        request_path = state / "worker-request.json"
        launch_path = state / "launch.json"
        request = json.loads(request_path.read_text(encoding="utf-8"))
        request["thread_start_params"]["model"] = "gpt-6-astra"
        request_path.write_bytes(canonical_json_bytes(request))
        launch = json.loads(launch_path.read_text(encoding="utf-8"))
        launch["worker_request_sha256"] = sha256_bytes(request_path.read_bytes())
        launch_path.write_bytes(canonical_json_bytes(launch))
        worker_module = "systems.workstation_control.packages.research_attempt_adapter.codex_attempt_worker"
        identity = {"platform": "test", "pid": os.getpid(), "process_group": os.getpid()}
        with (
            patch(f"{worker_module}.process_identity", return_value=identity),
            patch(f"{worker_module}._AppServer") as app_server,
            self.assertRaisesRegex(_RpcFailure, "immutable execution specification"),
        ):
            run_worker(state)
        app_server.assert_not_called()
        self.assertFalse((state / "app-server-owner.json").exists())

    def test_fresh_v2_and_v3_workers_require_actual_reasoning_policy_before_thread_start(self) -> None:
        binding = self._release_model_fixture(helper_reasoning_effort="ultra")
        old_spec = self.spec
        worker_module = "systems.workstation_control.packages.research_attempt_adapter.codex_attempt_worker"
        identity = {"platform": "test", "pid": os.getpid(), "process_group": os.getpid()}
        invalid_results = (
            None, {},
            {"rhUltraEffortPolicy": "explicit_catalog_mapping_no_fallback_v1"},
            {"rhUltraEffortPolicy": "explicit_catalog_mapping_no_fallback_v1", "rhReasoningPolicy": None},
            {"rhUltraEffortPolicy": "explicit_catalog_mapping_no_fallback_v1", "rhReasoningPolicy": {"rootEffort": "ultra"}},
            {"rhUltraEffortPolicy": "explicit_catalog_mapping_no_fallback_v1", "rhReasoningPolicy": {"rootEffort": "max", "helperEffort": "ultra"}},
            {"rhUltraEffortPolicy": "explicit_catalog_mapping_no_fallback_v1", "rhReasoningPolicy": {"rootEffort": "ultra", "helperEffort": "high"}},
            {"rhUltraEffortPolicy": "fallback_allowed", "rhReasoningPolicy": {"rootEffort": "ultra", "helperEffort": "ultra"}},
        )
        for profile in ("v2", "v3"):
            self.spec = old_spec if profile == "v2" else self._release_spec(binding)
            selected_binding = None if profile == "v2" else binding
            provider = self._provider(
                model_catalog_path=self.model_catalog if selected_binding is None else binding.catalog_path,
                model_binding=selected_binding,
            )
            for index, initialized in enumerate(invalid_results):
                state = self._write_real_worker_state(
                    provider.build_argv(self._launch_request(self.spec)),
                    model_binding=selected_binding, state_name=f"{profile}-missing-ultra-{index}",
                )
                with (self.subTest(profile=profile, initialized=initialized),
                      patch(f"{worker_module}.process_identity", return_value=identity),
                      patch(f"{worker_module}._AppServer") as server_type):
                    server = server_type.return_value
                    server.facts = _TopLevelFacts(2, model=self.spec.model_profile, reasoning_effort="ultra")
                    server.request.return_value = initialized
                    server.close_after_exit.return_value = 0
                    run_worker(state)
                    self.assertEqual([call.args[0] for call in server.request.call_args_list], ["initialize"])
                    server.force_tree.assert_called_once()
                    observation = json.loads((state / "completion.json").read_bytes())["observation"]
                    self.assertEqual(observation["state"], "failed")
                    self.assertEqual(observation["detail_code"], "codex_reasoning_runtime_unqualified")

    def test_v2_worker_rejects_effort_and_child_overrides_before_app_server(self) -> None:
        provider = self._provider()
        state = self._write_real_worker_state(provider.build_argv(self.launch_request))
        original = json.loads((state / "worker-request.json").read_bytes())
        worker_module = "systems.workstation_control.packages.research_attempt_adapter.codex_attempt_worker"
        identity = {"platform": "test", "pid": os.getpid(), "process_group": os.getpid()}
        cases = (
            ("argv", "model_reasoning_effort", "high"),
            ("argv", "agents.enabled", False),
            ("argv", "features.multi_agent_v2.enabled", True),
            ("argv", "tool_output_token_limit", 10000),
            ("argv", "agents.default_subagent_reasoning_effort", "medium"),
            ("argv", "agents.default_subagent_model", "another-model"),
            ("argv", "profile", "competing-profile"),
            ("thread", "model_reasoning_effort", "max"),
            ("thread", "agents.enabled", False),
            ("thread", "features.multi_agent_v2.enabled", True),
            ("thread", "tool_output_token_limit", 10000),
            ("thread", "agents.default_subagent_reasoning_effort", "high"),
            ("thread", "agents.default_subagent_model", "another-model"),
        )
        for target, key, value in cases:
            request = json.loads(json.dumps(original))
            if target == "argv":
                request["app_server_argv"] = [
                    key + "=" + json.dumps(value) if arg.startswith(key + "=") else arg
                    for arg in request["app_server_argv"]
                ]
                if key == "profile":
                    request["app_server_argv"].extend(["--config", key + "=" + json.dumps(value)])
            else:
                request["thread_start_params"]["config"][key] = value
            self._rewrite_worker_request(state, request)
            (state / "worker-owner.json").unlink(missing_ok=True)
            with (self.subTest(target=target, key=key),
                  patch(f"{worker_module}.process_identity", return_value=identity),
                  patch(f"{worker_module}._AppServer") as server_type,
                  self.assertRaises(_RpcFailure)):
                run_worker(state)
            server_type.assert_not_called()

    def test_absent_native_delegation_disables_catalog_agents_and_rejects_reenable(self) -> None:
        binding = self._release_model_fixture(helper_reasoning_effort="ultra")
        old_spec = replace(self.spec, baseline_capabilities=("shell", "web_search"))
        worker_module = "systems.workstation_control.packages.research_attempt_adapter.codex_attempt_worker"
        identity = {"platform": "test", "pid": os.getpid(), "process_group": os.getpid()}
        for profile in ("v2", "v3"):
            self.spec = old_spec
            selected_binding = None if profile == "v2" else binding
            if selected_binding is not None:
                self.spec = self._release_spec(binding)
            provider = self._provider(
                model_catalog_path=self.model_catalog if selected_binding is None else binding.catalog_path,
                model_binding=selected_binding,
            )
            argv = provider.build_argv(self._launch_request(self.spec))
            self.assertIn("agents.enabled=false", argv)
            self.assertIn("features.multi_agent=false", argv)
            self.assertIn("features.multi_agent_v2.enabled=false", argv)
            state = self._write_real_worker_state(argv, model_binding=selected_binding, state_name=f"{profile}-no-delegation")
            original = json.loads((state / "worker-request.json").read_bytes())
            self.assertIs(original["thread_start_params"]["config"]["agents.enabled"], False)
            for target, key in (("argv", "agents.enabled"), ("thread", "agents.enabled"),
                                ("argv", "features.multi_agent_v2.enabled"), ("thread", "features.multi_agent_v2.enabled"),
                                ("argv", "features.multi_agent_v2"), ("thread", "features.multi_agent_v2")):
                request = json.loads(json.dumps(original))
                if target == "argv":
                    if key == "features.multi_agent_v2":
                        request["app_server_argv"].extend(["--config", key + "={ enabled = true }"])
                    else:
                        request["app_server_argv"] = [key + "=true" if arg.startswith(key + "=") else arg
                                                      for arg in request["app_server_argv"]]
                else:
                    request["thread_start_params"]["config"][key] = {"enabled": True} if key == "features.multi_agent_v2" else True
                self._rewrite_worker_request(state, request)
                (state / "worker-owner.json").unlink(missing_ok=True)
                with (self.subTest(profile=profile, target=target, key=key),
                      patch(f"{worker_module}.process_identity", return_value=identity),
                      patch(f"{worker_module}._AppServer") as server_type,
                      self.assertRaises(_RpcFailure)):
                    run_worker(state)
                server_type.assert_not_called()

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
        self.assertFalse(config["features.multi_agent_v2.enabled"])
        self.assertEqual(config["agents.max_depth"], 2)
        self.assertFalse(config["features.skill_mcp_dependency_install"])
        self.assertIn("provider-supplied schemas", params["developerInstructions"])
        self.assertIn("leaves cannot create descendants", params["developerInstructions"])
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
        retained_paths = [self.state / "attempt-1" / name for name in (
            "launch.json", "worker-request.json", "completion.json",
        )]
        retained_bytes = [path.read_bytes() for path in retained_paths]
        # A new release's catalog must not rewrite or redispatch the old Attempt.
        self.model_catalog.write_text('{"models":[{"slug":"gpt-6-astra"}]}', encoding="utf-8")
        restarted = self._provider(
            identity_matcher=lambda _value: self.fail(
                "terminal reconciliation must not need a live PID"
            )
        )
        observed = restarted.reconcile(self._provider_request())
        self.assertEqual(observed, terminal)
        self.assertEqual(restarted.launch(self.launch_request), terminal)
        with self.assertRaises(ProviderEffectUnknownError):
            restarted.launch(self._launch_request(replace(self.spec, model_profile="gpt-6-astra")))
        self.assertEqual(len(self.launch_calls), 1)
        self.assertEqual([path.read_bytes() for path in retained_paths], retained_bytes)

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
        text_artifact = next(
            item
            for item in artifacts
            if item.relative_path == "proof/cases/case-256.txt"
        )
        self.assertEqual(text_artifact.media_type, "text/plain")
        self.assertEqual(text_artifact.encoding, "utf-8")
        binary_artifact = next(
            item
            for item in artifacts
            if item.relative_path == "nested/deeper/large.bin"
        )
        self.assertEqual(binary_artifact.media_type, "application/octet-stream")
        self.assertIsNone(binary_artifact.encoding)
        self.assertGreater(sum(item.size_bytes for item in artifacts), 8 * 1024 * 1024)

    def test_inventory_hashes_and_checks_utf8_in_one_authoritative_stream(self) -> None:
        valid = self.output / "result.txt"
        invalid = self.scratch / "diagnostic.txt"
        valid.write_bytes("valid UTF-8\n".encode("utf-8"))
        invalid.write_bytes(b"not UTF-8: \xff\n")
        read_counts = {valid: 0, invalid: 0}
        original_open = Path.open

        def counting_open(path: Path, *args, **kwargs):
            mode = args[0] if args else kwargs.get("mode", "r")
            if path in read_counts and mode == "rb":
                read_counts[path] += 1
            return original_open(path, *args, **kwargs)

        with patch.object(Path, "open", new=counting_open):
            artifacts = collect_complete_artifacts(self.output, self.scratch)

        by_origin = {
            (item.custody_root, item.relative_path): item for item in artifacts
        }
        self.assertEqual(read_counts, {valid: 1, invalid: 1})
        self.assertEqual(by_origin[("output", "result.txt")].encoding, "utf-8")
        self.assertIsNone(by_origin[("scratch", "diagnostic.txt")].encoding)
        self.assertEqual(
            by_origin[("output", "result.txt")].sha256,
            sha256_bytes(valid.read_bytes()),
        )
        self.assertEqual(
            by_origin[("scratch", "diagnostic.txt")].sha256,
            sha256_bytes(invalid.read_bytes()),
        )

    def test_inventory_rejects_hardlinks_instead_of_silently_omitting_them(
        self,
    ) -> None:
        first = self.output / "first.bin"
        second = self.output / "second.bin"
        first.write_bytes(b"same inode")
        os.link(first, second)
        with self.assertRaises(ProviderEffectUnknownError):
            collect_complete_artifacts(self.output, self.scratch)

    def test_only_top_level_terminal_envelopes_classify_attempt_failure(self) -> None:
        facts = _TopLevelFacts(2, model="gpt-5.6-sol", reasoning_effort="ultra")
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
        separate = _TopLevelFacts(2, model="gpt-5.6-sol", reasoning_effort="ultra")
        separate.observe({"method": "error", "params": {"message": "provider failed"}})
        self.assertEqual(separate.failure_detail, "codex_top_level_error")

    def test_formal_delegation_preserves_direct_parentage_and_rejects_depth_three(
        self,
    ) -> None:
        facts = _TopLevelFacts(2, model="gpt-5.6-sol", reasoning_effort="ultra")
        facts.register_root_thread("formal-root")
        facts.observe(
            {
                "method": "item/completed",
                "params": {
                    "threadId": "formal-root",
                    "item": {
                        "type": "collabAgentToolCall",
                        "tool": "spawnAgent",
                        "senderThreadId": "formal-root",
                        "receiverThreadIds": ["researcher"],
                    },
                },
            }
        )
        facts.observe(
            {
                "method": "item/completed",
                "params": {
                    "threadId": "researcher",
                    "item": {
                        "type": "collabAgentToolCall",
                        "tool": "spawnAgent",
                        "senderThreadId": "researcher",
                        "receiverThreadIds": ["leaf"],
                    },
                },
            }
        )
        facts.observe(
            {
                "method": "item/completed",
                "params": {
                    "threadId": "leaf",
                    "item": {
                        "type": "agentMessage",
                        "phase": "final_answer",
                        "text": "leaf result",
                    },
                },
            }
        )
        facts.observe(
            {
                "method": "item/completed",
                "params": {
                    "threadId": "researcher",
                    "item": {
                        "type": "collabAgentToolCall",
                        "tool": "wait",
                        "senderThreadId": "researcher",
                        "receiverThreadIds": ["leaf"],
                        "agentsStates": {
                            "leaf": {"status": "completed", "message": "leaf result"}
                        },
                    },
                },
            }
        )
        self.assertEqual(
            facts.descendant_final_messages,
            [("leaf", "researcher", "leaf result")],
        )
        facts.observe(
            {
                "method": "turn/completed",
                "params": {
                    "threadId": "leaf",
                    "turn": {"id": "leaf-turn", "status": "completed"},
                },
            }
        )
        self.assertIsNone(facts.turn_status)
        facts.observe(
            {
                "method": "item/completed",
                "params": {
                    "threadId": "leaf",
                    "item": {
                        "type": "collabAgentToolCall",
                        "tool": "spawnAgent",
                        "senderThreadId": "leaf",
                        "receiverThreadIds": ["depth-three"],
                    },
                },
            }
        )
        self.assertEqual(facts.failure_detail, "codex_delegation_depth_exceeded")

    def test_formal_delegation_rejects_cross_envelope_and_malformed_parentage(
        self,
    ) -> None:
        for tool in ("spawnAgent", "sendInput", "wait"):
            with self.subTest(tool=tool):
                facts = _TopLevelFacts(2, model="gpt-5.6-sol", reasoning_effort="ultra")
                facts.register_root_thread("formal-root")
                facts.observe(
                    {
                        "method": "item/completed",
                        "params": {
                            "threadId": "formal-root",
                            "item": {
                                "type": "collabAgentToolCall",
                                "tool": tool,
                                "senderThreadId": "forged-sender",
                                "receiverThreadIds": ["child"],
                            },
                        },
                    }
                )
                self.assertEqual(
                    facts.failure_detail,
                    "codex_delegation_parentage_conflict",
                )

        for receivers in ([], ["first", "second"], ["same", "same"]):
            with self.subTest(receivers=receivers):
                malformed = _TopLevelFacts(2, model="gpt-5.6-sol", reasoning_effort="ultra")
                malformed.register_root_thread("formal-root")
                malformed.observe(
                    {
                        "method": "item/completed",
                        "params": {
                            "threadId": "formal-root",
                            "item": {
                                "type": "collabAgentToolCall",
                                "tool": "spawnAgent",
                                "senderThreadId": "formal-root",
                                "receiverThreadIds": receivers,
                            },
                        },
                    },
                )
                self.assertEqual(
                    malformed.failure_detail,
                    "codex_delegation_parentage_malformed",
                )

        self_parent = _TopLevelFacts(2, model="gpt-5.6-sol", reasoning_effort="ultra")
        self_parent.register_root_thread("formal-root")
        self_parent.observe(
            {
                "method": "item/completed",
                "params": {
                    "threadId": "formal-root",
                    "item": {
                        "type": "collabAgentToolCall",
                        "tool": "spawnAgent",
                        "senderThreadId": "formal-root",
                        "receiverThreadIds": ["formal-root"],
                    },
                },
            }
        )
        self.assertEqual(
            self_parent.failure_detail,
            "codex_delegation_parentage_conflict",
        )

        conflicting = _TopLevelFacts(2, model="gpt-5.6-sol", reasoning_effort="ultra")
        conflicting.register_root_thread("formal-root")
        conflicting.observe(
            {
                "method": "item/completed",
                "params": {
                    "threadId": "formal-root",
                    "item": {
                        "type": "collabAgentToolCall",
                        "tool": "spawnAgent",
                        "senderThreadId": "formal-root",
                        "receiverThreadIds": ["child"],
                    },
                },
            }
        )
        conflicting.observe(
            {
                "method": "thread/started",
                "params": {
                    "thread": {
                        "id": "child",
                        "parentThreadId": "different-parent",
                    }
                },
            }
        )
        self.assertEqual(
            conflicting.failure_detail,
            "codex_delegation_parentage_conflict",
        )

    def test_formal_v2_activity_preserves_unphased_terminal_result_once(self) -> None:
        facts = _TopLevelFacts(2, model="gpt-6-astra", reasoning_effort="ultra")
        facts.register_root_thread("formal-root")
        activity = {"method": "item/completed", "params": {
            "threadId": "formal-root", "turnId": "root-turn", "item": {
                "type": "subAgentActivity", "id": "spawn-child", "kind": "started",
                "agentThreadId": "child", "agentPath": "/root/formal_child",
            }}}
        item = {"type": "agentMessage", "id": "child-final", "phase": None,
                "text": "native child result"}
        facts.observe(activity)
        facts.observe({"method": "item/completed", "params": {
            "threadId": "child", "turnId": "child-turn", "item": item}})
        self.assertEqual(facts.descendant_final_messages, [])
        terminal = {"method": "turn/completed", "params": {
            "threadId": "child", "turn": {"id": "child-turn", "status": "completed",
                "itemsView": "summary", "items": [item]}}}
        facts.observe(terminal)
        facts.observe(activity)
        facts.observe(terminal)
        facts.observe({"method": "item/completed", "params": {
            "threadId": "child", "turnId": "child-turn",
            "item": {**item, "phase": "final_answer"}}})
        facts.finalize_parentage()
        self.assertIsNone(facts.failure_detail)
        self.assertIsNone(facts.turn_status)
        self.assertEqual(facts.descendant_final_messages,
                         [("child", "formal-root", "native child result")])

    def test_formal_v2_failed_or_interrupted_turn_does_not_promote_partial_result(self) -> None:
        for status in ("failed", "interrupted"):
            with self.subTest(status=status):
                facts = _TopLevelFacts(2, model="gpt-6-astra", reasoning_effort="ultra")
                facts.register_root_thread("formal-root")
                facts.observe({"method": "item/completed", "params": {
                    "threadId": "formal-root", "item": {"type": "subAgentActivity",
                        "kind": "started", "agentThreadId": "child"}}})
                facts.observe({"method": "turn/completed", "params": {
                    "threadId": "child", "turn": {"id": "child-turn", "status": status,
                        "items": [{"type": "agentMessage", "phase": None,
                                   "text": "partial output"}]}}})
                facts.finalize_parentage()
                self.assertIsNone(facts.failure_detail)
                self.assertIsNone(facts.turn_status)
                self.assertEqual(facts.descendant_final_messages, [])

    def test_formal_v2_terminal_result_requires_resolved_native_parentage(self) -> None:
        for late_parentage in (False, True):
            with self.subTest(late_parentage=late_parentage):
                facts = _TopLevelFacts(2, model="gpt-6-astra", reasoning_effort="ultra")
                facts.register_root_thread("formal-root")
                facts.observe({"method": "turn/completed", "params": {
                    "threadId": "child", "turn": {"id": "child-turn", "status": "completed",
                        "items": [{"type": "agentMessage", "phase": None,
                                   "text": "result awaiting native parentage"}]}}})
                self.assertEqual(facts.descendant_final_messages, [])
                if late_parentage:
                    facts.observe({"method": "item/completed", "params": {
                        "threadId": "formal-root", "item": {"type": "subAgentActivity",
                            "kind": "started", "agentThreadId": "child"}}})
                facts.finalize_parentage()
                if late_parentage:
                    self.assertIsNone(facts.failure_detail)
                    self.assertEqual(facts.descendant_final_messages,
                                     [("child", "formal-root", "result awaiting native parentage")])
                else:
                    self.assertEqual(facts.failure_detail, "codex_delegation_parentage_unresolved")
                    self.assertEqual(facts.descendant_final_messages, [])

    def test_formal_v2_activity_retains_parentage_and_depth_failures(self) -> None:
        cases = (
            (("formal-root", None), "codex_delegation_parentage_malformed"),
            (("other-parent", "child"), "codex_delegation_parentage_conflict"),
            (("leaf", "too-deep"), "codex_delegation_depth_exceeded"),
        )
        for (parent, child), failure in cases:
            with self.subTest(failure=failure):
                facts = _TopLevelFacts(2, model="gpt-6-astra", reasoning_effort="ultra")
                facts.register_root_thread("formal-root")
                for parent_id, child_id in (("formal-root", "child"), ("child", "leaf"), (parent, child)):
                    facts.observe({"method": "item/completed", "params": {
                        "threadId": parent_id, "item": {"type": "subAgentActivity",
                            "kind": "started", "agentThreadId": child_id,
                            "agentPath": "/root/display-path-does-not-establish-parentage"}}})
                facts.finalize_parentage()
                self.assertEqual(facts.failure_detail, failure)

    def test_formal_delegation_defers_final_until_late_parentage_resolves(self) -> None:
        facts = _TopLevelFacts(2, model="gpt-5.6-sol", reasoning_effort="ultra")
        facts.register_root_thread("formal-root")
        facts.observe(
            {
                "method": "item/completed",
                "params": {
                    "threadId": "leaf",
                    "item": {
                        "type": "agentMessage",
                        "phase": "final_answer",
                        "text": "recoverable leaf result",
                    },
                },
            }
        )
        facts.observe(
            {
                "method": "thread/started",
                "params": {
                    "thread": {
                        "id": "leaf",
                        "parentThreadId": "researcher",
                    }
                },
            }
        )
        self.assertIsNone(facts.failure_detail)
        self.assertEqual(facts.descendant_final_messages, [])

        facts.observe(
            {
                "method": "item/completed",
                "params": {
                    "threadId": "formal-root",
                    "item": {
                        "type": "collabAgentToolCall",
                        "tool": "spawnAgent",
                        "senderThreadId": "formal-root",
                        "receiverThreadIds": ["researcher"],
                    },
                },
            }
        )
        facts.finalize_parentage()
        self.assertIsNone(facts.failure_detail)
        self.assertEqual(
            facts.descendant_final_messages,
            [("leaf", "researcher", "recoverable leaf result")],
        )

    def test_formal_delegation_classifies_still_unresolved_final_at_terminal(
        self,
    ) -> None:
        facts = _TopLevelFacts(2, model="gpt-5.6-sol", reasoning_effort="ultra")
        facts.register_root_thread("formal-root")
        facts.observe(
            {
                "method": "item/completed",
                "params": {
                    "threadId": "unmapped-child",
                    "item": {
                        "type": "agentMessage",
                        "phase": "final_answer",
                        "text": "result awaiting exact parentage",
                    },
                },
            }
        )
        self.assertIsNone(facts.failure_detail)
        facts.finalize_parentage()
        self.assertEqual(
            facts.failure_detail,
            "codex_delegation_parentage_unresolved",
        )

    def test_real_detached_worker_runs_fake_app_server_and_retains_nested_error(self) -> None:
        self._assert_real_worker_model("gpt-5.6-sol")

    def test_real_astra_worker_uses_bound_model_for_thread_and_turn(self) -> None:
        self._assert_real_worker_model("gpt-6-astra")

    def test_real_release_bound_worker_uses_synthetic_future_model(self) -> None:
        binding = self._release_model_fixture()
        self.spec = self._release_spec(binding)
        self._assert_real_worker_model(binding.model, model_binding=binding)

    def test_real_release_bound_worker_preserves_distinct_configured_efforts(self) -> None:
        binding = self._release_model_fixture(reasoning_effort="max", helper_reasoning_effort="ultra")
        self.spec = self._release_spec(binding)
        self._assert_real_worker_model(binding.model, model_binding=binding)

    def _assert_real_worker_model(
        self, model: str, *, model_binding: CodexReleaseModelBinding | None = None,
    ) -> None:
        self.spec = replace(self.spec, model_profile=model)
        fake_server = self.root / "fake_app_server.py"
        fake_server.write_text(
            """
import json
import os
import pathlib
import sys

model = json.loads(next(value.split("=", 1)[1] for value in sys.argv[1:] if value.startswith("model=")))
root_effort = json.loads(next(value.split("=", 1)[1] for value in sys.argv[1:] if value.startswith("model_reasoning_effort=")))
helper_effort = json.loads(next(value.split("=", 1)[1] for value in sys.argv[1:] if value.startswith("agents.default_subagent_reasoning_effort=")))
assert os.environ.get("CODEX_RH_ROOT_REASONING_EFFORT") == root_effort
assert os.environ.get("CODEX_RH_HELPER_REASONING_EFFORT") == helper_effort
for line in sys.stdin:
    request = json.loads(line)
    method = request.get("method")
    if method == "initialize":
        result = {"codexHome": "protected", "platformFamily": "test", "platformOs": "test", "userAgent": "fake", "rhUltraEffortPolicy": "explicit_catalog_mapping_no_fallback_v1", "rhReasoningPolicy": {"rootEffort": root_effort, "helperEffort": helper_effort}}
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
    elif method == "thread/start":
        assert request["params"]["model"] == model
        assert request["params"]["allowProviderModelFallback"] is False
        assert request["params"]["config"]["agents.default_subagent_reasoning_effort"] == helper_effort
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": {"thread": {"id": "thread-1"}}}), flush=True)
    elif method == "turn/start":
        assert request["params"]["model"] == model
        assert request["params"]["effort"] == root_effort
        bootstrap = json.loads(request["params"]["input"][0]["text"])
        output = pathlib.Path(bootstrap["output_root"]) / "worker" / "result.txt"
        scratch = pathlib.Path(bootstrap["scratch_root"]) / "worker" / "trace.txt"
        output.parent.mkdir(parents=True, exist_ok=True)
        scratch.parent.mkdir(parents=True, exist_ok=True)
        output.write_text("result", encoding="utf-8")
        scratch.write_text("trace", encoding="utf-8")
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": {"turn": {"id": "turn-1"}}}), flush=True)
        print(json.dumps({"method": "item/completed", "params": {"threadId": "thread-1", "turnId": "turn-1", "item": {"type": "mcpToolCall", "status": "failed", "error": {"message": "handled"}}}}), flush=True)
        print(json.dumps({"method": "item/completed", "params": {"threadId": "thread-1", "turnId": "turn-1", "item": {"type": "collabAgentToolCall", "tool": "spawnAgent", "senderThreadId": "thread-1", "receiverThreadIds": ["researcher"]}}}), flush=True)
        print(json.dumps({"method": "item/completed", "params": {"threadId": "researcher", "turnId": "researcher-turn", "item": {"type": "collabAgentToolCall", "tool": "spawnAgent", "senderThreadId": "researcher", "receiverThreadIds": ["leaf"]}}}), flush=True)
        print(json.dumps({"method": "item/completed", "params": {"threadId": "leaf", "turnId": "leaf-turn", "item": {"type": "agentMessage", "phase": "final_answer", "text": "leaf result"}}}), flush=True)
        print(json.dumps({"method": "turn/completed", "params": {"threadId": "leaf", "turn": {"id": "leaf-turn", "status": "completed"}}}), flush=True)
        print(json.dumps({"method": "item/completed", "params": {"threadId": "researcher", "turnId": "researcher-turn", "item": {"type": "collabAgentToolCall", "tool": "wait", "senderThreadId": "researcher", "receiverThreadIds": ["leaf"], "agentsStates": {"leaf": {"status": "completed", "message": "leaf result"}}}}}), flush=True)
        print(json.dumps({"method": "item/completed", "params": {"threadId": "researcher", "turnId": "researcher-turn", "item": {"type": "agentMessage", "phase": "final_answer", "text": "researcher synthesis"}}}), flush=True)
        print(json.dumps({"method": "item/completed", "params": {"threadId": "thread-1", "turnId": "turn-1", "item": {"type": "collabAgentToolCall", "tool": "wait", "senderThreadId": "thread-1", "receiverThreadIds": ["researcher"], "agentsStates": {"researcher": {"status": "completed", "message": "researcher synthesis"}}}}}), flush=True)
        print(json.dumps({"method": "item/completed", "params": {"threadId": "thread-1", "turnId": "turn-1", "item": {"type": "agentMessage", "phase": "final_answer", "text": "finished"}}}), flush=True)
        print(json.dumps({"method": "turn/completed", "params": {"threadId": "thread-1", "turn": {"id": "turn-1", "status": "completed"}}}), flush=True)
""".lstrip(),
            encoding="utf-8",
        )
        # This fake verifies the worker's native process contract; actual native
        # mapping and HTTP behavior require separate installed-runtime evidence.
        fake_server.write_text("#!" + sys.executable + "\n" + fake_server.read_text(), encoding="utf-8")
        fake_server.chmod(0o700)
        provider = self._provider(
            executable=str(fake_server),
            model_catalog_path=self.model_catalog if model_binding is None else model_binding.catalog_path,
            model_binding=model_binding,
        )
        state = self._write_real_worker_state(
            provider.build_argv(self._launch_request(self.spec)), model_binding=model_binding,
        )
        completed = self._run_real_worker(state)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        terminal = json.loads((state / "completion.json").read_text(encoding="utf-8"))
        observation = ProviderObservation.from_dict(terminal["observation"])
        self.assertEqual(observation.state, ProviderState.SUCCEEDED)
        origins = {
            (item.custody_root, item.relative_path) for item in observation.artifacts
        }
        self.assertIn(("output", "worker/result.txt"), origins)
        self.assertIn(("scratch", "worker/trace.txt"), origins)
        self.assertIn(("output", "provider-final-message.txt"), origins)
        self.assertIn(("output", "provider-descendant-final-000001.txt"), origins)
        self.assertIn(("output", "provider-descendant-final-000002.txt"), origins)
        self.assertIn(("scratch", "app-server-events.jsonl"), origins)
        self.assertIn(("scratch", "app-server-stderr.log"), origins)
        self.assertEqual(
            (self.output / "provider-final-message.txt").read_text(encoding="utf-8"),
            "finished",
        )
        leaf = (self.output / "provider-descendant-final-000001.txt").read_text(
            encoding="utf-8"
        )
        researcher = (
            self.output / "provider-descendant-final-000002.txt"
        ).read_text(encoding="utf-8")
        self.assertIn('child_thread_id="leaf"', leaf)
        self.assertIn('parent_thread_id="researcher"', leaf)
        self.assertTrue(leaf.endswith("leaf result"))
        self.assertIn('child_thread_id="researcher"', researcher)
        self.assertIn('parent_thread_id="thread-1"', researcher)
        self.assertTrue(researcher.endswith("researcher synthesis"))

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
        fake_server.write_text("#!" + sys.executable + "\n" + fake_server.read_text(), encoding="utf-8")
        fake_server.chmod(0o700)
        provider = self._provider(executable=str(fake_server))
        state = self._write_real_worker_state(provider.build_argv(self.launch_request))
        completed = self._run_real_worker(state)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertFalse((state / "worker-error.json").exists())
        terminal = json.loads((state / "completion.json").read_text(encoding="utf-8"))
        observation = ProviderObservation.from_dict(terminal["observation"])
        self.assertEqual(observation.state, ProviderState.FAILED)
        self.assertEqual(observation.detail_code, "codex_top_level_error")
        origins = {
            (item.custody_root, item.relative_path) for item in observation.artifacts
        }
        self.assertIn(("scratch", "app-server-events.jsonl"), origins)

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
