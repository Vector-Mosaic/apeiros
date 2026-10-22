"""Exact derivative writer compatibility and real close-time diagnostics.

Execute on RH staging. The loaded fixture mocks issuer root/ancestor custody
only: an unprivileged test cannot issue a root-owned record. Its actual sealed
bytes/hash, target, provenance, native libraries and ordinary Store are real.
The staging owner separately admits its root-issued retained derivative record.
"""
from contextlib import closing
from copy import deepcopy
import hashlib
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from research_core import native_store as native
from research_core import native_store_profile as profile
from research_core import workspace_schema as schema
from research_core import workspace_store as store_module
from research_core.json_support import canonical_json_bytes
from research_core.owner_content_projection import projection_profile_digest
from research_core.workspace_paths import WorkspacePaths


def writer_record(paths, *, project_id, producer="1" * 64, writer="2" * 64,
                  native_profile="3" * 64, qualification="4" * 64):
    identity = lambda path: [path.stat().st_dev, path.stat().st_ino]
    return dict(schema=native.WRITER_ADMISSION_SCHEMA, mode="derivative_read_write",
        producer_native_sha256=producer, writer_native_sha256=writer,
        format_id=native.LEGACY_FORMAT_ID, projection_digest=projection_profile_digest(),
        projection_profile_digest=native_profile, qualification_sha256=qualification,
        target=dict(workspace_root=str(paths.root), workspace_identity=identity(paths.root),
            database_path=str(paths.database), database_identity=identity(paths.database),
            project_id=project_id, root_identity=paths.root_identity))


class NativeWriterAdmissionTests(unittest.TestCase):
    def fixture(self, directory):
        paths = WorkspacePaths.from_root(directory)
        connection = schema._connect_workspace(paths.database)
        self.addCleanup(connection.close)
        connection.execute("CREATE TABLE workspace_metadata(singleton INTEGER PRIMARY KEY,project_id TEXT,root_identity TEXT)")
        connection.execute("INSERT INTO workspace_metadata VALUES(1,?,?)", ("project.writer", paths.root_identity))
        return paths, connection, writer_record(paths, project_id="project.writer")

    def test_closed_writer_binding_rejects_unknown_or_changed_software_and_target(self):
        with tempfile.TemporaryDirectory() as directory:
            _, connection, record = self.fixture(directory)
            def validate(value):
                return native.validate_writer_admission(value, writer_native_sha256="2" * 64,
                                                        projection_profile_digest="3" * 64)
            self.assertEqual(validate(record), record)
            native.validate_writer_target(connection, record)
            for key, replacement in (("schema", "unknown"), ("mode", "read_only"),
                    ("producer_native_sha256", "unknown"), ("writer_native_sha256", "5" * 64),
                    ("format_id", "unknown"), ("projection_digest", "5" * 64),
                    ("projection_profile_digest", "5" * 64), ("qualification_sha256", "")):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    validate({**record, key: replacement})
            for changed in ({**record, "allow_any_target": True},
                            {key: item for key, item in record.items() if key != "target"}):
                with self.assertRaises(ValueError):
                    validate(changed)
            for key, replacement in (("project_id", "project.other"), ("root_identity", "other"),
                    ("database_identity", [0, 0]), ("workspace_identity", [0, 0])):
                changed = deepcopy(record)
                changed["target"][key] = replacement
                with self.subTest(key=key), self.assertRaises(ValueError):
                    native.validate_writer_target(connection, validate(changed))
            changed = deepcopy(record)
            changed["target"]["database_path"] = str(Path(directory) / "another.sqlite3")
            with self.assertRaises(ValueError):
                validate(changed)
            connection.close()

    def test_writer_requires_exact_original_producer_and_is_not_reader_admission(self):
        with tempfile.TemporaryDirectory() as directory:
            _, connection, record = self.fixture(directory)
            bridge = SimpleNamespace(connection=connection, library_sha256="2" * 64,
                profile_digest="3" * 64, legacy_profile_digest="3" * 64,
                format_id=native.LEGACY_FORMAT_ID, reader_admission=None, writer_admission=record)
            native.validate_reader_for_producer(bridge, "1" * 64)
            with self.assertRaisesRegex(ValueError, "producer differs"):
                native.validate_reader_for_producer(bridge, "5" * 64)
            bridge.reader_admission = {"not": "a writer grant"}
            with self.assertRaisesRegex(ValueError, "mutually exclusive"):
                native.validate_reader_for_producer(bridge, "1" * 64)
            connection.close()

    def test_writer_record_is_opt_in_and_untrusted_custody_or_bytes_fail(self):
        keys = ("RH_NATIVE_INDEX_WRITER_ADMISSION", "RH_NATIVE_INDEX_WRITER_ADMISSION_SHA256")
        with patch.dict(os.environ), tempfile.TemporaryDirectory() as directory:
            for key in keys:
                os.environ.pop(key, None)
            self.assertIsNone(native.admitted_writer(writer_native_sha256="2" * 64))
            os.environ[keys[1]] = "4" * 64
            with self.assertRaisesRegex(ValueError, "explicit file and SHA-256"):
                native.admitted_writer(writer_native_sha256="2" * 64)
            _, connection, record = self.fixture(directory)
            path = Path(directory) / "admission.json"
            body = canonical_json_bytes(record)
            path.write_bytes(body)
            os.environ.update({keys[0]: str(path), keys[1]: hashlib.sha256(body).hexdigest()})
            with self.assertRaisesRegex(ValueError, "custody|sealed"):
                native.admitted_writer(writer_native_sha256="2" * 64)
            path.chmod(0o444)
            try:
                with patch.object(native, "_admission_custody"):
                    self.assertEqual(native.admitted_writer(writer_native_sha256="2" * 64), record)
                    os.environ[keys[1]] = "0" * 64
                    with self.assertRaisesRegex(ValueError, "digest differs"):
                        native.admitted_writer(writer_native_sha256="2" * 64)
            finally:
                path.chmod(0o600)
                connection.close()

    def test_metrics_snapshot_is_actual_connection_close_and_not_commit_proof(self):
        with tempfile.TemporaryDirectory() as directory:
            _, connection, _ = self.fixture(directory)
            calls = []
            def stats(name):
                calls.append((name, connection.in_transaction))
                return {"counters": {"save_finalize_wall_ns": 7}, "staged": False}
            bridge = SimpleNamespace(connection=connection, call=stats)
            connection._native_store_bridge = bridge
            with native.capture_native_work() as work:
                self.assertIs(native._ACTIVE_NATIVE_WORK.get(), work)
                work.begin_apply(bridge)
                connection.execute("BEGIN")
                work.finalized(bridge)
                self.assertEqual(work.snapshot()["stats_snapshots"], 0)
                connection.execute("ROLLBACK")
                connection.close()
                self.assertEqual(calls, [("rhx_stats", False)])
                self.assertEqual(work.snapshot(), dict(apply_calls=1, successful_finalizations=1,
                    stats_snapshots=1, observation_errors=0, counters={"save_finalize_wall_ns": 7},
                    staged=0, connection_in_transaction=0, at_connection_close=1))
            self.assertIsNone(native._ACTIVE_NATIVE_WORK.get())

    def test_metrics_failure_and_second_writer_do_not_hide_sqlite_close(self):
        with tempfile.TemporaryDirectory() as directory:
            _, connection, _ = self.fixture(directory)
            def invalid_stats(name):
                return {"counters": {"not_numeric": "private error text"}, "staged": False}
            bridge = SimpleNamespace(connection=connection, call=invalid_stats)
            connection._native_store_bridge = bridge
            with native.capture_native_work() as work:
                work.begin_apply(bridge)
                work.begin_apply(SimpleNamespace())
                connection.close()
            self.assertEqual(work.snapshot()["observation_errors"], 2)
            self.assertEqual(work.snapshot()["counters"], {})
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute("SELECT 1")


_LOADED_KEYS = ("RH_NATIVE_INDEX_LIBRARY", "RH_NATIVE_INDEX_SHA256",
    "RH_NATIVE_INDEX_WRITER_TEST_LIBRARY", "RH_NATIVE_INDEX_WRITER_TEST_SHA256",
    "RH_NATIVE_INDEX_WRITER_TEST_QUALIFICATION_SHA256")


@unittest.skipUnless(all(os.environ.get(key) for key in _LOADED_KEYS),
                     "requires original/candidate staging libraries and qualification evidence seed")
class NativeWriterLoadedTests(unittest.TestCase):
    def test_exact_candidate_write_late_rollback_and_both_cold_readers_keep_producer(self):
        import test_native_store as fixtures
        helper = fixtures.NativeStoreColdOpenTests(methodName="runTest")
        self.addCleanup(helper.doCleanups)
        fixture = helper.fixture()
        context_id = "context.writer.admission"
        fixture._commit_context(context_id=context_id, payload={"purpose": "original needle"},
            command_id="writer.original", expected_revision=None, expected_digest=None)
        prior = fixture.store.read_context_revision(context_id)
        helper.quiesce(fixture)
        introduction = helper.introduce(fixture)
        paths = fixture.store.paths
        with fixture.store.snapshot_connection() as connection:
            original_request = tuple(connection.execute("SELECT request_sha256,request_json FROM rhx_rebuild_job").fetchone())
            native_profile = native.bridge_for(connection).profile_digest
        record = writer_record(paths, project_id=fixture.store.project_id,
            producer=introduction["native_sha256"], writer=os.environ["RH_NATIVE_INDEX_WRITER_TEST_SHA256"],
            native_profile=native_profile, qualification=os.environ["RH_NATIVE_INDEX_WRITER_TEST_QUALIFICATION_SHA256"])
        self.assertNotEqual(record["producer_native_sha256"], record["writer_native_sha256"])
        record_path = Path(fixture.temporary.name) / "writer-admission.json"
        record_bytes = canonical_json_bytes(record)
        record_path.write_bytes(record_bytes)
        record_path.chmod(0o444)
        self.addCleanup(record_path.chmod, 0o600)
        environment = dict(RH_NATIVE_INDEX_LIBRARY=os.environ["RH_NATIVE_INDEX_WRITER_TEST_LIBRARY"],
            RH_NATIVE_INDEX_SHA256=record["writer_native_sha256"],
            RH_NATIVE_INDEX_WRITER_ADMISSION=str(record_path),
            RH_NATIVE_INDEX_WRITER_ADMISSION_SHA256=hashlib.sha256(record_bytes).hexdigest())
        with patch.dict(os.environ, environment), patch.object(native, "_admission_custody"):
            fixture.store = store_module.WorkspaceStore.open(paths, expected_project_id=fixture.store.project_id)
            metadata = fixture.store.read_metadata()
            fixture.lease = fixture.store.claim_writer(owner="successor-writer-test",
                creation_basis="qualified-derivative-writer-fixture",
                expected_project_commit=metadata["current_project_commit"],
                expected_root_digest=metadata["current_root_digest"],
                expected_canonical_authority_digest=metadata["canonical_authority_digest"])
            with native.capture_native_work() as work:
                fixture._commit_context(context_id=context_id, payload={"purpose": "replacement needle"},
                    command_id="writer.replacement", expected_revision=prior["revision"],
                    expected_digest=prior["payload_digest"])
            successful = work.snapshot()
            self.assertEqual((successful["apply_calls"], successful["successful_finalizations"],
                successful["stats_snapshots"], successful["observation_errors"],
                successful["connection_in_transaction"], successful["staged"]), (1, 1, 1, 0, 0, 0))
            before = fixture.store.read_metadata()
            current = fixture.store.read_context_revision(context_id)
            # Fail SQLite's actual outer COMMIT after successful native late
            # finalization. No Store/native method or authority is monkeypatched.
            with native.capture_native_work() as rollback_work:
                with self.assertRaises(sqlite3.DatabaseError), fixture.store.direct_checkpoint_write_scope():
                    connection = fixture.store._checkpoint_write_connection.get()
                    connection.set_authorizer(lambda code, first, second, database, trigger:
                        sqlite3.SQLITE_DENY if code == sqlite3.SQLITE_TRANSACTION and first == "COMMIT"
                        else sqlite3.SQLITE_OK)
                    fixture._commit_context(context_id=context_id, payload={"purpose": "must roll back"},
                        command_id="writer.rollback", expected_revision=current["revision"],
                        expected_digest=current["payload_digest"])
            failed = rollback_work.snapshot()
            self.assertEqual((failed["successful_finalizations"], failed["stats_snapshots"],
                failed["observation_errors"], failed["connection_in_transaction"]), (1, 1, 0, 0))
            self.assertEqual(fixture.store.read_metadata(), before)
            self.assertEqual(fixture.store.read_context_revision(context_id), current)
            helper.quiesce(fixture)
            candidate = store_module.WorkspaceStore.open(paths)
            query = dict(mission_id=fixture.mission_id, projection_variant="root", kinds=("context",),
                fields=("content",), query="needle", source_project_commit=candidate.read_metadata()["current_project_commit"])
            with candidate.direct_recovery_read_scope():
                expected = {scope: candidate.read_owner_content_search_page(**query, revision_scope=scope)
                            for scope in ("current_at_cut", "retained_history")}
            self.assertTrue(all(page["items"] for page in expected.values()))
            with candidate.snapshot_connection() as connection:
                self.assertEqual(profile.witness(connection), introduction)
                self.assertEqual(tuple(connection.execute("SELECT request_sha256,request_json FROM rhx_rebuild_job").fetchone()), original_request)
            with patch.dict(os.environ, {"RH_NATIVE_INDEX_WRITER_ADMISSION_SHA256": "0" * 64}):
                with self.assertRaisesRegex(ValueError, "digest differs"):
                    store_module.WorkspaceStore.open(paths)
        # New-format writes retain compatibility with the original reader, and
        # neither runtime is relabelled as the original construction producer.
        original = store_module.WorkspaceStore.open(paths)
        with original.direct_recovery_read_scope():
            self.assertEqual({scope: original.read_owner_content_search_page(**query, revision_scope=scope)
                              for scope in expected}, expected)
        with original.snapshot_connection() as connection:
            self.assertEqual(profile.witness(connection), introduction)
            self.assertEqual(tuple(connection.execute("SELECT request_sha256,request_json FROM rhx_rebuild_job").fetchone()), original_request)


if __name__ == "__main__":
    unittest.main()
