from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from systems.workstation_control.packages.research_attempt_adapter import (
    AttemptIntent,
    CancellationPolicy,
    EnforcementLevel,
    ExecutionPolicyRequirements,
    GitSourceVerifier,
    NetworkPolicy,
    ResourceRequest,
    SandboxPolicy,
    SourceVerificationError,
    sha256_bytes,
    sha256_file,
)


def _digest(character: str) -> str:
    return character * 64


class GitSourceVerifierTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self._git("init", "--quiet")
        self._git("config", "user.email", "test@example.invalid")
        self._git("config", "user.name", "Research Adapter Test")
        (self.repo / "source.txt").write_text("frozen source\n", encoding="utf-8")
        self._git("add", "source.txt")
        self._git("commit", "--quiet", "-m", "fixture")
        self.commit = self._git("rev-parse", "HEAD").decode("ascii").strip()
        self.tree_digest = sha256_bytes(
            self._git("ls-tree", "-r", "-z", "--full-tree", "HEAD")
        )
        self.prompt = self.root / "prompt.txt"
        self.prompt.write_text("prompt\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _git(self, *args: str) -> bytes:
        outcome = subprocess.run(
            ["git", "-C", str(self.repo), *args],
            capture_output=True,
            check=True,
            shell=False,
        )
        return outcome.stdout

    def make_intent(self, **overrides) -> AttemptIntent:
        values = {
            "intent_id": "intent.source.fixture",
            "intent_digest": _digest("1"),
            "project_id": "project-source",
            "project_digest": _digest("2"),
            "mission_id": "mission-source",
            "mission_digest": _digest("3"),
            "branch_id": "branch-source",
            "branch_digest": _digest("4"),
            "strategy_id": "strategy-source",
            "strategy_digest": _digest("5"),
            "session_id": "session-source",
            "session_digest": _digest("6"),
            "context_id": "context-source",
            "context_digest": _digest("7"),
            "semantic_work_unit_id": "work-unit-source",
            "semantic_work_unit_digest": _digest("8"),
            "configuration_id": "configuration-source",
            "configuration_digest": _digest("9"),
            "coordination_id": "coordination-source",
            "coordination_digest": _digest("a"),
            "authorization_id": "authorization-source",
            "authorization_digest": _digest("b"),
            "source_commit": self.commit,
            "source_digest": self.tree_digest,
            "provider_id": "fake_provider",
            "provider_profile": "fake-provider.v1",
            "model_profile": "fake-model.v1",
            "reasoning_effort": "not_applicable",
            "sandbox_policy": SandboxPolicy.READ_ONLY,
            "resource_request": ResourceRequest(1, 256, 512, 30, 65536),
            "allowed_tools": ("read_fixture",),
            "network_policy": NetworkPolicy.DENIED,
            "network_allowlist": (),
            "cancellation_policy": CancellationPolicy(),
            "execution_policy_requirements": ExecutionPolicyRequirements(
                resource_minimum=EnforcementLevel.HARD,
                tool_minimum=EnforcementLevel.HARD,
                network_minimum=EnforcementLevel.HARD,
                sandbox_minimum=EnforcementLevel.HARD,
            ),
            "execution_policy_sha256": _digest("c"),
            "context_composition_policy_sha256": _digest("d"),
            "provider_input_capability_sha256": _digest("e"),
            "source_attachments": (),
            "working_directory": str(self.repo),
            "prompt_path": str(self.prompt),
            "prompt_digest": sha256_file(self.prompt),
            "output_root": str(self.root / "outputs"),
        }
        values.update(overrides)
        return AttemptIntent(**values)

    def test_clean_exact_commit_and_tree_digest_pass(self) -> None:
        verification = GitSourceVerifier().verify(self.make_intent())
        self.assertEqual(verification.source_commit, self.commit)
        self.assertEqual(verification.source_digest, self.tree_digest)

    def test_dirty_worktree_is_rejected(self) -> None:
        (self.repo / "source.txt").write_text("changed\n", encoding="utf-8")
        with self.assertRaises(SourceVerificationError) as raised:
            GitSourceVerifier().verify(self.make_intent())
        self.assertEqual(raised.exception.code, "source_worktree_dirty")

    def test_wrong_tree_digest_is_rejected(self) -> None:
        with self.assertRaises(SourceVerificationError) as raised:
            GitSourceVerifier().verify(self.make_intent(source_digest=_digest("a")))
        self.assertEqual(raised.exception.code, "source_digest_mismatch")


if __name__ == "__main__":
    unittest.main()
