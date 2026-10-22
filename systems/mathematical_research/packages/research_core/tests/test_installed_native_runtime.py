"""Actual cross-producer installed execution; run only on RH staging.

The exact 13c producer and 7e successor are supplied by the qualification owner.
Only issuer OS custody is substituted for this unprivileged tiny fixture; the
sealed descriptor/library bytes, genuine Store authority, SQLite and native
execution are real. No target-bound staging grant is inherited.
"""
from contextlib import closing
from dataclasses import replace
import os
from pathlib import Path
import shutil
import sqlite3
import unittest
from unittest.mock import patch

from research_core import native_store as native
from research_core import native_store_profile as profile
from research_core import release_native_runtime as runtime
from research_core import workspace_store as store_module
from research_core.json_support import canonical_json_bytes
from research_core.owner_content_projection import projection_profile_digest


_KEYS = ("RH_NATIVE_INDEX_WRITER_TEST_LIBRARY", "RH_NATIVE_INDEX_WRITER_TEST_SHA256",
    "RH_NATIVE_INDEX_INSTALLED_TEST_LIBRARY", "RH_NATIVE_INDEX_INSTALLED_TEST_SHA256",
    "RH_NATIVE_INDEX_INSTALLED_TEST_QUALIFICATION_SHA256")


@unittest.skipUnless(all(os.environ.get(key) for key in _KEYS),
                     "requires actual producer/replacement staging libraries and qualification evidence")
class InstalledNativeLoadedTests(unittest.TestCase):
    def test_installed_cross_producer_write_rollback_and_cold_readers(self):
        import test_native_store as fixtures
        producer = {"RH_NATIVE_INDEX_LIBRARY": os.environ["RH_NATIVE_INDEX_WRITER_TEST_LIBRARY"],
                    "RH_NATIVE_INDEX_SHA256": os.environ["RH_NATIVE_INDEX_WRITER_TEST_SHA256"]}
        replacement_path = os.environ["RH_NATIVE_INDEX_INSTALLED_TEST_LIBRARY"]
        replacement_sha = os.environ["RH_NATIVE_INDEX_INSTALLED_TEST_SHA256"]
        qualification = os.environ["RH_NATIVE_INDEX_INSTALLED_TEST_QUALIFICATION_SHA256"]
        self.assertNotEqual(producer["RH_NATIVE_INDEX_SHA256"], replacement_sha)
        helper = fixtures.NativeStoreColdOpenTests(methodName="runTest")
        self.addCleanup(helper.doCleanups)
        with patch.dict(os.environ, producer):
            for key in runtime._ADMISSION_ENV:
                os.environ.pop(key, None)
            fixture = helper.fixture()
            context_id = "context.installed.compatibility"
            fixture._commit_context(context_id=context_id, payload={"purpose": "original needle"},
                command_id="installed.original", expected_revision=None, expected_digest=None)
            prior = fixture.store.read_context_revision(context_id)
            helper.quiesce(fixture)
            introduction = helper.introduce(fixture)
            self.assertEqual(introduction["native_sha256"], producer["RH_NATIVE_INDEX_SHA256"])
            paths = fixture.store.paths
            with fixture.store.snapshot_connection() as connection:
                original_request = tuple(connection.execute(
                    "SELECT request_sha256,request_json FROM rhx_rebuild_job").fetchone())
                native_profile = native.bridge_for(connection).profile_digest
            release = Path(fixture.temporary.name) / ("a" * 40)
            (release / "native").mkdir(parents=True)
            library = release / runtime.LIBRARY_NAME
            shutil.copyfile(replacement_path, library)
            descriptor = {"schema": runtime.COMPATIBLE_SCHEMA, "release_sha": release.name,
                "library": runtime.LIBRARY_NAME, "library_sha256": replacement_sha,
                "qualification_sha256": qualification, "compatibility": {
                    "mode": native.INSTALLED_COMPATIBILITY_MODE,
                    "producer_native_sha256": introduction["native_sha256"],
                    "format_id": native.LEGACY_FORMAT_ID, "projection_digest": projection_profile_digest(),
                    "projection_profile_digest": native_profile, "qualification_sha256": qualification}}
            record = release / runtime.BINDING_NAME
            record.write_bytes(canonical_json_bytes(descriptor))
            record.chmod(0o444)
            library.chmod(0o444)
            (release / "native").chmod(0o555)
            release.chmod(0o555)
            def unseal_release():
                release.chmod(0o755)
                (release / "native").chmod(0o755)
                record.chmod(0o600)
                library.chmod(0o600)
            self.addCleanup(unseal_release)
            with patch.dict(os.environ), patch.object(native, "_admission_custody"):
                for key in runtime._LIBRARY_ENV + runtime._ADMISSION_ENV:
                    os.environ.pop(key, None)
                with runtime.release_native_environment(release):
                    binding = native._INSTALLED_RUNTIME_COMPATIBILITY.get()
                    fixture.store = store_module.WorkspaceStore.open(paths)
                    metadata = fixture.store.read_metadata()
                    with self.assertRaises(store_module.StaleCommandError):
                        fixture.store.claim_writer(owner="installed-successor-fixture",
                            creation_basis="qualified-installed-format-compatible-runtime",
                            expected_project_commit=metadata["current_project_commit"],
                            expected_root_digest=metadata["current_root_digest"],
                            expected_canonical_authority_digest="0" * 64)
                    self.assertEqual(fixture.store.read_metadata(), metadata)
                    fixture.lease = fixture.store.claim_writer(owner="installed-successor-fixture",
                        creation_basis="qualified-installed-format-compatible-runtime",
                        expected_project_commit=metadata["current_project_commit"],
                        expected_root_digest=metadata["current_root_digest"],
                        expected_canonical_authority_digest=metadata["canonical_authority_digest"])
                    with native.capture_native_work() as work:
                        fixture._commit_context(context_id=context_id, payload={"purpose": "replacement needle"},
                            command_id="installed.replacement", expected_revision=prior["revision"],
                            expected_digest=prior["payload_digest"])
                    successful = work.snapshot()
                    self.assertEqual(tuple(successful[key] for key in ("apply_calls", "successful_finalizations",
                        "stats_snapshots", "observation_errors", "connection_in_transaction", "staged")),
                        (1, 1, 1, 0, 0, 0))
                    before = fixture.store.read_metadata()
                    current = fixture.store.read_context_revision(context_id)
                    with self.assertRaises(sqlite3.DatabaseError), fixture.store.direct_checkpoint_write_scope():
                        connection = fixture.store._checkpoint_write_connection.get()
                        connection.set_authorizer(lambda code, first, second, database, trigger:
                            sqlite3.SQLITE_DENY if code == sqlite3.SQLITE_TRANSACTION and first == "COMMIT"
                            else sqlite3.SQLITE_OK)
                        fixture._commit_context(context_id=context_id, payload={"purpose": "must roll back"},
                            command_id="installed.rollback", expected_revision=current["revision"],
                            expected_digest=current["payload_digest"])
                    self.assertEqual(fixture.store.read_metadata(), before)
                    self.assertEqual(fixture.store.read_context_revision(context_id), current)
                    with fixture.store.snapshot_connection() as connection:
                        bridge = native.bridge_for(connection)
                        self.assertIs(bridge.installed_compatibility, binding)
                        self.assertTrue(bridge._installed_read_only)
                        self.assertEqual(connection.execute("PRAGMA query_only").fetchone()[0], 1)
                        with self.assertRaisesRegex(ValueError, "does not admit native writes"):
                            bridge.call("rhx_abort")
                        with self.assertRaisesRegex(ValueError, "does not admit native writes"):
                            bridge.save_content(None, {})
                        with self.assertRaises(sqlite3.DatabaseError):
                            connection.execute("UPDATE workspace_metadata SET project_id=project_id")
                        # A connection keeps its authenticated immutable snapshot
                        # even when the surrounding dispatch context is nested.
                        with native._installed_compatibility_scope(None):
                            self.assertIs(bridge.installed_compatibility, binding)
                            self.assertEqual(profile.witness(connection), introduction)
                    with fixture.store.direct_recovery_read_scope():
                        connection = fixture.store._direct_recovery_read_connection.get()
                        bridge = native.bridge_for(connection)
                        self.assertEqual(profile.witness(connection), introduction)
                        bridge.installed_compatibility = replace(binding, qualification_sha256="f" * 64)
                        try:
                            with self.assertRaisesRegex(store_module.WorkspaceIntegrityError, "lost its owned read snapshot"):
                                profile.witness(connection)
                        finally:
                            bridge.installed_compatibility = binding
                    # Explicit graph/rebuild connections never acquire ordinary
                    # installed compatibility from the ambient dispatch.
                    with closing(sqlite3.connect(":memory:")) as connection:
                        explicit = native.NativeConnection(connection,
                            library_binding=(str(library), replacement_sha))
                        self.assertIsNone(explicit.installed_compatibility)
                    helper.quiesce(fixture)
                    candidate = store_module.WorkspaceStore.open(paths)
                    query = dict(mission_id=fixture.mission_id, projection_variant="root", kinds=("context",),
                        fields=("content",), query="needle",
                        source_project_commit=candidate.read_metadata()["current_project_commit"])
                    with candidate.direct_recovery_read_scope():
                        expected = {scope: candidate.read_owner_content_search_page(**query, revision_scope=scope)
                                    for scope in ("current_at_cut", "retained_history")}
                    self.assertTrue(all(page["items"] for page in expected.values()))
                    with candidate.snapshot_connection() as connection:
                        self.assertEqual(profile.witness(connection), introduction)
                        self.assertEqual(tuple(connection.execute(
                            "SELECT request_sha256,request_json FROM rhx_rebuild_job").fetchone()), original_request)
                self.assertIsNone(native._INSTALLED_RUNTIME_COMPATIBILITY.get())
                # The replacement library alone is not a cross-producer grant.
                with patch.dict(os.environ, dict(RH_NATIVE_INDEX_LIBRARY=str(library),
                                                RH_NATIVE_INDEX_SHA256=replacement_sha)):
                    with self.assertRaises((ValueError, store_module.WorkspaceIntegrityError)):
                        store_module.WorkspaceStore.open(paths)
            original = store_module.WorkspaceStore.open(paths)
            with original.direct_recovery_read_scope():
                self.assertEqual({scope: original.read_owner_content_search_page(**query, revision_scope=scope)
                                  for scope in expected}, expected)
            with original.snapshot_connection() as connection:
                self.assertEqual(profile.witness(connection), introduction)
                self.assertEqual(tuple(connection.execute(
                    "SELECT request_sha256,request_json FROM rhx_rebuild_job").fetchone()), original_request)
