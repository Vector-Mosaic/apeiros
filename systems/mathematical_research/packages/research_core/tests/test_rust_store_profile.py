"""Actual Store current-write qualification for the disposable native profile.

No speed threshold, direct-delta stand-in, historical-current fallback or claim
of complete native audit. The prepared extension is required; no local build.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from pathlib import Path
import json
import sqlite3
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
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
import rust_index_engine_adapter as native_adapter
from rust_store_profile import ExperimentalStoreProfile, NativeStoreWork
import test_workspace_store_successor_writes as writer_fixture


class NativeImportBatchTests(unittest.TestCase):
    def _bridge(self):
        bridge = object.__new__(RustIndexConnection)
        calls = []
        def call(name, payload):
            self.assertEqual(name, "rhx_import")
            calls.append(payload)
            return {"batch": len(calls)}
        bridge._call_serialized = call
        return bridge, calls

    def test_exact_utf8_envelope_bound_preserves_order_and_single_encoding(self):
        for scope in ("retained", "current"):
            with self.subTest(scope=scope):
                bridge, calls = self._bridge()
                sources = [{"document": '\u03b4"\\' + str(index)} for index in range(3)]
                envelope = {"action": "append", "retained": [], "current": []}
                envelope[scope] = sources[:2]
                exact_limit = len(native_adapter._json(envelope).encode("utf-8"))
                with patch.object(native_adapter, "_IMPORT_JSON_BYTES", exact_limit), patch.object(
                        native_adapter, "source_envelope", side_effect=lambda value: value) as encode:
                    batches = list(bridge.import_source_batches(iter(sources), scope=scope))
                self.assertEqual([count for _, count in batches], [2, 1])
                self.assertEqual(len(calls[0].encode("utf-8")), exact_limit)
                self.assertTrue(all(len(value.encode("utf-8")) <= exact_limit for value in calls))
                self.assertEqual([source for value in calls for source in json.loads(value)[scope]], sources)
                self.assertTrue(all(json.loads(value)["current" if scope == "retained" else "retained"] == [] for value in calls))
                self.assertEqual(encode.call_count, len(sources))

    def test_count_bound_empty_stream_and_oversized_source_rejection(self):
        bridge, calls = self._bridge()
        with patch.object(native_adapter, "source_envelope", side_effect=lambda value: value):
            self.assertEqual(list(bridge.import_source_batches((), scope="current")), [])
            batches = list(bridge.import_source_batches(({"n": n} for n in range(33)), scope="retained"))
            self.assertEqual([count for _, count in batches], [32, 1])
            self.assertEqual([source["n"] for value in calls for source in json.loads(value)["retained"]], list(range(33)))
            calls.clear()
            with patch.object(native_adapter, "_IMPORT_JSON_BYTES", 64):
                with self.assertRaisesRegex(ValueError, "^native introduction single source exceeds experimental request limit$"):
                    list(bridge.import_source_batches(({"document": "private-source" * 20},), scope="current"))
            self.assertEqual(calls, [])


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
        from research_core import native_store as native
        from test_native_store import NativeStoreColdOpenTests

        # Use the real production witness/admission owner, not the obsolete
        # experimental profile's monkeypatched schema and fixture-only bridge.
        setup = NativeStoreColdOpenTests(methodName="runTest")
        self.addCleanup(setup.doCleanups)
        fixture = setup.fixture()
        setup.quiesce(fixture)
        setup.introduce(fixture)
        fixture.store = store_module.WorkspaceStore.open(fixture.store.paths,
            expected_project_id=fixture.store.project_id)
        metadata = fixture.store.read_metadata()
        fixture.lease = fixture.store.claim_writer(owner="successor-writer-test",
            creation_basis="native-rollback-test",
            expected_project_commit=metadata["current_project_commit"],
            expected_root_digest=metadata["current_root_digest"],
            expected_canonical_authority_digest=metadata["canonical_authority_digest"])
        with fixture.store.snapshot_connection() as connection:
            before = self._rows(connection)
            before_cut = connection.execute(
                "SELECT current_project_commit FROM workspace_metadata WHERE singleton=1").fetchone()[0]
            self.assertIsInstance(native.bridge_for(connection), native.NativeConnection)

        # These wrappers observe actual production calls and inject only after
        # native finalization. They do not replace profile or source admission.
        failed_work = NativeStoreWork()
        actual_apply = native.NativeIndex.apply_delta
        actual_retire = native.NativeIndex.retire_previous_root
        actual_call = native.NativeConnection.call
        actual_connection = store_module.WorkspaceStore._connection
        cuts = []

        def observe_apply(index, *args, **kwargs):
            observed = SimpleNamespace(connection=index.connection,
                stats=lambda: index.bridge.call("rhx_stats"))
            failed_work.begin_apply(observed)
            return actual_apply(index, *args, **kwargs)

        def observe_retire(index, previous):
            self.assertIs(index.connection, failed_work.bridge.connection)
            result = actual_retire(index, previous)
            failed_work.finalized(failed_work.bridge)
            return result

        def fail_after_finalize(bridge, name, *arguments):
            result = actual_call(bridge, name, *arguments)
            if name == "rhx_finalize":
                self.assertTrue(bridge.connection.in_transaction)
                metadata = bridge.connection.execute(
                    "SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()
                cuts.append(metadata["current_project_commit"])
                raise RuntimeError("injected after native finalization before Store COMMIT")
            return result

        @contextmanager
        def observe_connection(store, *args, **kwargs):
            borrowed = (store._checkpoint_write_connection.get() is not None
                        or store._direct_recovery_read_connection.get() is not None)
            with actual_connection(store, *args, **kwargs) as connection:
                try:
                    yield connection
                finally:
                    if not borrowed:
                        failed_work.closing_connection(connection)

        with (patch.object(native.NativeIndex, "apply_delta", observe_apply),
              patch.object(native.NativeIndex, "retire_previous_root", observe_retire),
              patch.object(native.NativeConnection, "call", fail_after_finalize),
              patch.object(store_module.WorkspaceStore, "_connection", observe_connection)):
            with self.assertRaisesRegex(RuntimeError, "injected after native"):
                fixture._commit_context(context_id="context.native-rollback",
                    payload={"purpose": "must be wholly rolled back"}, command_id="native.rollback",
                    expected_revision=None, expected_digest=None)
        partial = failed_work.snapshot()
        self.assertEqual(partial["apply_calls"], 1)
        self.assertEqual(partial["successful_finalizations"], 0)
        self.assertEqual(partial["stats_snapshots"], 1)
        self.assertEqual(partial["observation_errors"], 0)
        self.assertEqual(partial["connection_in_transaction"], 0)
        self.assertGreater(partial["counters"]["page_bytes_staged"], 0)
        self.assertEqual(cuts, [before_cut + 1])
        with fixture.store.snapshot_connection() as connection:
            self.assertEqual(self._rows(connection), before)
            schema.verify_schema_contract(connection)
            self.assertFalse(native.bridge_for(connection).call("rhx_stats")["staged"])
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


class NativeStoreWorkTests(unittest.TestCase):
    def test_operation_scopes_isolate_and_keep_one_final_numeric_snapshot(self):
        with TemporaryDirectory() as temporary:
            database = Path(temporary) / "workspace.sqlite"
            database.touch()
            profile = ExperimentalStoreProfile(database)
            connection = SimpleNamespace(in_transaction=False)
            calls = []
            counters = {"page_loads": 11, "temporal_scratch_peak_bytes": 37,
                        "sqlite_tempbuf_spill_bytes_available": 0, "blob_body_bytes_flushed": 13}
            def stats():
                calls.append(1)
                return {"counters": counters, "staged": False}
            bridge = SimpleNamespace(connection=connection, stats=stats)
            with profile.capture_work() as first:
                first.begin_apply(bridge)
                with profile.capture_work() as nested:
                    self.assertIs(profile._operation_work.get(), nested)
                    self.assertEqual(nested.snapshot(), {})
                    nested.closing_connection(connection)
                self.assertIs(profile._operation_work.get(), first)
                first.finalized(bridge)
                first.closing_connection(SimpleNamespace(in_transaction=False))
                first.closing_connection(connection)
                first.closing_connection(connection)
            self.assertIsNone(profile._operation_work.get())
            with profile.capture_work() as next_operation:
                self.assertEqual(next_operation.snapshot(), {})
            self.assertEqual(calls, [1])
            result = first.snapshot()
            self.assertEqual(result["counters"], counters)
            self.assertNotIn("sqlite_tempbuf_spill_bytes", result["counters"])
            counters["page_loads"] = 99
            result["counters"]["page_loads"] = 100
            self.assertEqual(first.snapshot()["counters"]["page_loads"], 11)

    def test_bad_snapshot_is_diagnostic_without_counter_content(self):
        for invalid in ({"private material": 1}, {"page_loads": True}, {"page_loads": -1},
                        {"page_loads": 2**64}, {"page_loads": "private material"}):
            with self.subTest(shape=type(next(iter(invalid.values()))).__name__):
                connection = SimpleNamespace(in_transaction=False)
                bridge = SimpleNamespace(connection=connection,
                    stats=lambda: {"counters": invalid, "staged": False})
                work = NativeStoreWork()
                work.begin_apply(bridge)
                work.closing_connection(connection)
                self.assertEqual(work.snapshot(), {"apply_calls": 1, "successful_finalizations": 0,
                    "stats_snapshots": 1, "observation_errors": 1, "counters": {}})


if __name__ == "__main__":
    unittest.main()
