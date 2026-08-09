from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from systems.workstation_control.packages.research_attempt_adapter import (
    AttemptIntent,
    CancellationPolicy,
    CodexExecProvider,
    ContractError,
    EnforcementLevel,
    ExecutionPolicyRequirements,
    LaunchRequest,
    NetworkPolicy,
    ProviderRequest,
    ProviderState,
    ResourceEnforcementReport,
    ResourceRequest,
    SandboxPolicy,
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
        self.output = self.root / "output"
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
            model_profile="gpt-test-frozen",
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
            working_directory=str(self.work),
            prompt_path=str(self.prompt),
            prompt_digest=sha256_file(self.prompt),
            output_root=str(self.root / "outputs"),
        )
        self.request = LaunchRequest(
            attempt_id="rat-codex",
            chain_id="rac-codex",
            attempt_sequence=1,
            fence_id="fence-codex",
            binding_digest=self.intent.binding_digest,
            intent=self.intent,
            output_directory=str(self.output),
        )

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
        self.assertEqual(argv[model + 1], "gpt-test-frozen")
        profile = argv.index("--profile")
        self.assertEqual(argv[profile + 1], "codex-provider.v1")
        cwd = argv.index("-C")
        self.assertEqual(argv[cwd + 1], str(self.work))
        output = argv.index("--output-last-message")
        self.assertEqual(argv[output + 1], str(self.output / "final-message.txt"))
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", argv)

    def test_enforcement_report_is_honest_and_meets_explicit_minima(self) -> None:
        provider = CodexExecProvider(executable="codex-test", environment={})
        report = provider.enforcement_report(self.intent)
        self.assertEqual(report.vcpu, EnforcementLevel.UNSUPPORTED)
        self.assertEqual(report.memory_mb, EnforcementLevel.UNSUPPORTED)
        self.assertEqual(report.disk_mb, EnforcementLevel.UNSUPPORTED)
        self.assertEqual(report.timeout_seconds, EnforcementLevel.BEST_EFFORT)
        self.assertEqual(report.max_output_bytes, EnforcementLevel.BEST_EFFORT)
        self.assertEqual(report.tool_policy, EnforcementLevel.UNSUPPORTED)
        self.assertEqual(report.network_policy, EnforcementLevel.UNSUPPORTED)
        self.assertTrue(report.sandbox_enforced)
        self.assertTrue(self.intent.execution_policy_requirements.is_satisfied_by(report))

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
                binding_digest=self.request.binding_digest,
                output_directory=self.request.output_directory,
            )
        )
        self.assertEqual(reconciled.state, ProviderState.SUCCEEDED)
        process_metadata = (self.output / "process.json").read_text(encoding="utf-8")
        self.assertNotIn("bounded prompt", process_metadata)

    def test_restart_without_completion_is_unknown_not_relaunched(self) -> None:
        self.output.mkdir()
        process_payload = {
            "schema": "wc.research_attempt_codex_process.v1",
            "attempt_id": self.request.attempt_id,
            "binding_digest": self.request.binding_digest,
            "provider_ref": f"codex-exec:{self.request.attempt_id}",
            "pid": 999999,
            "cwd": str(self.work),
            "output_directory": str(self.output),
            "argv": ["codex", "exec"],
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
                binding_digest=self.request.binding_digest,
                output_directory=str(self.output),
            )
        )
        self.assertEqual(observation.state, ProviderState.UNKNOWN)
        self.assertEqual(launch_calls, [])


if __name__ == "__main__":
    unittest.main()
