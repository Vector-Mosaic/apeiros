"""Actual Store current-write qualification for the disposable native profile.

No speed threshold, direct-delta stand-in, historical-current fallback or claim
of complete native audit. The prepared extension is required; no local build.
"""
from __future__ import annotations

from pathlib import Path
import json
import sqlite3
import sys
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
from rust_index_engine_adapter import RustIndexConnection
import rust_index_engine_adapter as native_adapter
from research_core import native_store as native
from rust_store_profile import retained_epoch_writer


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
    @staticmethod
    def _rows(connection):
        tables = tuple(str(row[0]) for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*' ORDER BY name"))
        return {name: tuple(sorted((tuple(row) for row in connection.execute(f'SELECT * FROM "{name}"')), key=repr))
                for name in tables}

    def test_real_store_finalize_failure_rolls_back_all_domains(self):
        fixture = retained_epoch_writer(self)
        with fixture.store.snapshot_connection() as connection:
            before = self._rows(connection)
            before_cut = connection.execute(
                "SELECT current_project_commit FROM workspace_metadata WHERE singleton=1").fetchone()[0]
            self.assertIsInstance(native.bridge_for(connection), native.NativeConnection)

        actual_call = native.NativeConnection.call
        cuts = []

        def fail_after_finalize(bridge, name, *arguments):
            result = actual_call(bridge, name, *arguments)
            if name == "rhx_finalize":
                self.assertTrue(bridge.connection.in_transaction)
                metadata = bridge.connection.execute(
                    "SELECT * FROM workspace_metadata WHERE singleton=1").fetchone()
                cuts.append(metadata["current_project_commit"])
                raise RuntimeError("injected after native finalization before Store COMMIT")
            return result

        with native.capture_native_work() as failed_work, patch.object(
                native.NativeConnection, "call", fail_after_finalize):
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
            schema.verify_schema_contract(connection, schema_version=12)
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
        connection = SimpleNamespace(in_transaction=False)
        calls = []
        counters = {"page_loads": 11, "temporal_scratch_peak_bytes": 37,
                    "sqlite_tempbuf_spill_bytes_available": 0, "blob_body_bytes_flushed": 13}
        def stats(name):
            self.assertEqual(name, "rhx_stats")
            calls.append(1)
            return {"counters": counters, "staged": False}
        bridge = SimpleNamespace(connection=connection, call=stats)
        with native.capture_native_work() as first:
            first.begin_apply(bridge)
            with native.capture_native_work() as nested:
                self.assertIs(native._ACTIVE_NATIVE_WORK.get(), nested)
                self.assertEqual(nested.snapshot()["apply_calls"], 0)
                nested.closing_connection(connection)
            self.assertIs(native._ACTIVE_NATIVE_WORK.get(), first)
            first.finalized(bridge)
            first.closing_connection(SimpleNamespace(in_transaction=False))
            first.closing_connection(bridge)
            first.closing_connection(bridge)
        self.assertIsNone(native._ACTIVE_NATIVE_WORK.get())
        with native.capture_native_work() as next_operation:
            self.assertEqual(next_operation.snapshot()["stats_snapshots"], 0)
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
                    call=lambda _name: {"counters": invalid, "staged": False})
                work = native.NativeStoreWork()
                work.begin_apply(bridge)
                work.closing_connection(bridge)
                self.assertEqual(work.snapshot(), {"apply_calls": 1, "successful_finalizations": 0,
                    "stats_snapshots": 1, "observation_errors": 1, "counters": {}})


if __name__ == "__main__":
    unittest.main()
