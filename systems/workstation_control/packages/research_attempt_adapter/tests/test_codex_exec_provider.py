from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path

from systems.workstation_control.packages.research_attempt_adapter import (
    AttemptIntent,
    AttemptJournal,
    CancellationPolicy,
    CodexExecProvider,
    ContractError,
    EnforcementLevel,
    ExecutionPolicyRequirements,
    FakeSourceVerifier,
    LaunchRequest,
    NetworkPolicy,
    ProviderRequest,
    ProviderRejectedError,
    ProviderExecutionSpec,
    ProviderEffectUnknownError,
    PromptMeasurementProfile,
    PromptTransport,
    ProviderState,
    ResearchAttemptAdapter,
    ResourceEnforcementReport,
    ResourceRequest,
    SandboxPolicy,
    StagedInputAttachment,
    sha256_file,
)


def _digest(character: str) -> str:
    return character * 64


class _CapturedStdin:
    def __init__(self) -> None:
        self.value = b""

    def write(self, value: bytes) -> int:
        self.value += value
        return len(value)

    def close(self) -> None:
        return None


class _StubProcess:
    def __init__(self) -> None:
        self.pid = 4321
        self.stdin = _CapturedStdin()
        self.returncode = 0
        self.terminated = False

    def wait(self, timeout=None):
        return self.returncode

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def kill(self):
        self.terminated = True
        self.returncode = -9


class CodexExecProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.work = self.root / "work"
        self.work.mkdir()
        self.prompt = self.root / "prompt.txt"
        self.prompt.write_text("bounded prompt\n", encoding="utf-8")
        self.output = self.root / "outputs" / "rat-codex"
        self.input_staging_root = self.root / "input-stages" / "rat-codex"
        self.input_staging_root.mkdir(parents=True)
        capability_provider = CodexExecProvider(environment={})
        capability = capability_provider.input_capability(
            "codex-provider.v1",
            "gpt-5.6-sol",
        )
        self.intent = AttemptIntent(
            intent_id="intent.codex.work-unit-a",
            intent_digest=_digest("1"),
            project_id="project-codex",
            project_digest=_digest("2"),
            mission_id="mission-codex",
            mission_digest=_digest("3"),
            branch_id="branch-codex",
            branch_digest=_digest("4"),
            strategy_id="strategy-codex",
            strategy_digest=_digest("5"),
            session_id="session-codex",
            session_digest=_digest("6"),
            context_id="context-codex",
            context_digest=_digest("7"),
            semantic_work_unit_id="work-unit-codex",
            semantic_work_unit_digest=_digest("8"),
            configuration_id="configuration-codex",
            configuration_digest=_digest("9"),
            coordination_id="coordination-codex",
            coordination_digest=_digest("a"),
            authorization_id="authorization-codex",
            authorization_digest=_digest("b"),
            source_commit="c" * 40,
            source_digest=_digest("d"),
            provider_id="codex_exec",
            provider_profile="codex-provider.v1",
            model_profile="gpt-5.6-sol",
            reasoning_effort="ultra",
            sandbox_policy=SandboxPolicy.READ_ONLY,
            resource_request=ResourceRequest(
                vcpu=2,
                memory_mb=1024,
                disk_mb=2048,
                timeout_seconds=10,
                max_output_bytes=1024 * 1024,
            ),
            allowed_tools=("read_fixture",),
            network_policy=NetworkPolicy.DENIED,
            network_allowlist=(),
            cancellation_policy=CancellationPolicy(),
            execution_policy_requirements=ExecutionPolicyRequirements(
                resource_minimum=EnforcementLevel.UNSUPPORTED,
                tool_minimum=EnforcementLevel.UNSUPPORTED,
                network_minimum=EnforcementLevel.UNSUPPORTED,
                sandbox_minimum=EnforcementLevel.HARD,
            ),
            execution_policy_sha256=_digest("e"),
            context_composition_policy_sha256=_digest("f"),
            provider_input_capability_sha256=capability.digest,
            source_attachments=(),
            working_directory=str(self.work),
            prompt_path=str(self.prompt),
            prompt_digest=sha256_file(self.prompt),
            output_root=str(self.root / "outputs"),
        )
        self.prompt_bytes = self.prompt.read_bytes()
        assessment_adapter = ResearchAttemptAdapter(
            AttemptJournal(self.root / "assessment.sqlite"),
            [capability_provider],
            source_verifier=FakeSourceVerifier(),
        )
        self.assessment = assessment_adapter.assess_prompt_bytes(
            self.intent.provider_id,
            self.intent.provider_profile,
            self.intent.model_profile,
            self.intent.prompt_digest,
            self.prompt_bytes,
        )
        self.assessment.verify_issued()
        self.execution_spec = ProviderExecutionSpec(
            binding_digest=self.intent.binding_digest,
            provider_id=self.intent.provider_id,
            provider_profile=self.intent.provider_profile,
            model_profile=self.intent.model_profile,
            reasoning_effort=self.intent.reasoning_effort,
            sandbox_policy=self.intent.sandbox_policy,
            resource_request=self.intent.resource_request,
            allowed_tools=self.intent.allowed_tools,
            network_policy=self.intent.network_policy,
            network_allowlist=self.intent.network_allowlist,
            cancellation_policy=self.intent.cancellation_policy,
            execution_policy_requirements=(
                self.intent.execution_policy_requirements
            ),
            execution_policy_sha256=self.intent.execution_policy_sha256,
            provider_input_capability_sha256=(
                self.intent.provider_input_capability_sha256
            ),
            working_directory=self.intent.working_directory,
            prompt_digest=self.intent.prompt_digest,
            prompt_byte_length=len(self.prompt_bytes),
            prompt_input_assessment_sha256=self.assessment.digest,
            output_directory=str(self.output),
            input_staging_root=str(self.input_staging_root),
            staged_attachments=(),
        )
        self.request = LaunchRequest(
            attempt_id="rat-codex",
            chain_id="rac-codex",
            attempt_sequence=1,
            fence_id="fence-codex",
            execution_spec=self.execution_spec,
            prompt_bytes=self.prompt_bytes,
            prompt_digest=self.intent.prompt_digest,
            prompt_byte_length=len(self.prompt_bytes),
            prompt_input_assessment=self.assessment,
        )

    def _provider_request(self, *, provider_ref: str | None = None) -> ProviderRequest:
        return ProviderRequest(
            attempt_id=self.request.attempt_id,
            provider_ref=(
                provider_ref or f"codex-exec:{self.request.attempt_id}"
            ),
            binding_digest=self.execution_spec.binding_digest,
            provider_execution_spec_sha256=self.execution_spec.digest,
            prompt_digest=self.request.prompt_digest,
            prompt_byte_length=self.request.prompt_byte_length,
            prompt_input_assessment_sha256=self.assessment.digest,
            output_directory=self.execution_spec.output_directory,
            input_staging_root=self.execution_spec.input_staging_root,
            staged_attachments=self.execution_spec.staged_attachments,
        )

    def _finalize_jsonl_events(
        self,
        events: tuple[dict[str, object], ...],
        *,
        exit_code: int = 0,
    ) -> tuple[CodexExecProvider, dict[str, object]]:
        self.output.mkdir(parents=True)
        (self.output / "codex-exec.jsonl").write_text(
            "".join(json.dumps(event, sort_keys=True) + "\n" for event in events),
            encoding="utf-8",
        )
        (self.output / "stderr.log").write_text("", encoding="utf-8")
        provider = CodexExecProvider(executable="codex-test", environment={})
        provider._requests[self.request.attempt_id] = self.request  # noqa: SLF001
        provider._finalize(  # noqa: SLF001
            self.request.attempt_id,
            exit_code,
        )
        completion = json.loads(
            (self.output / "completion.json").read_text(encoding="utf-8")
        )
        return provider, completion

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_argv_is_noninteractive_ephemeral_and_read_only(self) -> None:
        provider = CodexExecProvider(executable="codex-test", environment={})
        argv = provider.build_argv(self.request)
        self.assertEqual(argv[:2], ["codex-test", "exec"])
        self.assertEqual(argv[2], "-")
        self.assertIn("--json", argv)
        self.assertIn("--ephemeral", argv)
        sandbox = argv.index("--sandbox")
        self.assertEqual(argv[sandbox + 1], "read-only")
        model = argv.index("--model")
        self.assertEqual(argv[model + 1], "gpt-5.6-sol")
        config_values = [
            argv[index + 1]
            for index, value in enumerate(argv[:-1])
            if value == "--config"
        ]
        self.assertEqual(
            config_values,
            ['model_provider="openai"', 'model_reasoning_effort="ultra"'],
        )
        disable_values = [
            argv[index + 1]
            for index, value in enumerate(argv[:-1])
            if value == "--disable"
        ]
        self.assertEqual(disable_values, ["multi_agent", "multi_agent_v2"])
        self.assertNotIn("--profile", argv)
        self.assertIn("--strict-config", argv)
        self.assertIn("--ignore-user-config", argv)
        self.assertIn("--ignore-rules", argv)
        cwd = argv.index("-C")
        self.assertEqual(argv[cwd + 1], str(self.work))
        output = argv.index("--output-last-message")
        self.assertEqual(argv[output + 1], str(self.output / "final-message.txt"))
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", argv)
        self.assertNotIn("--add-dir", argv)

    def test_wrong_codex_model_or_reasoning_effort_is_rejected_before_process(self) -> None:
        calls = []
        provider = CodexExecProvider(
            executable="codex-test",
            environment={},
            popen_factory=lambda *args, **kwargs: calls.append((args, kwargs)),
        )
        for field, value in (
            ("model_profile", "gpt-5.6"),
            ("reasoning_effort", "high"),
        ):
            with self.subTest(field=field):
                spec = replace(self.execution_spec, **{field: value})
                with self.assertRaises(ProviderRejectedError) as raised:
                    provider._require_execution_spec_policy(spec)  # noqa: SLF001
                self.assertEqual(
                    raised.exception.code,
                    "codex_cognitive_policy_mismatch",
                )
        with self.assertRaises(ProviderRejectedError) as wrong_model:
            provider.input_capability("codex-provider.v1", "gpt-5.6")
        self.assertEqual(
            wrong_model.exception.code,
            "codex_cognitive_policy_mismatch",
        )
        self.assertEqual(calls, [])
        self.assertFalse(self.output.exists())

    def test_fixed_input_capability_is_conservative_and_digest_stable(self) -> None:
        provider = CodexExecProvider(executable="codex-test", environment={})
        capability = provider.input_capability(
            "codex-provider.v1",
            "gpt-5.6-sol",
        )
        self.assertEqual(capability.max_prompt_bytes, 262_144)
        self.assertEqual(capability.prompt_transport, PromptTransport.STDIN_PROMPT)
        self.assertEqual(
            capability.prompt_measurement_profile,
            PromptMeasurementProfile.UTF8_BYTES_V1,
        )
        self.assertEqual(capability.max_prompt_units, 262_144)
        self.assertIsNone(capability.qualification_receipt_sha256)
        self.assertEqual(capability.max_attachment_count, 0)
        self.assertEqual(capability.max_attachment_bytes, 0)
        self.assertEqual(
            capability.supported_media_types,
            ("application/json", "application/x-ndjson", "text/plain"),
        )
        self.assertEqual(capability.supported_encodings, ("utf-8",))
        self.assertFalse(capability.binary_encoding_supported)
        self.assertFalse(capability.staged_input_supported)
        self.assessment.verify_issued()
        self.assertTrue(self.assessment.fits)
        self.assertEqual(
            capability.digest,
            provider.input_capability(
                "codex-provider.v1",
                "gpt-5.6-sol",
            ).digest,
        )
        with self.assertRaises(ProviderRejectedError) as unsupported:
            provider.input_capability("caller-profile", "gpt-5.6-sol")
        self.assertEqual(
            unsupported.exception.code,
            "codex_provider_profile_unsupported",
        )

    def test_prompt_assessment_is_exact_and_oversize_is_not_fit(self) -> None:
        provider = CodexExecProvider(executable="codex-test", environment={})
        exact = provider.assess_prompt(
            self.intent.provider_profile,
            self.intent.model_profile,
            self.intent.prompt_digest,
            self.prompt_bytes,
        )
        self.assertEqual(exact, self.assessment)
        with self.assertRaises(ContractError) as raw:
            exact.verify_issued()
        self.assertEqual(raw.exception.code, "prompt_input_assessment_not_issued")
        self.assertTrue(exact.fits)
        oversized = b"x" * 262_145
        assessed = provider.assess_prompt(
            self.intent.provider_profile,
            self.intent.model_profile,
            hashlib.sha256(oversized).hexdigest(),
            oversized,
        )
        self.assertFalse(assessed.fits)
        self.assertEqual(assessed.measured_units, len(oversized))

    def test_prompt_assessment_rejects_invalid_utf8_and_digest(self) -> None:
        provider = CodexExecProvider(executable="codex-test", environment={})
        with self.assertRaises(ProviderRejectedError) as digest:
            provider.assess_prompt(
                self.intent.provider_profile,
                self.intent.model_profile,
                self.intent.prompt_digest,
                b"different",
            )
        self.assertEqual(digest.exception.code, "codex_prompt_mismatch")
        invalid = b"\xff"
        with self.assertRaises(ContractError) as encoding:
            provider.assess_prompt(
                self.intent.provider_profile,
                self.intent.model_profile,
                hashlib.sha256(invalid).hexdigest(),
                invalid,
            )
        self.assertEqual(encoding.exception.code, "prompt_measurement_unavailable")

    def test_forged_prompt_assessment_never_reaches_popen(self) -> None:
        forged = replace(
            self.assessment,
            measured_units=self.assessment.measured_units + 1,
        )
        spec = replace(
            self.execution_spec,
            prompt_input_assessment_sha256=forged.digest,
        )
        calls = []
        with self.assertRaises(ContractError) as raised:
            replace(
                self.request,
                execution_spec=spec,
                prompt_input_assessment=forged,
            )
        self.assertEqual(
            raised.exception.code,
            "prompt_input_assessment_not_issued",
        )
        self.assertEqual(calls, [])

    def test_oversized_launch_request_has_zero_filesystem_or_process_effect(self) -> None:
        oversized = b"x" * 262_145
        digest = hashlib.sha256(oversized).hexdigest()
        provider = CodexExecProvider(executable="codex-test", environment={})
        issued = provider.assess_prompt(
            self.intent.provider_profile,
            self.intent.model_profile,
            digest,
            oversized,
        )
        self.assertFalse(issued.fits)
        forged = replace(issued, fits=True)
        spec = replace(
            self.execution_spec,
            prompt_digest=digest,
            prompt_byte_length=len(oversized),
            prompt_input_assessment_sha256=forged.digest,
        )
        calls = []
        provider = CodexExecProvider(
            executable="codex-test",
            environment={},
            popen_factory=lambda *args, **kwargs: calls.append((args, kwargs)),
        )
        with self.assertRaises(ContractError) as raised:
            LaunchRequest(
                attempt_id=self.request.attempt_id,
                chain_id=self.request.chain_id,
                attempt_sequence=self.request.attempt_sequence,
                fence_id=self.request.fence_id,
                execution_spec=spec,
                prompt_bytes=oversized,
                prompt_digest=digest,
                prompt_byte_length=len(oversized),
                prompt_input_assessment=forged,
            )
        self.assertEqual(
            raised.exception.code,
            "prompt_input_assessment_not_issued",
        )
        self.assertEqual(calls, [])
        self.assertFalse(self.output.exists())

    def test_codex_artifact_encoding_and_structured_shapes_fail_closed(self) -> None:
        invalid_utf8 = self.root / "invalid.txt"
        invalid_utf8.write_bytes(b"\xff")
        with self.assertRaises(ProviderEffectUnknownError) as encoding:
            CodexExecProvider._validate_artifact_payload(  # noqa: SLF001
                invalid_utf8,
                media_type="text/plain",
            )
        self.assertEqual(encoding.exception.code, "codex_artifact_encoding_invalid")

        invalid_json = self.root / "invalid.json"
        invalid_json.write_text("[]", encoding="utf-8")
        with self.assertRaises(ProviderEffectUnknownError) as json_shape:
            CodexExecProvider._validate_artifact_payload(  # noqa: SLF001
                invalid_json,
                media_type="application/json",
            )
        self.assertEqual(json_shape.exception.code, "codex_artifact_shape_invalid")

        invalid_jsonl = self.root / "invalid.jsonl"
        invalid_jsonl.write_text("{}\n[]\n", encoding="utf-8")
        with self.assertRaises(ProviderEffectUnknownError) as jsonl_shape:
            CodexExecProvider._validate_artifact_payload(  # noqa: SLF001
                invalid_jsonl,
                media_type="application/x-ndjson",
            )
        self.assertEqual(jsonl_shape.exception.code, "codex_artifact_shape_invalid")

    def test_codex_argv_never_exposes_staging_root_and_launch_rejects_it(self) -> None:
        staged = []
        for logical_name, body, media_type in (
            ("a.txt", b"a\n", "text/plain"),
            ("nested/b.json", b"{}\n", "application/json"),
        ):
            staged_path = self.input_staging_root.joinpath(*logical_name.split("/"))
            staged_path.parent.mkdir(parents=True, exist_ok=True)
            staged_path.write_bytes(body)
            staged.append(
                StagedInputAttachment(
                    logical_name=logical_name,
                    staged_path=str(staged_path),
                    sha256=sha256_file(staged_path),
                    byte_length=len(body),
                    media_type=media_type,
                    encoding="utf-8",
                )
            )
        execution_spec = replace(
            self.execution_spec,
            staged_attachments=tuple(staged),
        )
        request = replace(
            self.request,
            execution_spec=execution_spec,
        )
        provider = CodexExecProvider(executable="codex-test", environment={})
        argv = provider.build_argv(request)
        self.assertNotIn("--add-dir", argv)
        self.assertNotIn(str(self.input_staging_root), argv)

        launch_calls = []
        provider = CodexExecProvider(
            executable="codex-test",
            environment={},
            popen_factory=lambda *args, **kwargs: launch_calls.append((args, kwargs)),
        )
        with self.assertRaises(ProviderRejectedError) as raised:
            provider.launch(request)
        self.assertEqual(raised.exception.code, "codex_input_capability_mismatch")
        self.assertEqual(launch_calls, [])

    def test_enforcement_report_is_honest_and_meets_explicit_minima(self) -> None:
        provider = CodexExecProvider(executable="codex-test", environment={})
        report = provider.enforcement_report(self.execution_spec)
        self.assertEqual(report.vcpu, EnforcementLevel.UNSUPPORTED)
        self.assertEqual(report.memory_mb, EnforcementLevel.UNSUPPORTED)
        self.assertEqual(report.disk_mb, EnforcementLevel.UNSUPPORTED)
        self.assertEqual(report.timeout_seconds, EnforcementLevel.BEST_EFFORT)
        self.assertEqual(report.max_output_bytes, EnforcementLevel.BEST_EFFORT)
        self.assertEqual(report.tool_policy, EnforcementLevel.UNSUPPORTED)
        self.assertEqual(report.network_policy, EnforcementLevel.UNSUPPORTED)
        self.assertTrue(report.sandbox_enforced)
        self.assertTrue(
            self.execution_spec.execution_policy_requirements.is_satisfied_by(report)
        )

    def test_enforcement_report_rejects_untyped_levels(self) -> None:
        with self.assertRaises(ContractError) as raised:
            ResourceEnforcementReport(
                provider_id="codex_exec",
                provider_profile="codex-provider.v1",
                vcpu="unsupported",  # type: ignore[arg-type]
                memory_mb=EnforcementLevel.UNSUPPORTED,
                disk_mb=EnforcementLevel.UNSUPPORTED,
                timeout_seconds=EnforcementLevel.BEST_EFFORT,
                max_output_bytes=EnforcementLevel.BEST_EFFORT,
                tool_policy=EnforcementLevel.UNSUPPORTED,
                network_policy=EnforcementLevel.UNSUPPORTED,
                sandbox_policy=SandboxPolicy.READ_ONLY,
                sandbox_enforced=True,
            )
        self.assertEqual(raised.exception.code, "invalid_enforcement_report")

    def test_launch_uses_exact_cwd_paths_stdin_and_no_shell(self) -> None:
        calls = []
        process = _StubProcess()

        def popen(argv, **kwargs):
            calls.append((argv, kwargs))
            return process

        provider = CodexExecProvider(
            executable="codex-test",
            environment={"PATH": "safe", "SECRET_TOKEN": "not-forwarded"},
            popen_factory=popen,
        )
        observation = provider.launch(self.request)
        self.assertEqual(observation.state, ProviderState.RUNNING)
        self.assertEqual(len(calls), 1)
        argv, kwargs = calls[0]
        self.assertEqual(kwargs["cwd"], str(self.work))
        self.assertFalse(kwargs["shell"])
        self.assertEqual(kwargs["env"], {"PATH": "safe"})
        self.assertEqual(process.stdin.value, self.prompt.read_bytes())
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", argv)
        for _ in range(100):
            if (self.output / "completion.json").is_file():
                break
            time.sleep(0.005)
        reconciled = provider.reconcile(
            ProviderRequest(
                attempt_id=self.request.attempt_id,
                provider_ref=observation.provider_ref,
                binding_digest=self.execution_spec.binding_digest,
                provider_execution_spec_sha256=self.execution_spec.digest,
                prompt_digest=self.request.prompt_digest,
                prompt_byte_length=self.request.prompt_byte_length,
                prompt_input_assessment_sha256=self.assessment.digest,
                output_directory=self.execution_spec.output_directory,
                input_staging_root=self.execution_spec.input_staging_root,
                staged_attachments=self.execution_spec.staged_attachments,
            )
        )
        self.assertEqual(reconciled.state, ProviderState.SUCCEEDED)
        artifact_contracts = {
            artifact.name: (artifact.media_type, artifact.encoding)
            for artifact in reconciled.artifacts
        }
        self.assertEqual(
            artifact_contracts,
            {
                "codex_jsonl": ("application/x-ndjson", "utf-8"),
                "process_record": ("application/json", "utf-8"),
                "stderr": ("text/plain", "utf-8"),
            },
        )
        process_metadata = (self.output / "process.json").read_text(encoding="utf-8")
        self.assertNotIn("bounded prompt", process_metadata)
        self.assertNotIn(str(self.prompt), process_metadata)
        metadata = json.loads(process_metadata)

        def keys(value):
            if isinstance(value, dict):
                for key, child in value.items():
                    yield key
                    yield from keys(child)
            elif isinstance(value, list):
                for child in value:
                    yield from keys(child)

        forbidden = {
            "attempt_intent",
            "logical_cas_path",
            "prompt_bytes",
            "prompt_path",
            "source_attachments",
            "source_path",
        }
        self.assertTrue(forbidden.isdisjoint(set(keys(metadata))))
        self.assertNotIn("--add-dir", metadata["argv"])

    def test_default_windows_executable_is_shell_false_compatible(self) -> None:
        provider = CodexExecProvider(environment={})
        if os.name == "nt":
            self.assertIn(
                Path(provider.executable).name.casefold(),
                {"codex.cmd", "codex.exe"},
            )
        self.assertEqual(
            CodexExecProvider(executable="codex-test", environment={}).executable,
            "codex-test",
        )

    def test_restart_without_completion_is_unknown_not_relaunched(self) -> None:
        self.output.mkdir(parents=True)
        process_payload = {
            "schema": "wc.research_attempt_codex_process.v4",
            "attempt_id": self.request.attempt_id,
            "binding_digest": self.execution_spec.binding_digest,
            "provider_execution_spec_sha256": self.execution_spec.digest,
            "prompt_digest": self.request.prompt_digest,
            "prompt_byte_length": self.request.prompt_byte_length,
            "prompt_input_assessment_sha256": self.assessment.digest,
            "provider_ref": f"codex-exec:{self.request.attempt_id}",
            "pid": 999999,
            "cwd": str(self.work),
            "output_directory": str(self.output),
            "argv": CodexExecProvider(
                executable="codex-test",
                environment={},
            ).build_argv(self.request),
            "model_provider": "openai",
            "model_profile": "gpt-5.6-sol",
            "reasoning_effort": "ultra",
            "multi_agent_enabled": False,
            "input_staging_root": self.execution_spec.input_staging_root,
            "staged_attachments": [],
        }
        import json

        (self.output / "process.json").write_text(
            json.dumps(process_payload), encoding="utf-8"
        )
        launch_calls = []

        def forbidden_popen(*args, **kwargs):
            launch_calls.append((args, kwargs))
            raise AssertionError("restart must not launch")

        provider = CodexExecProvider(popen_factory=forbidden_popen)
        observation = provider.reconcile(
            ProviderRequest(
                attempt_id=self.request.attempt_id,
                provider_ref=process_payload["provider_ref"],
                binding_digest=self.execution_spec.binding_digest,
                provider_execution_spec_sha256=self.execution_spec.digest,
                prompt_digest=self.request.prompt_digest,
                prompt_byte_length=self.request.prompt_byte_length,
                prompt_input_assessment_sha256=self.assessment.digest,
                output_directory=str(self.output),
                input_staging_root=self.execution_spec.input_staging_root,
                staged_attachments=self.execution_spec.staged_attachments,
            )
        )
        self.assertEqual(observation.state, ProviderState.UNKNOWN)
        self.assertEqual(launch_calls, [])

    def test_restart_prompt_binding_and_process_schema_tamper_fail_closed(self) -> None:
        self.output.mkdir(parents=True)
        base = {
            "schema": "wc.research_attempt_codex_process.v4",
            "attempt_id": self.request.attempt_id,
            "binding_digest": self.execution_spec.binding_digest,
            "provider_execution_spec_sha256": self.execution_spec.digest,
            "prompt_digest": self.request.prompt_digest,
            "prompt_byte_length": self.request.prompt_byte_length,
            "prompt_input_assessment_sha256": self.assessment.digest,
            "provider_ref": f"codex-exec:{self.request.attempt_id}",
            "pid": 999999,
            "cwd": str(self.work),
            "output_directory": str(self.output),
            "argv": CodexExecProvider(
                executable="codex-test",
                environment={},
            ).build_argv(self.request),
            "model_provider": "openai",
            "model_profile": "gpt-5.6-sol",
            "reasoning_effort": "ultra",
            "multi_agent_enabled": False,
            "input_staging_root": self.execution_spec.input_staging_root,
            "staged_attachments": [],
        }
        request = ProviderRequest(
            attempt_id=self.request.attempt_id,
            provider_ref=base["provider_ref"],
            binding_digest=self.execution_spec.binding_digest,
            provider_execution_spec_sha256=self.execution_spec.digest,
            prompt_digest=self.request.prompt_digest,
            prompt_byte_length=self.request.prompt_byte_length,
            prompt_input_assessment_sha256=self.assessment.digest,
            output_directory=str(self.output),
            input_staging_root=self.execution_spec.input_staging_root,
            staged_attachments=(),
        )
        mutations = (
            ("schema", "wc.research_attempt_codex_process.v1"),
            ("prompt_digest", _digest("0")),
            ("prompt_byte_length", self.request.prompt_byte_length + 1),
            ("prompt_input_assessment_sha256", _digest("1")),
            ("multi_agent_enabled", True),
            (
                "argv",
                [
                    item
                    for item in base["argv"]
                    if item not in {"multi_agent", "multi_agent_v2"}
                ],
            ),
        )
        for field, value in mutations:
            with self.subTest(field=field):
                payload = dict(base)
                payload[field] = value
                (self.output / "process.json").write_text(
                    json.dumps(payload),
                    encoding="utf-8",
                )
                provider = CodexExecProvider(
                    executable="codex-test",
                    environment={},
                )
                with self.assertRaises(ProviderEffectUnknownError) as raised:
                    provider.reconcile(request)
                self.assertEqual(raised.exception.code, "codex_process_conflict")

    def test_multi_agent_event_fails_closed_without_starting_a_process(self) -> None:
        provider, completion = self._finalize_jsonl_events(
            (
                {
                    "type": "item.completed",
                    "item": {
                        "type": "collab_tool_call",
                        "tool": "spawn_agent",
                        "child_thread_id": "child-forbidden",
                    },
                },
            )
        )
        self.assertEqual(completion["schema"], "wc.research_attempt_codex_completion.v4")
        self.assertFalse(completion["multi_agent_enabled"])
        self.assertEqual(completion["multi_agent_event_count"], 1)
        self.assertEqual(completion["model_reroute_event_count"], 0)
        self.assertEqual(completion["runtime_error_event_count"], 0)
        self.assertEqual(completion["state"], "failed")
        self.assertEqual(
            completion["detail_code"],
            "codex_exec_multi_agent_event_forbidden",
        )
        self.assertEqual(provider._processes, {})  # noqa: SLF001
        self.assertEqual(
            provider._completion_observation(  # noqa: SLF001
                self._provider_request(provider_ref=completion["provider_ref"])
            ).state,
            ProviderState.FAILED,
        )

    def test_structured_model_reroute_events_fail_closed_without_text(self) -> None:
        provider, completion = self._finalize_jsonl_events(
            (
                {
                    "method": "model/rerouted",
                    "params": {
                        "threadId": "thread-a",
                        "turnId": "turn-a",
                        "fromModel": "gpt-5.6-sol",
                        "toModel": "different-model",
                        "reason": "highRiskCyberActivity",
                    },
                },
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "model_reroute",
                        "from_model": "gpt-5.6-sol",
                        "to_model": "different-model",
                        "reason": "high_risk_cyber_activity",
                    },
                },
            )
        )

        self.assertEqual(completion["model_reroute_event_count"], 2)
        self.assertEqual(completion["runtime_error_event_count"], 0)
        self.assertEqual(completion["state"], "failed")
        self.assertEqual(
            completion["detail_code"],
            "codex_exec_model_reroute_forbidden",
        )
        self.assertEqual(
            provider._completion_observation(  # noqa: SLF001
                self._provider_request(provider_ref=completion["provider_ref"])
            ).state,
            ProviderState.FAILED,
        )

    def test_exec_error_item_projection_fails_closed_without_message_inference(
        self,
    ) -> None:
        _provider, completion = self._finalize_jsonl_events(
            (
                {
                    "type": "item.completed",
                    "item": {
                        "id": "item-opaque",
                        "type": "error",
                        "message": "opaque runtime diagnostic",
                    },
                },
            )
        )

        self.assertEqual(completion["model_reroute_event_count"], 0)
        self.assertEqual(completion["runtime_error_event_count"], 1)
        self.assertEqual(completion["state"], "failed")
        self.assertEqual(
            completion["detail_code"],
            "codex_exec_runtime_error_event_forbidden",
        )

    def test_agent_message_text_cannot_create_model_reroute_evidence(self) -> None:
        provider, completion = self._finalize_jsonl_events(
            (
                {
                    "type": "item.completed",
                    "item": {
                        "id": "item-agent",
                        "type": "agent_message",
                        "text": (
                            "model/rerouted and model_reroute and "
                            "model rerouted: gpt-5.6-sol -> different-model"
                        ),
                    },
                },
            )
        )

        self.assertEqual(completion["model_reroute_event_count"], 0)
        self.assertEqual(completion["runtime_error_event_count"], 0)
        self.assertEqual(completion["state"], "succeeded")
        self.assertEqual(
            provider._completion_observation(  # noqa: SLF001
                self._provider_request(provider_ref=completion["provider_ref"])
            ).state,
            ProviderState.SUCCEEDED,
        )

    def test_combined_runtime_policy_evidence_has_closed_precedence(self) -> None:
        _provider, completion = self._finalize_jsonl_events(
            (
                {
                    "type": "model_reroute",
                    "from_model": "gpt-5.6-sol",
                    "to_model": "different-model",
                    "reason": "high_risk_cyber_activity",
                },
                {
                    "type": "item.completed",
                    "item": {
                        "type": "collab_tool_call",
                        "tool": "spawn_agent",
                        "child_thread_id": "child-forbidden",
                    },
                },
                {
                    "type": "item.completed",
                    "item": {
                        "id": "item-error",
                        "type": "error",
                        "message": "not interpreted",
                    },
                },
            )
        )

        self.assertEqual(completion["multi_agent_event_count"], 1)
        self.assertEqual(completion["model_reroute_event_count"], 1)
        self.assertEqual(completion["runtime_error_event_count"], 1)
        self.assertEqual(
            completion["detail_code"],
            "codex_exec_model_reroute_forbidden",
        )

    def test_completion_runtime_policy_evidence_tamper_fails_closed(self) -> None:
        provider, completion = self._finalize_jsonl_events(
            (
                {
                    "method": "model/rerouted",
                    "params": {},
                },
            )
        )
        request = self._provider_request(provider_ref=completion["provider_ref"])
        mutations = (
            ("model_reroute_event_count", True),
            ("model_reroute_event_count", 0),
            ("runtime_error_event_count", -1),
            ("detail_code", "codex_exec_succeeded"),
            ("state", "succeeded"),
        )
        for field, value in mutations:
            with self.subTest(field=field):
                mutated = dict(completion)
                mutated[field] = value
                (self.output / "completion.json").write_text(
                    json.dumps(mutated, sort_keys=True),
                    encoding="utf-8",
                )
                with self.assertRaises(ProviderEffectUnknownError) as raised:
                    provider._completion_observation(request)  # noqa: SLF001
                self.assertEqual(raised.exception.code, "codex_completion_invalid")

        (self.output / "completion.json").write_text(
            json.dumps(completion, sort_keys=True),
            encoding="utf-8",
        )
        (self.output / "codex-exec.jsonl").write_text(
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "item-agent",
                        "type": "agent_message",
                        "text": "ordinary output",
                    },
                },
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        with self.assertRaises(ProviderEffectUnknownError) as raised:
            provider._completion_observation(request)  # noqa: SLF001
        self.assertEqual(
            raised.exception.code,
            "codex_completion_runtime_evidence_conflict",
        )

    def test_malformed_jsonl_completion_remains_unknown(self) -> None:
        self.output.mkdir(parents=True)
        (self.output / "codex-exec.jsonl").write_text("not-json\n", encoding="utf-8")
        (self.output / "stderr.log").write_text("", encoding="utf-8")
        provider = CodexExecProvider(executable="codex-test", environment={})
        provider._requests[self.request.attempt_id] = self.request  # noqa: SLF001
        provider._finalize(self.request.attempt_id, 0)  # noqa: SLF001

        completion = json.loads(
            (self.output / "completion.json").read_text(encoding="utf-8")
        )
        self.assertEqual(completion["state"], "unknown")
        self.assertEqual(completion["detail_code"], "codex_jsonl_invalid")
        self.assertEqual(completion["model_reroute_event_count"], 0)
        self.assertEqual(completion["runtime_error_event_count"], 0)


if __name__ == "__main__":
    unittest.main()
