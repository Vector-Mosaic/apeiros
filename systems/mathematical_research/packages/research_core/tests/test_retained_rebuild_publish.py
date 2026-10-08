"""Exact build-table retirement guards; not native construction qualification."""

from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from research_core.retained_rebuild_job import RetainedJob, StopControl, StopRequested
from research_core.retained_rebuild_publish import CONSTRUCTION_TABLES, PublicationStage
from research_core.json_support import loads_strict_json_object
from research_core.retained_rebuild_contract import validate_progress
from test_retained_rebuild_job import request_fixture


class RetainedPublicationTests(unittest.TestCase):
    def setUp(self):
        # These are auxiliary-retirement mechanism tests, not native admission.
        # Keep the native physical profile deliberately distinct from the
        # request's semantic projection rather than concealing domain mistakes.
        self.native_profile = "a" * 64
        binding = patch("research_core.retained_rebuild_publish.bridge_for",
                        return_value=SimpleNamespace(profile_digest=self.native_profile))
        binding.start()
        self.addCleanup(binding.stop)

    def test_sorted_v2_packed_auxiliaries_retire_without_removing_retained_runs(self):
        with tempfile.TemporaryDirectory(prefix="rh-packed-publication-") as temporary:
            root = Path(temporary).resolve()
            retained = root / "retained.run"
            retained.write_bytes(b"retained recovery evidence")
            connection = sqlite3.connect(root / "target.sqlite", isolation_level=None)
            self.addCleanup(connection.close)
            request = request_fixture()
            connection.execute("BEGIN")
            RetainedJob.initialize(connection, request)
            packed = ("rhx_bulk_packed_input", "rhx_bulk_packed_state", "rhx_bulk_packed_output", "rhx_bulk_packed_modes")
            for table in packed:
                self.assertIn(table, CONSTRUCTION_TABLES)
                connection.execute(f"CREATE TABLE {table}(id INTEGER PRIMARY KEY, body BLOB)")
                connection.execute(f"INSERT INTO {table} VALUES(1,?)", (b"owned bounded auxiliary",))
            connection.execute("COMMIT")
            job = RetainedJob(connection, request, job_root=root, attempt_id="e" * 32, action="build", stop=StopControl())
            descriptor = {"contract_version": 1, "prototype": "rhx-index-v1", "projection_profile_digest": self.native_profile,
                          "generation": 1, "root_digest": "c" * 64}
            publication = PublicationStage(job, SimpleNamespace(require_disk_headroom=lambda request: None), None, descriptor)
            for _ in CONSTRUCTION_TABLES:
                self.assertFalse(publication.step())
            self.assertEqual(job.state["components"]["closure"]["table"], len(CONSTRUCTION_TABLES))
            self.assertEqual(job.state["components"]["closure"]["retired_rows"], len(packed))
            for table in packed:
                self.assertIsNone(connection.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone())
            self.assertEqual(retained.read_bytes(), b"retained recovery evidence")
            self.assertFalse(job.state["built"])

    def test_only_exact_auxiliary_rows_retire_with_durable_cursor_and_science_unchanged(self):
        with tempfile.TemporaryDirectory(prefix="rh-publication-") as temporary:
            root = Path(temporary).resolve()
            connection = sqlite3.connect(root / "target.sqlite", isolation_level=None)
            self.addCleanup(connection.close)
            connection.execute("BEGIN")
            request = request_fixture()
            RetainedJob.initialize(connection, request)
            connection.execute("CREATE TABLE scientific_rows(id INTEGER PRIMARY KEY, value TEXT)")
            connection.execute("INSERT INTO scientific_rows VALUES(1,'unchanged')")
            connection.execute("CREATE TABLE rhx_bulk_work(scope BLOB,key BLOB,value BLOB,PRIMARY KEY(scope,key)) WITHOUT ROWID")
            connection.executemany("INSERT INTO rhx_bulk_work VALUES(?,?,?)", [(b"s", index.to_bytes(4, "big"), b"x") for index in range(300)])
            connection.execute("COMMIT")
            job = RetainedJob(connection, request, job_root=root, attempt_id="b" * 32, action="build", stop=StopControl())
            descriptor = {"contract_version": 1, "prototype": "rhx-index-v1", "projection_profile_digest": self.native_profile,
                          "generation": 1, "root_digest": "c" * 64}
            layout = SimpleNamespace(require_disk_headroom=lambda request: None)
            publication = PublicationStage(job, layout, None, descriptor)
            self.assertFalse(publication.step())
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM rhx_bulk_work").fetchone()[0], 44)
            self.assertEqual(job.state["components"]["closure"]["retired_rows"], 256)
            self.assertEqual(job.state["components"]["closure"]["table"], 0)
            job.emit("active", force=True)
            first = validate_progress(loads_strict_json_object((root / "progress.json").read_bytes()))
            self.assertEqual(first["cleanup"], {"completed_tables": 0, "total_tables": len(CONSTRUCTION_TABLES)})
            self.assertEqual((first["work"]["unit"], first["work"]["completed_units"], first["work"]["total_units"]),
                             ("closure_rows", 256, None))
            self.assertFalse(publication.step())
            self.assertIsNone(connection.execute("SELECT 1 FROM sqlite_master WHERE name='rhx_bulk_work'").fetchone())
            self.assertEqual(job.state["components"]["closure"]["table"], 1)
            job.emit("active", force=True)
            second = validate_progress(loads_strict_json_object((root / "progress.json").read_bytes()))
            self.assertEqual(second["cleanup"]["completed_tables"], 1)
            self.assertEqual(second["work"]["completed_units"], 300)
            self.assertEqual(connection.execute("SELECT value FROM scientific_rows").fetchone()[0], "unchanged")
            self.assertNotIn("rhx_index_pages", CONSTRUCTION_TABLES)
            self.assertNotIn("rhx_rebuild_job", CONSTRUCTION_TABLES)
            self.assertNotIn("sqlite_sequence", CONSTRUCTION_TABLES)
            self.assertFalse(job.state["built"])
            job.stop.request()
            with self.assertRaises(StopRequested):
                publication.step()
            self.assertEqual(job.state["components"]["closure"]["table"], 1)

    def test_completed_descriptor_is_persisted_before_any_auxiliary_retirement(self):
        with tempfile.TemporaryDirectory(prefix="rh-publication-") as temporary:
            root = Path(temporary).resolve()
            connection = sqlite3.connect(root / "target.sqlite", isolation_level=None)
            self.addCleanup(connection.close)
            request = request_fixture()
            connection.execute("BEGIN")
            RetainedJob.initialize(connection, request)
            connection.execute("COMMIT")
            job = RetainedJob(connection, request, job_root=root, attempt_id="d" * 32, action="build", stop=StopControl())
            descriptor = {"contract_version": 1, "prototype": "rhx-index-v1", "projection_profile_digest": self.native_profile,
                          "generation": 1, "root_digest": "e" * 64}
            wrong = {**descriptor, "projection_profile_digest": request["software"]["projection_digest"]}
            with self.assertRaisesRegex(ValueError, "profile differs"):
                PublicationStage(job, None, None, wrong)
            self.assertNotIn("closure", job.state["components"])
            PublicationStage(job, None, None, descriptor)
            reopened = RetainedJob(connection, request, job_root=root, attempt_id="f" * 32, action="resume", stop=StopControl())
            resumed = PublicationStage(reopened, None, None)
            self.assertEqual(resumed.job.state["components"]["closure"]["descriptor"], descriptor)
            self.assertFalse(reopened.state["built"])
            with patch("research_core.retained_rebuild_publish.bridge_for",
                       return_value=SimpleNamespace(profile_digest="b" * 64)):
                with self.assertRaisesRegex(ValueError, "profile differs"):
                    PublicationStage(reopened, None, None)
