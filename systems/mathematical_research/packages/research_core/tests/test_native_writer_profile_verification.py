"""Short profile-proof windows on an actual installed native Store writer."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

from research_core import native_store, native_store_profile as profile, release_native_runtime
from research_core import workspace_schema as schema, workspace_store
from research_core.canonical_snapshot import load_canonical_snapshot
from research_core.scientific_target import BSD
from research_core.workspace_paths import WorkspacePaths


class NativeWriterProfileVerificationTests(unittest.TestCase):
    def setUp(self):
        library = os.environ.get("RH_NATIVE_INDEX_LIBRARY")
        if not library:
            self.skipTest("requires a staging-installed release with its sealed native library")
        release = Path(library).resolve().parent.parent
        if not (release / release_native_runtime.BINDING_NAME).is_file():
            self.skipTest("requires the installed native compatibility binding")
        self.enterContext(release_native_runtime.release_native_environment(release))
        workspace = Path(self.enterContext(tempfile.TemporaryDirectory())) / "workspace"
        snapshot = load_canonical_snapshot(release, project_id=BSD.project_id, source_commit=release.name)
        self.assertTrue(snapshot.ok, snapshot.failure)
        self.store = workspace_store.WorkspaceStore.initialize_direct_mission_workspace(
            WorkspacePaths.from_root(workspace), project_id=BSD.project_id,
            canonical_snapshot=snapshot.value, actor="installed-writer-profile-test",
        )

    def test_writer_reuses_only_one_immutable_interval(self):
        with closing(schema._connect_workspace(self.store.paths.database)) as writer:
            self.assertIsNotNone(native_store.bridge_for(writer).installed_compatibility)
            writer.execute("BEGIN IMMEDIATE")
            # Prepare this exact SQL before installing the temporary authorizer.
            previously_prepared = "UPDATE workspace_metadata SET project_id=project_id WHERE 0"
            writer.execute(previously_prepared)
            with (
                mock.patch.object(profile, "_verify_witness", wraps=profile._verify_witness) as verify_witness,
                mock.patch.object(profile, "_verify_physical_contract", wraps=profile._verify_physical_contract) as verify_schema,
            ):
                with profile._writer_profile_verification(writer):
                    original = profile.witness(writer)
                    contract = profile.physical_contract(writer)
                    with profile._writer_profile_verification(writer):
                        self.assertEqual(profile.witness(writer), original)
                        self.assertEqual(profile.physical_contract(writer), contract)
                    for forbidden in (previously_prepared, "CREATE TABLE profile_ddl_probe(value)",
                                      "ATTACH ':memory:' AS alternate", "PRAGMA user_version=123",
                                      "SAVEPOINT profile_probe", "COMMIT", "ROLLBACK"):
                        with self.subTest(sql=forbidden), self.assertRaises(sqlite3.DatabaseError):
                            writer.execute(forbidden)
                    # Native control functions can change C/Rust state before
                    # they reach any SQLite DML instruction.
                    for sql in ("SELECT rhx_abort()", "SELECT rhx_configure('{}')"):
                        with self.subTest(sql=sql), self.assertRaisesRegex(sqlite3.DatabaseError, "not authorized"):
                            writer.execute(sql)
                    for replacement in (None, lambda *_: sqlite3.SQLITE_OK):
                        with self.assertRaises(sqlite3.ProgrammingError):
                            writer.set_authorizer(replacement)
                    self.assertTrue(writer.in_transaction)
                    self.assertEqual((verify_witness.call_count, verify_schema.call_count), (1, 1))
                    # The public read owner can verify independently during this
                    # write transaction, then restore the original writer's proof.
                    with self.store.direct_recovery_read_scope():
                        reader = self.store._direct_recovery_read_connection.get()
                        self.assertIsNot(reader, writer)
                        self.assertEqual(profile.witness(reader), original)
                        self.assertEqual(profile.physical_contract(reader), contract)
                        once = (verify_witness.call_count, verify_schema.call_count)
                        self.assertGreaterEqual(once[0], 2)
                        self.assertGreaterEqual(once[1], 2)
                        self.assertEqual(profile.witness(reader), original)
                        self.assertEqual(profile.physical_contract(reader), contract)
                        self.assertEqual((verify_witness.call_count, verify_schema.call_count), once)
                    self.assertEqual(profile.witness(writer), original)
                    self.assertEqual(profile.physical_contract(writer), contract)
                    self.assertEqual((verify_witness.call_count, verify_schema.call_count), once)

                writer.execute(previously_prepared)
                # Rolled-back changes and a re-opened transaction may reuse the
                # connection, never the preceding interval's cached proof.
                writer.execute("CREATE TABLE profile_ddl_probe(value)")
                with profile._writer_profile_verification(writer):
                    with self.assertRaises(workspace_store.WorkspaceIntegrityError):
                        profile.physical_contract(writer)
                writer.rollback()
                writer.execute("BEGIN IMMEDIATE")
                with profile._writer_profile_verification(writer):
                    self.assertEqual(profile.witness(writer), original)
                    self.assertEqual(profile.physical_contract(writer), contract)
                self.assertEqual((verify_witness.call_count, verify_schema.call_count), (once[0] + 1, once[1] + 2))
                writer.rollback()

    def test_aborted_window_and_reopened_connection_recheck_witness(self):
        with closing(schema._connect_workspace(self.store.paths.database)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            with self.assertRaisesRegex(RuntimeError, "stop verifying"):
                with profile._writer_profile_verification(writer):
                    original = profile.witness(writer)
                    raise RuntimeError("stop verifying")
            writer.execute("UPDATE rhx_store_profile SET witness_sha256=? WHERE singleton=1", ("0" * 64,))
            with profile._writer_profile_verification(writer):
                with self.assertRaises(workspace_store.WorkspaceIntegrityError):
                    profile.witness(writer)
            writer.rollback()
        with closing(schema._connect_workspace(self.store.paths.database)) as reopened:
            reopened.execute("BEGIN IMMEDIATE")
            with mock.patch.object(profile, "_verify_witness", wraps=profile._verify_witness) as verify:
                with profile._writer_profile_verification(reopened):
                    self.assertEqual(profile.witness(reopened), original)
                    self.assertEqual(profile.witness(reopened), original)
                self.assertEqual(verify.call_count, 1)
            reopened.rollback()

    def test_caller_authorizer_keeps_ownership_and_checks_stay_uncached(self):
        with closing(schema._connect_workspace(self.store.paths.database)) as writer:
            # The caller permits profile reads and refuses one specific table.
            def authorize(action, table, _column, _database, _trigger):
                if action == sqlite3.SQLITE_DELETE and table == "workspace_metadata":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            writer.execute("BEGIN IMMEDIATE")
            writer.set_authorizer(authorize)
            with mock.patch.object(profile, "_verify_witness", wraps=profile._verify_witness) as verify:
                with profile._writer_profile_verification(writer):
                    profile.witness(writer)
                    profile.witness(writer)
                    self.assertEqual(verify.call_count, 2)
                    writer.execute("CREATE TEMP TABLE caller_side_effect(value)")
                    with self.assertRaises(sqlite3.DatabaseError):
                        writer.execute("DELETE FROM workspace_metadata WHERE 0")
                with self.assertRaises(sqlite3.DatabaseError):
                    writer.execute("DELETE FROM workspace_metadata WHERE 1=0")
                writer.rollback()
