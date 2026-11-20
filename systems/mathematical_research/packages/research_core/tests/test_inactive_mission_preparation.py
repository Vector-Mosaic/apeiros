"""Exercise fresh preparation, re-entry, and separation from the RH runtime."""

from __future__ import annotations

import subprocess
import sqlite3
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
REPO = PACKAGE.parents[3]
sys.path.insert(0, str(PACKAGE))

from research_core.canonical_snapshot import CANONICAL_STATE_REPO_PATH
from research_core.mission_preparation import (
    MISSION_ID, PROJECT_ID, inspect_preparation, prepare_mission,
)
from research_core.project_preparation import BSD_STATE_PATH
from research_core.workspace_paths import WorkspacePaths
from research_core.workspace_store import WorkspaceIntegrityError, WorkspaceStore


class InactiveMissionPreparationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.parent = Path(self.tmp.name)
        self.source = self.parent / "source"
        target = self.source / BSD_STATE_PATH
        target.parent.mkdir(parents=True)
        target.write_bytes((REPO / BSD_STATE_PATH).read_bytes())
        self.git("init", "-q")
        self.git("add", BSD_STATE_PATH)
        self.git("-c", "user.name=Test", "-c", "user.email=test@localhost",
                 "-c", "commit.gpgSign=false", "commit", "-qm", "fixture source")
        self.commit = self.git("rev-parse", "HEAD").strip()
        self.root = self.parent / "fresh-bsd"

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.source), *args], text=True)

    def prepare(self):
        return prepare_mission(self.root, repo_root=self.source, source_commit=self.commit)

    def test_concurrent_fresh_preparation_replays_and_refuses_activation(self):
        with ThreadPoolExecutor(max_workers=2) as executor:
            a, b = executor.map(lambda _: self.prepare(), range(2))
        self.assertEqual(a, b)
        self.assertEqual((a["project_commit"], a["lifecycle"], a["writer_epoch"]),
                         (0, "offline", None))
        self.assertEqual(a["pending_mission"]["mission_id"], MISSION_ID)
        self.assertEqual(a["pending_mission"]["target_id"], "claim.BSD-RANK")
        self.assertIn("elliptic curve", a["pending_mission"]["objective"])
        self.assertEqual(a, inspect_preparation(self.root, repo_root=self.source, source_commit=self.commit))
        paths = WorkspacePaths.from_root(self.root)
        store = WorkspaceStore.open(paths, expected_project_id=PROJECT_ID)
        metadata = store.read_metadata()
        with self.assertRaisesRegex(WorkspaceIntegrityError, "no execution or writer authority"):
            store.claim_writer(owner="tester", creation_basis="test", expected_project_commit=0,
                               expected_root_digest=metadata["current_root_digest"],
                               expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        with self.assertRaisesRegex(WorkspaceIntegrityError, "project identity mismatch"):
            WorkspaceStore.open(paths, expected_project_id="project.riemann_hypothesis")
        self.assertEqual(a, self.prepare())

    def test_interrupted_unpublished_image_retries(self):
        with patch("research_core.workspace_store.os.link", side_effect=InterruptedError("test interruption")):
            with self.assertRaises(InterruptedError):
                self.prepare()
        self.assertFalse((self.root / "workspace.sqlite3").exists())
        self.assertEqual(self.prepare()["status"], "prepared_inactive")

    def test_changed_pending_binding_cannot_obtain_a_writer_from_an_open_handle(self):
        self.prepare()
        paths = WorkspacePaths.from_root(self.root)
        store = WorkspaceStore.open(paths, expected_project_id=PROJECT_ID)
        metadata = store.read_metadata()
        connection = sqlite3.connect(paths.database)
        try:
            connection.execute("UPDATE workspace_metadata SET canonical_authority_json='{}'")
            connection.commit()
        finally:
            connection.close()
        with self.assertRaisesRegex(WorkspaceIntegrityError, "authority binding digest mismatch"):
            store.claim_writer(owner="tester", creation_basis="test", expected_project_commit=0,
                               expected_root_digest=metadata["current_root_digest"],
                               expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        with self.assertRaises(WorkspaceIntegrityError):
            self.prepare()

    def test_generic_genesis_cannot_attach_bsd_to_rh_or_overwrite_rh(self):
        rh_authority = {"binding_version": 2, "source_class": "live_canonical",
                        "canonical_state_path": CANONICAL_STATE_REPO_PATH,
                        "canonical_state_sha256": "1" * 64, "source_commit": "2" * 40}
        paths = WorkspacePaths.from_root(self.root)
        with self.assertRaisesRegex(WorkspaceIntegrityError, "another project's canonical source"):
            WorkspaceStore.initialize(paths, project_id=PROJECT_ID, canonical_authority=rh_authority,
                                      actor="tester")
        self.assertFalse(self.root.exists())
        rh = WorkspaceStore.initialize(paths, project_id="project.riemann_hypothesis",
                                       canonical_authority=rh_authority, actor="tester")
        prior = dict(rh.read_metadata())
        with self.assertRaisesRegex(WorkspaceIntegrityError, "project identity mismatch"):
            self.prepare()
        self.assertEqual(dict(rh.read_metadata()), prior)
        with self.assertRaisesRegex(ValueError, "nested in another Store"):
            prepare_mission(self.root / "bsd", repo_root=self.source, source_commit=self.commit)
        self.assertFalse((self.root / "bsd").exists())
