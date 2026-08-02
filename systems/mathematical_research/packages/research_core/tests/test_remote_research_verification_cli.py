from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[5]
SCRIPT = REPO_ROOT / "scripts/tools/rh_remote_research_verification.py"


class RemoteResearchVerificationCliTests(unittest.TestCase):
    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_safe_no_arg_and_json_usage(self) -> None:
        no_arg = self._run()
        self.assertEqual(no_arg.returncode, 0, no_arg.stderr)
        self.assertIn("verbs: usage, validate", no_arg.stdout)
        usage = self._run("--format", "json", "usage")
        self.assertEqual(usage.returncode, 0, usage.stderr)
        payload = json.loads(usage.stdout)
        self.assertEqual(
            payload["tool_id"],
            "tool.mathematical_research.rh_remote_research_verification",
        )
        self.assertFalse(payload["proof_boundary"]["may_promote_claim"])

    def test_validate_rejects_paths_in_place_of_attempt_identity(self) -> None:
        result = self._run(
            "validate",
            "--attempt-id",
            "../../arbitrary.json",
            "--format",
            "json",
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["status"], "error")
        self.assertEqual(payload["data"]["mathematical_effect"], "none")


if __name__ == "__main__":
    unittest.main()
