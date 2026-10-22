"""Exact read-only replacement admission; execute on RH staging only.

The loaded test uses two separately hash-admitted real libraries and an actual
root-custodied admission supplied by the staging launcher. The small Store is
built by the original library; no retained rebuilt artifact is modified here.
"""
from contextlib import closing
from copy import deepcopy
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


def admission_fixture():
    return dict(schema=native.READER_ADMISSION_SCHEMA, mode="read_only",
        producer_native_sha256="1" * 64, reader_native_sha256="2" * 64,
        format_id=native.LEGACY_FORMAT_ID, projection_digest=projection_profile_digest(),
        projection_profile_digest="3" * 64, qualification_sha256="4" * 64)


class NativeReaderAdmissionTests(unittest.TestCase):
    def test_closed_binding_requires_exact_reader_format_and_both_projections(self):
        value = admission_fixture()
        def validate(row):
            return native.validate_reader_admission(row, reader_native_sha256="2" * 64,
                                                    projection_profile_digest="3" * 64)
        self.assertEqual(validate(value), value)
        for key, replacement in (("schema", "unknown"), ("mode", "read_write"),
                ("producer_native_sha256", "unknown"), ("reader_native_sha256", "5" * 64),
                ("format_id", "another-format"), ("projection_digest", "5" * 64),
                ("projection_profile_digest", "5" * 64), ("qualification_sha256", "")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate({**value, key: replacement})
        for changed in ({**value, "allow_any_producer": True},
                        {key: item for key, item in value.items() if key != "qualification_sha256"}):
            with self.assertRaises(ValueError):
                validate(changed)

    def test_no_admission_is_original_only_and_partial_environment_is_rejected(self):
        bridge = SimpleNamespace(library_sha256="1" * 64)
        native.validate_reader_for_producer(bridge, "1" * 64)
        for producer in ("2" * 64, "invalid"):
            with self.assertRaises(ValueError):
                native.validate_reader_for_producer(bridge, producer)
        keys = ("RH_NATIVE_INDEX_READER_ADMISSION", "RH_NATIVE_INDEX_READER_ADMISSION_SHA256")
        with patch.dict(os.environ):
            for key in keys:
                os.environ.pop(key, None)
            self.assertIsNone(native.admitted_reader(reader_native_sha256="2" * 64))
            for values in ({keys[0]: "/unbound/admission.json"}, {keys[1]: "4" * 64},
                           {keys[0]: "/unbound/admission.json", keys[1]: "invalid"}):
                for key in keys:
                    os.environ.pop(key, None)
                os.environ.update(values)
                with self.assertRaisesRegex(ValueError, "explicit file and SHA-256"):
                    native.admitted_reader(reader_native_sha256="2" * 64)

    def test_read_admission_requires_exact_producer_and_real_readonly_connection(self):
        value = admission_fixture()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.sqlite3"
            with sqlite3.connect(path) as writer:
                writer.execute("CREATE TABLE keep(value TEXT)")
                writer.execute("INSERT INTO keep VALUES('original')")
            with closing(schema.open_snapshot_connection(path)) as connection:
                connection.execute("PRAGMA query_only=ON")
                bridge = SimpleNamespace(connection=connection, library_sha256="2" * 64,
                    profile_digest="3" * 64, legacy_profile_digest="3" * 64,
                    format_id=native.LEGACY_FORMAT_ID, reader_admission=value)
                native.validate_reader_for_producer(bridge, "1" * 64)
                with self.assertRaises(ValueError):
                    native.validate_reader_for_producer(bridge, "5" * 64)
                connection.execute("PRAGMA query_only=OFF")
                with self.assertRaisesRegex(ValueError, "read-only connection"):
                    native.validate_reader_for_producer(bridge, "1" * 64)
                with self.assertRaises(sqlite3.OperationalError):
                    connection.execute("DELETE FROM keep")  # URI remains read-only.
            with closing(schema._connect_workspace(path)) as mutable:
                mutable.execute("PRAGMA query_only=ON")
                bridge.connection = mutable
                with self.assertRaisesRegex(ValueError, "read-only connection"):
                    native.validate_reader_for_producer(bridge, "1" * 64)

    def test_original_request_matches_original_producer_not_replacement_reader(self):
        from research_core.retained_rebuild_contract import request_digest
        from research_core.retained_rebuild_job import RetainedJob
        from test_retained_rebuild_job import request_fixture
        request = request_fixture()
        request["software"]["projection_digest"] = projection_profile_digest()
        request["software"]["native_sha256"] = "1" * 64
        bridge = SimpleNamespace(library_sha256="2" * 64)
        source_tail = {key: request["source"][key] for key in (
            "project_id", "project_commit", "root_digest", "transition_head_digest", "canonical_authority_digest")}
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as connection:
            connection.execute("BEGIN")
            RetainedJob.initialize(connection, request)
            before = connection.total_changes
            self.assertEqual(profile._job_request(connection, request_digest(request), source_tail,
                bridge, producer_native_sha256="1" * 64), request)
            self.assertEqual(connection.total_changes, before)
            with self.assertRaises(store_module.WorkspaceIntegrityError):
                profile._job_request(connection, request_digest(request), source_tail, bridge)
            with self.assertRaises(store_module.WorkspaceIntegrityError):
                profile._job_request(connection, request_digest(request), source_tail,
                                     bridge, producer_native_sha256="5" * 64)
            changed = deepcopy(request)
            changed["software"]["native_sha256"] = "2" * 64
            connection.execute("UPDATE rhx_rebuild_job SET request_sha256=?,request_json=? WHERE singleton=1",
                               (request_digest(changed), canonical_json_bytes(changed).decode("utf-8")))
            with self.assertRaises(store_module.WorkspaceIntegrityError):
                profile._job_request(connection, request_digest(changed), source_tail,
                                     bridge, producer_native_sha256="1" * 64)

    def test_untrusted_receipt_custody_is_not_compatible_reader_admission(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "admission.json"
            target.write_bytes(canonical_json_bytes(admission_fixture()))
            # Mutable and non-root-custodied test files cannot authorize a reader,
            # even if the caller knows their exact digest.
            import hashlib
            with patch.dict(os.environ, {
                    "RH_NATIVE_INDEX_READER_ADMISSION": str(target.resolve()),
                    "RH_NATIVE_INDEX_READER_ADMISSION_SHA256": hashlib.sha256(target.read_bytes()).hexdigest()}):
                with self.assertRaisesRegex(ValueError, "custody|sealed"):
                    native.admitted_reader(reader_native_sha256="2" * 64)


_LOADED_KEYS = ("RH_NATIVE_INDEX_LIBRARY", "RH_NATIVE_INDEX_SHA256",
    "RH_NATIVE_INDEX_READER_TEST_LIBRARY", "RH_NATIVE_INDEX_READER_TEST_SHA256",
    "RH_NATIVE_INDEX_READER_TEST_ADMISSION", "RH_NATIVE_INDEX_READER_TEST_ADMISSION_SHA256")


@unittest.skipUnless(all(os.environ.get(key) for key in _LOADED_KEYS),
                     "requires original/candidate libraries and root-issued staging reader admission")
class NativeReaderLoadedTests(unittest.TestCase):
    def test_original_built_store_reopens_and_searches_with_qualified_readonly_reader(self):
        import test_native_store as fixtures
        helper = fixtures.NativeStoreColdOpenTests(methodName="runTest")
        self.addCleanup(helper.doCleanups)
        fixture = helper.fixture()
        fixture._commit_context(context_id="context.reader.admission",
            payload={"purpose": "compatible reader needle"}, command_id="reader.admission.context",
            expected_revision=None, expected_digest=None)
        helper.quiesce(fixture)
        introduction = helper.introduce(fixture)
        paths = fixture.store.paths
        helper.seal_fixture(paths)
        original = store_module.WorkspaceStore.open_sealed_read_only(paths)
        query = dict(mission_id=fixture.mission_id, projection_variant="root", kinds=("context",),
                     fields=("content",), query="needle", source_project_commit=introduction["source_project_commit"])
        with original.direct_recovery_read_scope():
            expected = {scope: original.read_owner_content_search_page(**query, revision_scope=scope)
                        for scope in ("current_at_cut", "retained_history")}
        self.assertTrue(all(page["items"] for page in expected.values()))
        before = paths.database.read_bytes()  # Tiny disposable fixture only.
        reader_environment = {
            "RH_NATIVE_INDEX_LIBRARY": os.environ["RH_NATIVE_INDEX_READER_TEST_LIBRARY"],
            "RH_NATIVE_INDEX_SHA256": os.environ["RH_NATIVE_INDEX_READER_TEST_SHA256"],
            "RH_NATIVE_INDEX_READER_ADMISSION": os.environ["RH_NATIVE_INDEX_READER_TEST_ADMISSION"],
            "RH_NATIVE_INDEX_READER_ADMISSION_SHA256": os.environ["RH_NATIVE_INDEX_READER_TEST_ADMISSION_SHA256"],
        }
        self.assertNotEqual(reader_environment["RH_NATIVE_INDEX_SHA256"], introduction["native_sha256"])
        with patch.dict(os.environ, reader_environment):
            receipt = native.admitted_reader(reader_native_sha256=reader_environment["RH_NATIVE_INDEX_SHA256"])
            self.assertEqual(receipt["producer_native_sha256"], introduction["native_sha256"])
            for _ in range(2):  # A second ordinary cold open, not a load matrix.
                reopened = store_module.WorkspaceStore.open_sealed_read_only(paths)
                with reopened.direct_recovery_read_scope():
                    self.assertEqual({scope: reopened.read_owner_content_search_page(**query, revision_scope=scope)
                                      for scope in expected}, expected)
                with reopened.snapshot_connection() as connection:
                    self.assertEqual(profile.witness(connection), introduction)
                    bridge = native.bridge_for(connection)
                    self.assertEqual(bridge.library_sha256, reader_environment["RH_NATIVE_INDEX_SHA256"])
                    self.assertEqual(connection.execute("PRAGMA query_only").fetchone()[0], 1)
                    for operation, arguments in (("rhx_apply_delta", (None, {})),
                            ("rhx_finalize", (None, {})), ("rhx_abort", ())):
                        with self.subTest(operation=operation), self.assertRaisesRegex(ValueError, "does not admit native writes"):
                            bridge.call(operation, *arguments)
                    with self.assertRaisesRegex(ValueError, "does not admit native writes"):
                        bridge.save_content(None, {}, b"")
                    with self.assertRaises(sqlite3.OperationalError):
                        connection.execute("UPDATE workspace_metadata SET updated_at='forbidden'")
            with closing(schema._connect_workspace(Path(fixture.temporary.name) / "unprofiled.sqlite3")) as mutable:
                with self.assertRaisesRegex(ValueError, "genuine read-only"):
                    native.attach(mutable)
            with patch.dict(os.environ, {"RH_NATIVE_INDEX_READER_ADMISSION_SHA256": "0" * 64}):
                with self.assertRaisesRegex(ValueError, "digest differs"):
                    store_module.WorkspaceStore.open_sealed_read_only(paths)
            with patch.dict(os.environ):
                os.environ.pop("RH_NATIVE_INDEX_READER_ADMISSION")
                os.environ.pop("RH_NATIVE_INDEX_READER_ADMISSION_SHA256")
                with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "without compatible-reader admission"):
                    store_module.WorkspaceStore.open_sealed_read_only(paths)
        self.assertEqual(paths.database.read_bytes(), before)
        with original.direct_recovery_read_scope():
            self.assertEqual(original.read_owner_content_search_page(**query, revision_scope="current_at_cut"),
                             expected["current_at_cut"])
        # The replacement does not turn compatibility into trust of malformed
        # original provenance. Corrupt only this disposable tiny fixture after
        # the unchanged-byte/read comparison above has finished.
        from research_core import workspace_recovery as recovery
        recovery._remove_windows_write_deny(paths.database)
        recovery._make_owner_writable(paths.database)
        with sqlite3.connect(paths.database) as corrupt:
            corrupt.execute("UPDATE rhx_store_profile SET witness_sha256=? WHERE singleton=1", ("0" * 64,))
        recovery._make_owner_read_only(paths.database)
        recovery._apply_windows_write_deny(paths.database, deny_delete=False)
        with patch.dict(os.environ, reader_environment):
            with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "witness fields"):
                store_module.WorkspaceStore.open_sealed_read_only(paths)


if __name__ == "__main__":
    unittest.main()
