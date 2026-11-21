"""Fixed original-Store migration inputs and exact journal request custody."""
from __future__ import annotations

from contextlib import closing
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from research_core import schema13_index_snapshot as snap
from research_core import native_store
from research_core.json_support import canonical_json_bytes
from research_core.owner_content_projection import projection_profile_digest
from research_core.retained_rebuild_contract import RebuildContractError
from research_core.retained_rebuild_job import StopRequested


from schema13_incumbent_fixture import MISSION, ORIGINAL_RELEASE, PROJECT, create_incumbent_source


class Schema13FixedSourceTests(unittest.TestCase):
    def setUp(self):
        self.fixture = TemporaryDirectory()
        self.addCleanup(self._cleanup)
        self.directory = Path(self.fixture.name)
        self.workspace = self.directory / "original"
        self.snapshot = self.directory / "source"
        self.project, self.mission = PROJECT, MISSION
        create_incumbent_source(self.workspace)

    def _cleanup(self):
        if getattr(self, "snapshot", None) and self.snapshot.is_dir():
            self.snapshot.chmod(0o700)
        self.fixture.cleanup()

    def _prepare(self, progress=None):
        return snap.prepare_snapshot(self.workspace, self.project, self.mission, self.snapshot, progress=progress)

    def _enrolled(self, digest):
        return snap.validate_enrollment(self.snapshot, workspace_root=self.workspace, project_id=self.project,
                                        mission_id=self.mission, manifest_sha256=digest)

    def test_pin_resume_bound_request_and_substituted_files(self):
        def interrupted(event):
            if event["phase"] == "copy" and event["completed_bytes"]:
                raise StopRequested()
        with self.assertRaises(StopRequested):
            self._prepare(interrupted)
        self.assertFalse(self.snapshot.exists())
        self.assertEqual(list(self.directory.glob(".source-capture-*")), [])
        receipt = self._prepare()
        self.assertEqual(receipt, self._prepare())
        stored = self.snapshot / "workspace.sqlite3"
        self.assertFalse(stored.stat().st_mode & 0o222)
        original = self.workspace / "workspace.sqlite3"
        self.assertEqual(receipt["original_database_identity"], [original.stat().st_dev, original.stat().st_ino])
        with closing(sqlite3.connect(stored.as_uri() + "?mode=ro&immutable=1", uri=True)) as frozen:
            cut, root = frozen.execute("SELECT current_project_commit,current_root_digest FROM workspace_metadata").fetchone()
        self.assertEqual((cut, root), (receipt["project_commit"], receipt["root_digest"]))
        self.assertEqual(self._enrolled(hashlib.sha256((self.snapshot / "manifest.json").read_bytes()).hexdigest()), receipt)
        with self.assertRaisesRegex(RebuildContractError, "manifest differs"):
            self._enrolled("0" * 64)

        arguments = dict(release_sha=ORIGINAL_RELEASE, native_sha256="a" * 64, job_id="1" * 32)
        path = self.directory / "request.json"
        request = snap.prepare_request(self.snapshot, path, **arguments)
        self.assertEqual(snap.prepare_request(self.snapshot, path, **arguments), request)
        self.assertEqual(request["source"]["database_sha256"], receipt["database_sha256"])
        self.assertEqual(set(request), {"schema", "job_id", "source", "software"})
        self.assertEqual(request["software"], dict(release_sha=ORIGINAL_RELEASE, native_sha256="a" * 64,
                         format_id=native_store.FORMAT_ID, projection_digest=projection_profile_digest(),
                         algorithm_id="rhx-schema13-journal-replay-v1"))
        self.assertEqual(snap.request_digest(request), hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(snap.read_request(path), request)
        with self.assertRaisesRegex(RebuildContractError, "different output"):
            snap.prepare_request(self.snapshot, path, **{**arguments, "job_id": "2" * 32})

        copy = self.directory / "physical-substitute"
        shutil.copyfile(original, copy)
        os.replace(copy, original)
        with self.assertRaisesRegex(RebuildContractError, "physical Store binding"):
            self._prepare()

    @unittest.skipUnless(hasattr(os, "fork"), "The installed Linux migration uses process-level failure recovery")
    def test_restart_repeats_only_the_marked_unpublished_transfer(self):
        def terminate(event):
            if event["phase"] == "copy" and event["completed_bytes"]:
                os._exit(29)

        child = os.fork()
        if child == 0:
            try:
                self._prepare(terminate)
            finally:
                os._exit(30)
        _, status = os.waitpid(child, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 29)
        partial = self.snapshot.with_name(".source.schema13-in-progress")
        self.assertTrue((partial / "capture.json").is_file())
        self.assertFalse(self.snapshot.exists())
        receipt = self._prepare()
        self.assertFalse(partial.exists())
        self.assertEqual(receipt, self._prepare())

    def test_mission_boundary_and_corrupt_fixed_input(self):
        with self.assertRaisesRegex(RebuildContractError, "Mission owner is absent"):
            snap.prepare_snapshot(self.workspace, self.project, "mission.other", self.snapshot)
        self.assertFalse(self.snapshot.exists())
        self._prepare()
        stored = self.snapshot / "workspace.sqlite3"
        stored.chmod(0o600)
        with stored.open("r+b") as stream:
            stream.seek(-1, 2)
            value = stream.read(1)
            stream.seek(-1, 2)
            stream.write(bytes([value[0] ^ 1]))
        stored.chmod(0o400)
        with self.assertRaisesRegex(RebuildContractError, "database bytes or file identity"):
            self._prepare()


class Schema13JournalRequestTests(unittest.TestCase):
    def request(self):
        return dict(schema=snap.REQUEST_SCHEMA, job_id="0" * 32,
                    source=dict(backup_root="/private/source", manifest_sha256="1" * 64, database_sha256="2" * 64,
                                project_id="project.birch_swinnerton_dyer", project_commit=31, root_digest="3" * 64,
                                transition_head_digest="4" * 64, canonical_authority_digest="5" * 64,
                                captured_at="2026-11-21T12:20:00+00:00"),
                    software=dict(release_sha="6" * 40, native_sha256="7" * 64, format_id=native_store.FORMAT_ID,
                                  projection_digest=projection_profile_digest(), algorithm_id=snap.ALGORITHM_ID))

    def test_request_is_closed_and_bound_to_the_journal_algorithm(self):
        value = self.request()
        self.assertEqual(snap.validate_request(value), value)
        with self.assertRaises(RebuildContractError):
            snap.validate_request({**value, "resources": {}})
        for family, key, invalid in (
                ("source", "manifest_sha256", "G" * 64), ("source", "project_commit", True),
                ("source", "captured_at", "2026-11-21"), ("source", "backup_root", "/foo/../bar"),
                ("software", "release_sha", "ABC"), ("software", "format_id", "unsupported"),
                ("software", "algorithm_id", "rhx-retained-bulk-sorted-v2"), ("software", "projection_digest", "0" * 64)):
            with self.subTest(key=key), self.assertRaises(RebuildContractError):
                snap.validate_request({**value, family: {**value[family], key: invalid}})

    def test_protected_request_rejects_noncanonical_bytes_and_ambiguous_fields(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "request.json"
            raw = canonical_json_bytes(self.request())
            for candidate in (raw + b"\n", raw.replace(b'"job_id":', b'"job_id":"shadow","job_id":')):
                path.write_bytes(candidate)
                path.chmod(0o400)
                with self.assertRaises(ValueError):
                    snap.read_request(path)
                path.chmod(0o600)
            path.write_bytes(raw)
            with self.assertRaises(ValueError):
                snap.read_request(path)
            path.chmod(0o400)
            self.assertEqual(snap.read_request(path), self.request())
