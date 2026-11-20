from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.project_preparation import BSD_STATE_PATH, load_bsd_preparation_source


class BSDProjectPreparationTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / BSD_STATE_PATH
        self.path.parent.mkdir(parents=True)
        self.original = (REPO_ROOT / BSD_STATE_PATH).read_bytes()
        self.git("init", "-q")

    def git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", "-C", str(self.root), "-c", "user.name=Fixture",
             "-c", "user.email=fixture@invalid.example", "-c", "commit.gpgSign=false",
             "-c", "core.hooksPath=/dev/null", *args],
            check=True, capture_output=True, text=True,
        )
        return result.stdout.strip()

    def commit_source(self, raw: bytes) -> str:
        self.path.write_bytes(raw)
        self.git("add", "--", BSD_STATE_PATH)
        self.git("commit", "-qm", "Preparation source")
        return self.git("rev-parse", "HEAD")

    def test_source_binds_digest_and_scientific_objective_to_the_named_commit(self) -> None:
        commit = self.commit_source(self.original)
        result = load_bsd_preparation_source(self.root, source_commit=commit)
        self.assertEqual(
            result,
            {"canonical_state_path": BSD_STATE_PATH,
             "canonical_state_sha256": hashlib.sha256(self.original).hexdigest(),
             "project_id": "project.birch_swinnerton_dyer",
             "target_id": "claim.BSD-RANK",
             "objective": json.loads(self.original)["target"]["objective"]},
        )
        self.path.write_bytes(self.original + b"\n")
        with self.assertRaisesRegex(ValueError, "differs from its named Git commit"):
            load_bsd_preparation_source(self.root, source_commit=commit)

    def test_open_project_rejects_cross_project_target_or_unresolved_authority(self) -> None:
        mutations = (
            ("project", "proof_status", "proved"),
            ("project", "active_target", "claim.T-001"),
            ("target", "quantifier", "for_some_elliptic_curves_over_Q"),
            ("target", "source_ref", "source.missing"),
        )
        for section, key, value in mutations:
            with self.subTest(section=section, key=key):
                state = json.loads(self.original)
                state[section][key] = value
                commit = self.commit_source(json.dumps(state).encode("utf-8"))
                with self.assertRaises(ValueError):
                    load_bsd_preparation_source(self.root, source_commit=commit)

    def test_invalid_json_cannot_prepare_a_project(self) -> None:
        for raw in (b"null", b'{"kind": "one", "kind": "two"}'):
            with self.subTest(raw=raw):
                commit = self.commit_source(raw)
                with self.assertRaisesRegex(ValueError, "invalid strict JSON"):
                    load_bsd_preparation_source(self.root, source_commit=commit)
