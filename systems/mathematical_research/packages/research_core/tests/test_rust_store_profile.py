"""Actual Store current-write qualification for the disposable native profile.

No speed threshold, direct-delta stand-in, historical-current fallback or claim
of complete native audit. The prepared extension is required; no local build.
"""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import json
import sqlite3
import sys
import unittest
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for path in (PACKAGE_ROOT, TEST_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from research_core import workspace_schema as schema
from research_core import workspace_store as store_module
from research_core import owner_content_index as index_module
from research_core.owner_content_projection import PROFILE_SHA256
from rust_index_engine_adapter import RustIndexConnection
from rust_store_profile import ExperimentalStoreProfile
import test_workspace_store_successor_writes as writer_fixture


class RustStoreProfileTests(unittest.TestCase):
    def _fixture(self):
        fixture = writer_fixture.SuccessorWorkspaceWriterTests(methodName="runTest")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        return fixture

    @staticmethod
    def _rows(connection):
        tables = tuple(str(row[0]) for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*' ORDER BY name"))
        return {name: tuple(sorted((tuple(row) for row in connection.execute(f'SELECT * FROM "{name}"')), key=repr))
                for name in tables}

    @staticmethod
    def _old_rows(connection, cut):
        rows = {}
        for name, column in (("project_commit", "commit_no"),
                             ("transition_journal", "project_commit_no"),
                             ("command_result", "project_commit_no")):
            rows[name] = tuple(tuple(row) for row in connection.execute(
                f"SELECT * FROM {name} WHERE {column}<=? ORDER BY {column}", (cut,)))
        return rows

    def _introduce(self, fixture, profile, **kwargs):
        return profile.introduce(fixture.store, lease=fixture.lease,
            command_id="native-store-profile.introduction", created_at="2026-10-04T00:00:00+00:00", **kwargs)

    def test_explicit_introduction_and_real_store_writes(self):
        fixture = self._fixture()
        fixture._commit_context(context_id="context.native-original",
            payload={"purpose": "original exact scientific text"}, command_id="native.original",
            expected_revision=None, expected_digest=None)
        prior = fixture.store.read_context_revision("context.native-original")
        old_metadata = fixture.store.read_metadata()
        cut = old_metadata["current_project_commit"]
        with fixture.store.snapshot_connection() as connection:
            old_history = self._old_rows(connection, cut)
            old_rows = self._rows(connection)
            old_schema = schema.verify_schema_contract(connection)
        profile = ExperimentalStoreProfile(fixture.store.paths.database)
        with profile:
            receipt = self._introduce(fixture, profile)
            self.assertEqual(receipt["introduction_project_commit"], cut + 1)
            self.assertGreater(receipt["imported_sources"]["retained"], 0)
            self.assertEqual(fixture.store.read_context_revision("context.native-original"), prior)
            with fixture.store.snapshot_connection() as connection:
                self.assertEqual(self._old_rows(connection, cut), old_history)
                introduced = self._rows(connection)
                # Only an introduction envelope and projection cut changed;
                # prior science, custody, writer, and incumbent pages survive.
                changed = {"project_commit", "transition_journal", "command_result",
                           "workspace_metadata", "current_dependency_projection"}
                for name, rows in old_rows.items():
                    if name not in changed:
                        self.assertEqual(introduced[name], rows, name)
                verified = profile.verify_schema_contract(connection)
                self.assertNotEqual(verified.schema_object_digest, old_schema.schema_object_digest)
                selected = store_module._root6_schema_contract_at_cut(connection,
                    project_commit_no=cut, physical_schema=verified)
                self.assertEqual(selected["schema_object_digest"], old_schema.schema_object_digest)
                old_binding = store_module._root6_transition_bindings_at_cut(connection,
                    project_id=fixture.store.project_id, project_commit_no=cut)
                self.assertEqual(old_binding.owner_content_index["contract_version"], 2)
                self.assertNotIn("prototype", old_binding.owner_content_index)
                native = profile.witness(connection)["initial_index_descriptor"]
                # A nested unrelated connection must clear native admission,
                # even while an owned Store read holds its descriptor scope.
                with closing(sqlite3.connect(":memory:")) as foreign:
                    foreign_validator = profile._bound(
                        lambda _connection: index_module.validate_descriptor(native, PROFILE_SHA256))
                    with self.assertRaisesRegex(ValueError, "exact experimental Store connection"):
                        foreign_validator(foreign)
            with self.assertRaisesRegex(ValueError, "exact experimental Store connection"):
                index_module.validate_descriptor(native, PROFILE_SHA256)
            first = fixture._commit_context(context_id="context.native-new",
                payload={"purpose": "new complete Store bridge result"}, command_id="native.new",
                expected_revision=None, expected_digest=None)
            self.assertEqual(first.project_commit, cut + 2)
            first_head = fixture.store.read_context_revision("context.native-new")
            second = fixture._commit_context(context_id="context.native-new",
                payload={"purpose": "revised complete Store bridge result"}, command_id="native.revised",
                expected_revision=first_head["revision"], expected_digest=first_head["payload_digest"])
            self.assertEqual(second.project_commit, cut + 3)
            self.assertEqual(fixture.store.read_metadata()["current_writer_epoch"], fixture.lease.epoch)
            with fixture.store.snapshot_connection() as connection:
                self.assertEqual(self._old_rows(connection, cut), old_history)
                binding = store_module._root6_transition_bindings_at_cut(connection,
                    project_id=fixture.store.project_id, project_commit_no=second.project_commit)
                self.assertEqual(binding.owner_content_index["prototype"], "rhx-index-v1")
                self.assertFalse(profile.bridge(connection).stats()["staged"])
            with fixture.store.direct_recovery_read_scope():
                found = fixture.store.read_owner_content_search_page(mission_id=fixture.mission_id,
                    projection_variant="root", kinds=("context",), fields=("content",),
                    query="revised complete Store bridge result", source_project_commit=second.project_commit,
                    revision_scope="current_at_cut")
            self.assertEqual(len(found["items"]), 1)
            with fixture.store.direct_recovery_read_scope():
                historical = fixture.store.read_owner_content_search_page(mission_id=fixture.mission_id,
                    projection_variant="root", kinds=("context",), fields=("content",),
                    query="original exact scientific text", source_project_commit=cut,
                    revision_scope="current_at_cut")
                self.assertEqual([item["reference"] for item in historical["items"]], [{
                    "kind": "context", "identity": "context.native-original",
                    "revision": prior["revision"], "payload_sha256": prior["payload_digest"]}])
                absent = fixture.store.read_owner_content_search_page(mission_id=fixture.mission_id,
                    projection_variant="root", kinds=("context",), fields=("content",),
                    query="revised complete Store bridge result", source_project_commit=cut,
                    revision_scope="current_at_cut")
                self.assertEqual(absent["items"], ())
                self.assertFalse(absent["has_more"])
        # A native descriptor/table is not silently accepted by production's
        # ordinary schema12 validator outside the test's explicit profile owner.
        with closing(schema._connect_workspace(fixture.store.paths.database)) as connection:
            with self.assertRaises(schema.WorkspaceSchemaError):
                schema.verify_schema_contract(connection)
        # A new experimental scope/connection must authenticate persisted state,
        # not reuse an in-memory introduction receipt from the first scope.
        with ExperimentalStoreProfile(fixture.store.paths.database):
            self.assertEqual(fixture.store.read_context_revision("context.native-original"), prior)

    def test_introduction_rollback_and_exact_schema_guards(self):
        fixture = self._fixture()
        with fixture.store.snapshot_connection() as connection:
            before = self._rows(connection)
        profile = ExperimentalStoreProfile(fixture.store.paths.database)
        with profile:
            def fail_before_commit(_phase, _connection):
                raise RuntimeError("injected before introduction commit")
            with self.assertRaisesRegex(RuntimeError, "injected"):
                self._introduce(fixture, profile, fault_hook=fail_before_commit)
            with fixture.store.snapshot_connection() as connection:
                self.assertEqual(self._rows(connection), before)
                schema.verify_schema_contract(connection)
            self._introduce(fixture, profile)
            with closing(schema._connect_workspace(fixture.store.paths.database)) as connection:
                for statement in (
                    "CREATE TABLE unrelated_injected_table(value TEXT)",
                    "CREATE TEMP TABLE unrelated_temporary_table(value TEXT)",
                    # '_' in LIKE would wrongly hide this legal malicious name.
                    "CREATE TEMP TRIGGER sqlitex_guard BEFORE INSERT ON main.rhx_index_pages "
                    "BEGIN SELECT RAISE(IGNORE); END",
                    "ALTER TABLE rhx_index_pages ADD COLUMN unbound TEXT",
                    "UPDATE rhx_store_profile SET witness_sha256='ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff'",
                ):
                    connection.execute("SAVEPOINT guard")
                    try:
                        connection.execute(statement)
                        with self.assertRaises((store_module.WorkspaceIntegrityError, schema.WorkspaceSchemaError)):
                            profile.verify_schema_contract(connection)
                    finally:
                        connection.execute("ROLLBACK TO guard")
                        connection.execute("RELEASE guard")
                    profile.verify_schema_contract(connection)
                original = connection.execute("SELECT witness_json FROM rhx_store_profile").fetchone()[0]
                altered = json.loads(original)
                altered["source_project_commit"] += 1
                encoded = store_module.canonical_payload(altered)
                connection.execute("SAVEPOINT guard")
                try:
                    connection.execute("UPDATE rhx_store_profile SET witness_json=?,witness_sha256=?",
                        (encoded.text, encoded.sha256))
                    with self.assertRaises(store_module.WorkspaceIntegrityError):
                        profile.verify_schema_contract(connection)
                finally:
                    connection.execute("ROLLBACK TO guard")
                    connection.execute("RELEASE guard")

    def test_real_store_finalize_failure_rolls_back_all_domains(self):
        fixture = self._fixture()
        with ExperimentalStoreProfile(fixture.store.paths.database) as profile:
            self._introduce(fixture, profile)
            with fixture.store.snapshot_connection() as connection:
                before = self._rows(connection)
            actual_finalize = RustIndexConnection.finalize
            cuts = []
            def fail_after_finalize(bridge, previous, successor):
                result = actual_finalize(bridge, previous, successor)
                metadata = bridge.connection.execute("SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()
                cuts.append(metadata["current_project_commit"])
                raise RuntimeError("injected after native finalization before Store COMMIT")
            with patch.object(RustIndexConnection, "finalize", fail_after_finalize):
                with self.assertRaisesRegex(RuntimeError, "injected after native"):
                    fixture._commit_context(context_id="context.native-rollback",
                        payload={"purpose": "must be wholly rolled back"}, command_id="native.rollback",
                        expected_revision=None, expected_digest=None)
            self.assertEqual(len(cuts), 1)
            with fixture.store.snapshot_connection() as connection:
                self.assertEqual(self._rows(connection), before)
                profile.verify_schema_contract(connection)
                self.assertFalse(profile.bridge(connection).stats()["staged"])
            # Reconciliation established exact rollback; this is a controlled
            # fixture retry, not automatic retry of an unknown remote outcome.
            result = fixture._commit_context(context_id="context.native-rollback",
                payload={"purpose": "must be wholly rolled back"}, command_id="native.rollback",
                expected_revision=None, expected_digest=None)
            replay = fixture._commit_context(context_id="context.native-rollback",
                payload={"purpose": "must be wholly rolled back"}, command_id="native.rollback",
                expected_revision=None, expected_digest=None)
            self.assertFalse(result.replayed)
            self.assertTrue(replay.replayed)
            self.assertEqual(result.project_commit, replay.project_commit)


if __name__ == "__main__":
    unittest.main()
