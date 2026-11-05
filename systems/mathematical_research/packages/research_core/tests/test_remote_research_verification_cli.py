from __future__ import annotations

import json
import importlib.util
import subprocess
import sys
import tempfile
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

    def test_validate_selects_bound_current_and_historical_profiles(self) -> None:
        fixture_path = Path(__file__).with_name("test_remote_research_verification_contract.py")
        spec = importlib.util.spec_from_file_location("research_verification_fixtures", fixture_path)
        assert spec is not None and spec.loader is not None
        fixtures = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixtures)
        for version, selector in ((1, "rh_sys_ci"), (2, "rh_store_focused"),
                                  (3, "rh_store_sys_ci"), (4, "rh_sys_ci")):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as collected:
                root = Path(directory)
                source_authority = fixtures._candidate_authority() if version == 4 else None
                receipt = fixtures._receipt(selector, version=version, source_authority=source_authority)
                evidence = Path(collected) / receipt["attempt_id"]
                evidence.mkdir(parents=True)
                (evidence / "receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
                (evidence / "collection-attestation.json").write_text(
                    json.dumps(fixtures._collection(receipt)), encoding="utf-8",
                )
                relative = fixtures.profile_relative_path(version)
                profile = root / relative
                profile.parent.mkdir(parents=True)
                profile.write_bytes((REPO_ROOT / relative).read_bytes())
                result = self._run("validate", "--root", str(root), "--collected-root", collected, "--attempt-id",
                                   receipt["attempt_id"], "--format", "json")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                payload = json.loads(result.stdout)
                self.assertEqual(payload["data"]["mathematical_effect"], "none")
                self.assertFalse(payload["data"]["may_promote_claim"])

    def test_relative_collection_home_is_rejected(self):
        result = self._run("validate", "--collected-root", "relative", "--attempt-id",
                           "rca-0123456789abcdef0123", "--format", "json")
        self.assertEqual(result.returncode, 2)
        self.assertIn("absolute operator-selected", result.stdout)

    def test_collection_symlink_is_not_a_read_route(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as outside:
            root = Path(directory)
            attempt = root / "rca-0123456789abcdef0123"
            attempt.symlink_to(outside, target_is_directory=True)
            (Path(outside) / "receipt.json").write_text("{}")
            result = self._run("validate", "--collected-root", str(root), "--attempt-id",
                               attempt.name, "--format", "json")
            self.assertEqual(result.returncode, 2)
            self.assertIn("redirected component", result.stdout)


if __name__ == "__main__":
    unittest.main()
