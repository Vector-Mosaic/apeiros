from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from systems.workstation_control.packages.research_attempt_adapter import (
    AttemptIntent,
    CodexExecProvider,
    LaunchRequest,
    ProviderRequest,
    ProviderState,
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
            intent_id="intent.codex",
            intent_digest=_digest("1"),
            configuration_digest=_digest("2"),
            manifest_digest=_digest("3"),
            case_id="case-codex",
            case_digest=_digest("4"),
            arm_id="arm-codex",
            arm_digest=_digest("5"),
            coordination_epoch="coord-1",
            coordination_epoch_digest=_digest("6"),
            authorization_epoch="auth-1",
            authorization_digest=_digest("7"),
            source_commit="8" * 40,
            source_digest=_digest("9"),
            provider_id="codex_exec",
            working_directory=str(self.work),
            prompt_path=str(self.prompt),
            prompt_digest=sha256_file(self.prompt),
            output_root=str(self.root / "outputs"),
            timeout_seconds=10,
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
        cwd = argv.index("-C")
        self.assertEqual(argv[cwd + 1], str(self.work))
        output = argv.index("--output-last-message")
        self.assertEqual(argv[output + 1], str(self.output / "final-message.txt"))
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", argv)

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
