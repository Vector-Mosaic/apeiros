"""Run-pump transport guards and real native merge cases; staging execution only."""
from __future__ import annotations

import json
import hashlib
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from research_core.json_support import canonical_json_bytes
from research_core.retained_rebuild_contract import RebuildContractError
from research_core.retained_rebuild_native import NativeConstruction
from research_core.retained_rebuild_run_pump import PumpStep, RunPump, _checked_records
from research_core.retained_rebuild_runs import RUN_DDL, RunFiles


class _PumpFixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="rh-run-pump-")
        self.root = Path(self.temporary.name).resolve()
        self.addCleanup(self._cleanup_files)
        self.files = RunFiles(self.root / "runs", max_segment_bytes=16 * 1024 * 1024)
        self.connection = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(self.connection.close)
        from research_core.native_store import NativeConnection
        from research_core.native_store_profile import declared_schema
        NativeConnection(self.connection)  # Missing admitted library fails this selected gate.
        self.native = NativeConstruction(self.connection)
        # Direct native fixture, not an aggregate request or worst-full-window
        # proof. Reserve the compact four-input frontier plus its small records.
        self.native.control({"action": "configure_assembly", "memory_bytes": 512 * 1024 * 1024,
            "cache_bytes": 64 * 1024 * 1024, "packed_target_bytes": 4 * 1024 * 1024,
            "max_batch_bytes": 16 * 1024 * 1024})
        self.connection.execute("BEGIN")
        for statement in declared_schema()["main"]:
            self.connection.execute(statement)
        self.native.construct({"action": "prepare", "first_page": 1})
        self.connection.execute(RUN_DDL)
        self.connection.execute("CREATE TABLE pump_test_checkpoint(singleton INTEGER PRIMARY KEY,body TEXT NOT NULL)")
        self.connection.execute("INSERT INTO pump_test_checkpoint VALUES(1,'null')")
        self.files.bind_residency(self.connection, "fixture", 8 * 1024 * 1024)
        self.addCleanup(self.files.close)
        self.pump = RunPump(self.connection, self.files, self.native, merge_fan_in=4, max_cursor_bytes=96 * 1024 * 1024)
        self.pump.install()
        self.native.construct({"action": "initialize", "scope": list(b"consumer"), "binding": list(b"c" * 32),
            "initialization": {"kind": "merge_many", "input_prefixes": [list(b"in/")], "output_prefix": list(b"out/"),
                               "duplicate_policy": "Reject", "max_cursor_bytes": 96 * 1024 * 1024}})
        self.connection.commit()

    def _cleanup_files(self):
        # Only tiny test-created framed files; no research database build exists.
        for path in self.root.rglob("*"):
            if path.is_file():
                os.chmod(path, 0o600)
        self.temporary.cleanup()

    def unit(self, action, *, rollback=False):
        self.connection.execute("BEGIN")
        try:
            result = action()
            if hasattr(result, "cursor"):
                self.connection.execute("UPDATE pump_test_checkpoint SET body=? WHERE singleton=1",
                                        (json.dumps(result.cursor),))
            self.connection.rollback() if rollback else self.connection.commit()
            if rollback:
                self.pump.invalidate_residency()
                self.native.control({"action": "discard_assembly"})
            return result
        except BaseException:
            self.connection.rollback()
            self.pump.invalidate_residency()
            self.native.control({"action": "discard_assembly"})
            raise

    def run_paths(self):
        """Both retained layouts; an empty legacy directory is not coverage."""
        return set(self.files.root.glob("*.run")) | set(self.files.sharded_root.rglob("*.run"))

    def saved(self):
        return json.loads(self.connection.execute("SELECT body FROM pump_test_checkpoint").fetchone()[0])

    def emit(self, records, *, scope=b"producer", stream=b"records/", catalog_scope=None):
        self.connection.executemany("INSERT INTO rhx_bulk_output(scope,stream,key,value) VALUES(?,?,?,?)",
                                    ((scope, stream, key, value) for key, value in records))
        return self.unit(lambda: self.pump.drain(scope, catalog_scope=catalog_scope,
                                                max_bytes=self.files.max_segment_bytes, max_rows=100))

    def close(self, *, scope=b"producer", stream=b"records/"):
        self.connection.execute(
            "INSERT INTO rhx_bulk_streams(scope,stream,output_closed) VALUES(?,?,1) "
            "ON CONFLICT(scope,stream) DO UPDATE SET output_closed=1", (scope, stream))

    def chain(self, *, scope=b"producer", stream=b"records/"):
        return {"kind": "chain", "scope": scope.hex(), "stream": stream.hex()}

    def feed(self, cursor=None, *, sequence=None, max_bytes=4096, max_rows=1, stop=False, rollback=False):
        return self.unit(lambda: self.pump.feed(sequence or self.chain(), cursor, scope=b"consumer", prefix=b"in/",
            max_bytes=max_bytes, max_rows=max_rows, should_stop=lambda: stop), rollback=rollback)

    def consume_input(self):
        for _ in range(100):
            if self.connection.execute("SELECT 1 FROM rhx_bulk_packed_output WHERE scope=?", (b"consumer",)).fetchone():
                self.unit(lambda: self.pump.drain(b"consumer", max_bytes=self.files.max_segment_bytes, max_rows=100))
            if self.connection.execute("SELECT 1 FROM rhx_bulk_packed_input WHERE scope=?", (b"consumer",)).fetchone() is None:
                return
            self.unit(lambda: self.native.construct({"action": "step", "scope": list(b"consumer"), "binding": list(b"c" * 32),
                "budget": {"max_units": 100, "max_millis": 50, "max_output_bytes": self.files.max_segment_bytes}}))
        self.fail("fixture native consumer did not consume its admitted segment")


class RunPumpTransportTests(_PumpFixture):
    def test_packed_drain_never_falls_through_and_rollback_reuses_raw_file(self):
        self.emit([(b"a", b"body")])
        self.close()
        self.feed()
        for _ in range(100):
            self.unit(lambda: self.native.construct({"action": "step", "scope": list(b"consumer"),
                "binding": list(b"c" * 32), "budget": {"max_units": 1, "max_millis": 50,
                "max_output_bytes": self.files.max_segment_bytes}}))
            pending = self.connection.execute(
                "SELECT byte_count,body FROM rhx_bulk_packed_output WHERE scope=?", (b"consumer",)).fetchone()
            if pending is not None:
                break
        else:
            self.fail("native producer did not emit its tiny packed batch")
        # These unrelated raw rows deliberately require normalization. An
        # insufficient packed allowance cannot accidentally send them to publish.
        self.connection.executemany("INSERT INTO rhx_bulk_output(scope,stream,key,value) VALUES(?,?,?,?)",
                                    [(b"consumer", b"raw/", b"z", b"1"), (b"consumer", b"raw/", b"a", b"2")])
        blocked = self.unit(lambda: self.pump.drain(b"consumer", max_bytes=1, max_rows=1))
        self.assertEqual(blocked, {"records": 0, "bytes": 0, "segments": 0, "required_bytes": pending[0]})
        first = self.unit(lambda: self.pump.drain(b"consumer", max_bytes=4096, max_rows=1), rollback=True)
        paths = self.run_paths()
        self.assertIsNotNone(self.connection.execute("SELECT 1 FROM rhx_bulk_packed_output").fetchone())
        self.assertIsNone(self.connection.execute("SELECT 1 FROM rhx_rebuild_pump_segments WHERE scope=?", (b"consumer",)).fetchone())
        repeated = self.unit(lambda: self.pump.drain(b"consumer", max_bytes=4096, max_rows=1))
        self.assertEqual(repeated, first)
        self.assertEqual(self.run_paths(), paths)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM rhx_bulk_output WHERE scope=?", (b"consumer",)).fetchone()[0], 2)
        run_id = self.connection.execute("SELECT run_id FROM rhx_rebuild_pump_segments WHERE scope=?", (b"consumer",)).fetchone()[0]
        self.assertEqual(self.files.path(run_id).read_bytes(), pending[1])

    def test_routed_drain_preserves_identical_segment_occurrences(self):
        for number in range(2):
            self.emit([(b"a", b"same")], scope=b"normalize/" + bytes([number]), catalog_scope=b"producer")
        rows = self.connection.execute("SELECT ordinal,run_id FROM rhx_rebuild_pump_segments ORDER BY ordinal").fetchall()
        self.assertEqual([row[0] for row in rows], [0, 1])
        self.assertEqual(rows[0][1], rows[1][1])
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM rhx_rebuild_runs").fetchone()[0], 1)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM rhx_bulk_output").fetchone()[0], 0)

    def test_lost_drain_transaction_keeps_queue_and_reuses_fsynced_file(self):
        self.connection.execute("INSERT INTO rhx_bulk_output(scope,stream,key,value) VALUES(?,?,?,?)",
                                (b"producer", b"records/", b"a", b"body"))
        first = self.unit(lambda: self.pump.drain(b"producer", max_bytes=4096, max_rows=1), rollback=True)
        paths = self.run_paths()
        self.assertEqual(len(paths), 1)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM rhx_rebuild_pump_segments").fetchone()[0], 0)
        repeated = self.unit(lambda: self.pump.drain(b"producer", max_bytes=4096, max_rows=1))
        self.assertEqual(first, repeated)
        self.assertEqual(self.run_paths(), paths)

    def test_collection_replays_atomically_and_closes_only_after_all_producers(self):
        self.emit([(b"a", b"same")])
        self.emit([(b"a", b"same")])
        self.close()
        database = self.root / "collection.sqlite3"
        saved_database = sqlite3.connect(database, isolation_level=None)
        try:
            self.connection.backup(saved_database)
        finally:
            saved_database.close()

        def reopen():
            # Real file-backed restart, not reuse of an in-memory pump cursor.
            from research_core.native_store import NativeConnection
            self.files.invalidate_residency()
            self.connection.close()
            self.connection = sqlite3.connect(database, isolation_level=None)
            self.addCleanup(self.connection.close)
            NativeConnection(self.connection)
            self.native = NativeConstruction(self.connection)
            self.native.control({"action": "configure_assembly", "memory_bytes": 512 * 1024 * 1024,
                "cache_bytes": 64 * 1024 * 1024, "packed_target_bytes": 4 * 1024 * 1024,
                "max_batch_bytes": 16 * 1024 * 1024})
            self.files.bind_residency(self.connection, "collection-reopen", 8 * 1024 * 1024)
            self.pump = RunPump(self.connection, self.files, self.native,
                merge_fan_in=4, max_cursor_bytes=96 * 1024 * 1024)

        reopen()
        def collect(cursor):
            return self.pump.collect_step(cursor, source_scope=b"producer", source_stream=b"records/",
                destination_scope=b"aggregate", destination_stream=b"records/", max_rows=1)
        rolled_back = self.unit(lambda: collect(None), rollback=True)
        self.assertEqual(rolled_back.cursor["next_source"], 1)
        self.assertEqual(rolled_back.records, 1)
        self.assertFalse(rolled_back.complete)
        reopen()
        self.assertIsNone(self.saved())
        self.assertIsNone(self.connection.execute(
            "SELECT 1 FROM rhx_rebuild_pump_segments WHERE scope=?", (b"aggregate",)).fetchone())
        self.assertIsNone(self.connection.execute(
            "SELECT 1 FROM rhx_rebuild_runs WHERE scope=?", (b"aggregate",)).fetchone())
        first = self.unit(lambda: collect(None))
        self.assertEqual(first.cursor, rolled_back.cursor)
        self.assertEqual(first.cursor["total_segments"], 2)
        reopen()
        self.assertEqual(self.saved(), first.cursor)
        second = self.unit(lambda: collect(self.saved()))
        self.assertEqual(second.records, 1)
        self.assertEqual(second.cursor["next_source"], 2)
        self.assertFalse(second.complete)  # Row budget is not an EOF observation.
        final = self.unit(lambda: collect(self.saved()))
        self.assertEqual(final.records, 0)
        self.assertTrue(final.complete)
        with self.assertRaisesRegex(RebuildContractError, "not closed"):
            self.pump.native_source(b"aggregate", b"records/")
        self.unit(lambda: self.pump.close_collection(b"aggregate", b"records/"))
        self.pump.native_source(b"aggregate", b"records/")
        rows = self.connection.execute("SELECT ordinal,run_id FROM rhx_rebuild_pump_segments WHERE scope=? ORDER BY ordinal",
                                        (b"aggregate",)).fetchall()
        self.assertEqual([row[0] for row in rows], [0, 1])
        self.assertEqual(rows[0][1], rows[1][1])
        with self.assertRaisesRegex(RebuildContractError, "destination is closed"):
            self.unit(lambda: collect(None))

    def test_collection_deadline_stops_admission_and_bounds_materialized_pages(self):
        self.emit([(b"a", b"same")])
        run_id = self.connection.execute("SELECT run_id FROM rhx_rebuild_pump_segments").fetchone()[0]
        # Repeated logical occurrences of one real immutable segment. The large
        # row allowance must not materialize the entire catalog in one SELECT.
        self.connection.executemany("INSERT INTO rhx_rebuild_pump_segments VALUES(?,?,?,?)",
            ((b"producer", b"records/", ordinal, run_id) for ordinal in range(1, 513)))
        self.close()
        paths = self.run_paths()
        connection = self.connection
        limits, materialized = [], []
        clock, deadline = [0], [0]
        case = self

        class ObservedPage:
            def __init__(self, cursor):
                self.cursor = cursor

            def fetchall(self):
                rows = self.cursor.fetchall()
                materialized.append(len(rows))
                case.assertLessEqual(len(rows), 256)
                return rows

        class ObservedConnection:
            def __getattr__(self, name):
                return getattr(connection, name)

            def execute(self, sql, parameters=()):
                if sql.startswith("SELECT ordinal,run_id FROM rhx_rebuild_pump_segments"):
                    case.assertLess(clock[0], deadline[0], "collection read after latched deadline")
                    limits.append(parameters[-1])
                    case.assertLessEqual(parameters[-1], 256)
                    return ObservedPage(connection.execute(sql, parameters))
                return connection.execute(sql, parameters)

        append = self.pump._append
        def measured_append(*args):
            self.assertLess(clock[0], deadline[0], "reference admitted after latched deadline")
            append(*args)
            clock[0] += 1

        def collect(cursor, max_rows=1_000_000):
            return self.pump.collect_step(cursor, source_scope=b"producer", source_stream=b"records/",
                destination_scope=b"aggregate", destination_stream=b"records/", max_rows=max_rows,
                should_stop=lambda: clock[0] >= deadline[0])

        with patch.object(self.pump, "connection", ObservedConnection()), \
                patch.object(self.pump, "_append", side_effect=measured_append):
            stopped = self.unit(lambda: collect(None))
            self.assertEqual((stopped.records, stopped.progressed, stopped.complete), (0, False, False))
            self.assertEqual(limits, [])
            deadline[0] = 263  # Deterministic shared deadline; no sleep or timing race.
            prefix = self.unit(lambda: collect(self.saved()))
            self.assertEqual(prefix.records, 263)
            self.assertEqual(prefix.cursor["next_source"], 263)
            self.assertEqual(prefix.cursor["next_destination"], 263)
            self.assertTrue(prefix.progressed)
            self.assertFalse(prefix.complete)
            self.assertGreaterEqual(len(limits), 2)
            self.assertGreater(sum(materialized), prefix.records)  # Prefetched is not processed.
            deadline[0] = 1_000_000
            tail = self.unit(lambda: collect(self.saved(), max_rows=250))
            self.assertEqual(tail.records, 250)
            self.assertEqual(tail.cursor["next_source"], 513)
            self.assertFalse(tail.complete)
            deadline[0] = clock[0]
            reads_before = len(limits)
            stopped_tail = self.unit(lambda: collect(self.saved()))
            self.assertEqual((stopped_tail.records, stopped_tail.complete), (0, False))
            self.assertEqual(len(limits), reads_before)
            deadline[0] += 1
            final = self.unit(lambda: collect(self.saved()))
            self.assertEqual((final.records, final.complete), (0, True))
            self.assertEqual(materialized[-1], 0)

        rows = self.connection.execute(
            "SELECT ordinal,run_id FROM rhx_rebuild_pump_segments WHERE scope=? ORDER BY ordinal",
            (b"aggregate",)).fetchall()
        self.assertEqual(rows, [(ordinal, run_id) for ordinal in range(513)])
        self.assertEqual(self.connection.execute(
            "SELECT COUNT(*) FROM rhx_rebuild_runs WHERE scope=?", (b"aggregate",)).fetchone()[0], 1)
        self.assertEqual(self.connection.execute(
            "SELECT COUNT(*) FROM rhx_rebuild_pump_segments WHERE scope=?", (b"producer",)).fetchone()[0], 513)
        self.assertEqual(self.run_paths(), paths)

    def test_budget_and_stop_do_not_become_eof_and_feed_rollback_replays(self):
        self.emit([(b"a", b"body")])
        self.close()
        insufficient = self.feed(max_bytes=1)
        self.assertEqual(insufficient.required_bytes, 21)
        self.assertFalse(insufficient.complete)
        stopped = self.feed(insufficient.cursor, stop=True)
        self.assertFalse(stopped.progressed)
        self.assertIsNone(self.connection.execute("SELECT 1 FROM rhx_bulk_streams WHERE scope=?", (b"consumer",)).fetchone())
        self.feed(insufficient.cursor, rollback=True)
        self.assertEqual(self.saved(), stopped.cursor)
        self.assertIsNone(self.connection.execute("SELECT 1 FROM rhx_bulk_packed_input").fetchone())
        fed = self.feed(stopped.cursor)
        self.assertEqual(fed.cursor["completed_records"], 1)
        self.assertEqual((fed.bytes, fed.read_bytes, fed.written_bytes), (21, 21, 0))
        self.assertEqual(tuple(self.connection.execute("SELECT first_key,record_count FROM rhx_bulk_packed_input").fetchone()), (b"a", 1))
        self.consume_input()
        complete = self.feed(fed.cursor)
        self.assertTrue(complete.complete)
        self.assertEqual(self.connection.execute("SELECT closed FROM rhx_bulk_packed_state WHERE scope=? AND stream=?",
                                                 (b"consumer", b"in/")).fetchone()[0], 1)

    def test_end_of_current_segment_is_not_end_of_an_open_stream(self):
        self.emit([(b"a", b"one")])
        fed = self.feed()
        self.consume_input()
        waiting = self.feed(fed.cursor)
        self.assertFalse(waiting.complete)
        self.assertFalse(waiting.progressed)
        self.emit([(b"b", b"two")])
        self.close()
        last = self.feed(waiting.cursor)
        self.assertEqual(last.cursor["completed_records"], 2)
        self.consume_input()
        self.assertTrue(self.feed(last.cursor).complete)

    def test_missing_segment_is_rejected_instead_of_silent_eof(self):
        self.emit([(b"a", b"one")])
        self.emit([(b"b", b"two")])
        self.close()
        self.connection.execute("DELETE FROM rhx_rebuild_pump_segments WHERE ordinal=0")
        with self.assertRaisesRegex(RebuildContractError, "ordinal gap"):
            self.feed()

    def test_valid_native_key_larger_than_256k_is_not_a_scientific_rejection(self):
        key = b"a" * (256 * 1024 + 1)
        self.emit([(key, b"body")])
        self.close()
        result = self.feed(max_bytes=self.files.max_segment_bytes)
        self.assertEqual(result.records, 1)
        self.assertEqual(self.connection.execute("SELECT first_key FROM rhx_bulk_packed_input").fetchone()[0], key)

    def test_cleanup_failure_rejects_success_but_does_not_mask_primary(self):
        class BrokenClose:
            def close(self):
                raise OSError("identity changed at close")
        with self.assertRaisesRegex(OSError, "identity changed"):
            with _checked_records(BrokenClose()):
                pass
        primary = sqlite3.IntegrityError("native queue constraint")
        with self.assertRaises(sqlite3.IntegrityError) as found:
            with _checked_records(BrokenClose()):
                raise primary
        self.assertIs(found.exception, primary)

    def test_retirement_is_bounded_and_does_not_delete_retained_files(self):
        self.emit([(b"a", b"one")])
        self.emit([(b"b", b"two")])
        paths = self.run_paths()
        first = self.unit(lambda: self.pump.retire_step(b"producer", b"records/", max_rows=1))
        self.assertEqual(first, {"removed": 1, "complete": False})
        with self.assertRaisesRegex(RebuildContractError, "still retains"):
            self.unit(self.pump.drop_empty_catalog)
        self.unit(lambda: self.pump.retire_step(b"producer", b"records/", max_rows=1))
        self.unit(self.pump.drop_empty_catalog)
        self.assertEqual(self.run_paths(), paths)


class RunPumpFrozenFieldTests(_PumpFixture):
    def test_prepared_field_uses_issued_frozen_owner_and_exact_field_eof(self):
        from test_retained_rebuild_extraction import RetainedExtractionStageTests
        from research_core.retained_rebuild_extraction import verify_frozen
        fixture = RetainedExtractionStageTests(methodName="runTest")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture._open()
        fixture._complete()
        reference = fixture.stage.freeze()
        with verify_frozen(reference, fixture.request) as frozen:
            fixture.files.bind_residency(self.connection, "frozen-fixture", 8 * 1024 * 1024)
            pump = RunPump(self.connection, self.files, self.native, frozen=frozen, source_files=fixture.files,
                           merge_fan_in=4, max_cursor_bytes=96 * 1024 * 1024)
            def advance(cursor):
                return self.unit(lambda: pump.feed_prepared_field(cursor, source_id=1, field=2, scope=b"field",
                    max_bytes=1024 * 1024, max_rows=1, should_stop=lambda: False))
            first = advance(None)
            prefix = b"prepared/" + (1).to_bytes(8, "big") + (2).to_bytes(4, "big")
            self.assertEqual(self.connection.execute("SELECT key FROM rhx_bulk_work").fetchone()[0], prefix + bytes(8))
            self.connection.execute("DELETE FROM rhx_bulk_work")
            final = advance(first.cursor)
            self.assertTrue(final.complete)
            self.assertEqual(self.connection.execute("SELECT stream,input_closed FROM rhx_bulk_streams WHERE scope=?",
                                                     (b"field",)).fetchall(), [(prefix, 1)])
            self.assertEqual(frozen.connection.execute("SELECT SUM(consumed_records) FROM rhx_rebuild_runs").fetchone()[0], 0)
            with self.assertRaises(sqlite3.OperationalError):
                frozen.connection.execute("UPDATE rhx_rebuild_runs SET consumed_records=1")


class NativeRunPumpMergeTests(_PumpFixture):
    def test_merge_dispatch_refreshes_deadline_and_preserves_feed_cursors(self):
        self.emit([(b"a", b"first")])
        self.emit([(b"b", b"second")])
        self.close()
        options = dict(source=self.pump.native_source(b"producer", b"records/"),
            binding=b"b" * 32, pump_id=b"deadline-merge", duplicate_policy="Reject",
            max_bytes=4096, max_rows=1, max_millis=450, should_stop=lambda: False,
            max_output_bytes=self.files.max_segment_bytes)
        cursor = self.unit(lambda: self.pump.merge_step(None, **options)).cursor
        self.assertEqual(cursor["current"]["feed_cursors"], [None, None])
        # Exercise dispatch admission after a time-consuming prelude. Feed's
        # zero-work initial cursors remain its owned results even if no native
        # step is admitted; this is scheduling coverage, not native throughput.
        for deadline, dispatch_time, expected_millis in (
                (11.0, 10.75, 125), (11.0, 11.0, None), (None, 10.75, 450)):
            with self.subTest(deadline=deadline, dispatch_time=dispatch_time):
                clock, feeds = [10.0], []

                def feed(sequence, previous, **bounds):
                    self.assertIsNone(previous)
                    value = {"identity": hashlib.sha256(canonical_json_bytes(sequence)
                        + bounds["scope"] + b"\0" + bounds["prefix"]).hexdigest(),
                        "ordinal": 0, "done": False, "completed_records": 0, "completed_bytes": 0}
                    feeds.append(value)
                    clock[0] = dispatch_time
                    return PumpStep(value, False, False)

                report = {"state": cursor["current"]["progress"], "step": {"units": 0}}
                with patch.object(self.pump, "feed", side_effect=feed), \
                        patch.object(self.native, "construct", return_value=report) as native, \
                        patch("research_core.retained_rebuild_run_pump.time.monotonic", side_effect=lambda: clock[0]):
                    result = self.unit(lambda: self.pump.merge_step(cursor,
                        deadline_monotonic=deadline, **options))
                self.assertEqual(len(feeds), 2)
                self.assertEqual(result.cursor["current"]["feed_cursors"], feeds)
                self.assertEqual(self.saved(), result.cursor)
                self.assertEqual(cursor["current"]["feed_cursors"], [None, None])
                self.assertFalse(result.complete)
                if expected_millis is None:
                    native.assert_not_called()
                else:
                    native.assert_called_once()
                    budget = native.call_args.args[0]["budget"]
                    self.assertEqual(budget, {"max_units": 1, "max_millis": expected_millis,
                        "max_output_bytes": self.files.max_segment_bytes})

    def merge(self, policy="Reject", *, rollback_first=False, max_output_bytes=None):
        source = self.pump.native_source(b"producer", b"records/")
        cursor = None
        transfer_limit = 128
        max_output_bytes = self.files.max_segment_bytes if max_output_bytes is None else max_output_bytes
        self.merge_read_bytes = self.merge_written_bytes = 0
        for index in range(800):
            result = self.unit(lambda: self.pump.merge_step(cursor, source=source, binding=b"b" * 32,
                pump_id=b"test-merge", duplicate_policy=policy, max_bytes=transfer_limit, max_rows=1,
                max_millis=50, should_stop=lambda: False, max_output_bytes=max_output_bytes),
                rollback=rollback_first and index == 0)
            self.assertEqual(result.bytes, result.read_bytes + result.written_bytes)
            self.assertLessEqual(result.read_bytes + result.written_bytes, transfer_limit)
            if result.required_bytes:
                # A whole admitted packed batch can outlive a transaction's
                # smaller remaining allowance. Carry it intact to a fresh unit.
                self.assertLessEqual(result.required_bytes, 4096)
                transfer_limit = result.required_bytes
            self.assertFalse(result.read_bytes and result.written_bytes)
            if not (rollback_first and index == 0):
                self.merge_read_bytes += result.read_bytes
                self.merge_written_bytes += result.written_bytes
            cursor = self.saved()  # Resume only the state coupled to committed output.
            if cursor is not None and cursor["current"] is not None:
                pair = cursor["current"]
                self.assertLessEqual(sum(pair["progress"]["input_consumed"]),
                                     pair["total_records"])
            if result.complete:
                return result
        self.fail("bounded native merge did not complete the tiny fixture")

    def read_result(self, sequence):
        output = []
        for ordinal in range(100):
            reference, files, ended = self.pump._segment(sequence, ordinal)
            if ended:
                return output
            self.assertIsNotNone(reference)
            output.extend((key, value) for key, value, _ in files.records(reference))
        self.fail("bounded final stream did not finish")

    def test_multiple_individually_sorted_segments_require_external_native_merge(self):
        for records in ([(b"d", b"4"), (b"g", b"7")], [(b"a", b"1"), (b"f", b"6")],
                        [(b"c", b"3"), (b"e", b"5")], [(b"b", b"2")], [(b"h", b"8")]):
            self.emit(records)
        self.close()
        # Transport's remaining allowance need not shrink the admitted native
        # output-record envelope; drain/feed still obey their smaller bound.
        merged = self.merge(rollback_first=True, max_output_bytes=16 * 1024 * 1024)
        self.assertEqual(merged.cursor["result_records"], 8)
        self.assertGreater(self.merge_read_bytes, 0)
        self.assertGreater(self.merge_written_bytes, 0)
        self.assertEqual(merged.cursor["fan_in"], 4)
        self.assertEqual(merged.cursor["level"], 1)
        self.assertEqual(self.read_result(merged.cursor["result"]),
                         [(bytes([97 + index]), str(index + 1).encode()) for index in range(8)])

    def test_reject_policy_sees_identical_occurrences_not_only_content_hashes(self):
        self.emit([(b"a", b"same")])
        self.emit([(b"a", b"same")])
        self.close()
        with self.assertRaises(sqlite3.OperationalError):
            self.merge("Reject")

    def test_require_identical_policy_collapses_exact_duplicate_occurrences(self):
        self.emit([(b"a", b"same")])
        self.emit([(b"a", b"same")])
        self.close()
        merged = self.merge("RequireIdentical")
        self.assertEqual(merged.cursor["result_records"], 1)
        self.assertEqual(self.read_result(merged.cursor["result"]), [(b"a", b"same")])

    def test_require_identical_policy_rejects_conflicting_values(self):
        self.emit([(b"a", b"first")])
        self.emit([(b"a", b"different")])
        self.close()
        with self.assertRaises(sqlite3.OperationalError):
            self.merge("RequireIdentical")

    def test_closed_empty_input_alias_has_zero_result_rows(self):
        self.close()
        result = self.merge()
        self.assertEqual(result.cursor["result_records"], 0)
        self.assertEqual(self.read_result(result.cursor["result"]), [])

    def test_single_segment_alias_requires_native_strict_inspection_and_writes_no_run(self):
        self.emit([(b"a", b"first"), (b"b", b"second")])
        self.close()
        before = self.files.measurement_snapshot()
        with patch.object(self.native, "construct", side_effect=AssertionError("single alias must not run a merge")):
            result = self.merge()
        self.assertEqual(result.cursor["result"]["kind"], "single")
        self.assertEqual(result.cursor["result_records"], 2)
        after = self.files.measurement_snapshot()
        self.assertEqual(after["run_files_produced"], before["run_files_produced"])
        self.assertGreater(after["run_strict_inspection_bytes"], before["run_strict_inspection_bytes"])

    def test_old_non_strict_segment_cannot_claim_a_single_segment_alias(self):
        self.emit([(b"a", b"same"), (b"a", b"same")])
        self.close()
        with self.assertRaises(sqlite3.OperationalError):
            self.merge("RequireIdentical")

    def test_single_alias_checks_record_count_against_native_framing(self):
        self.emit([(b"a", b"one")])
        self.close()
        self.connection.execute("UPDATE rhx_rebuild_runs SET record_count=2")
        with self.assertRaises(sqlite3.OperationalError):
            self.merge()

    def test_native_normalization_routes_a_sorted_batch_back_to_its_producer(self):
        self.unit(lambda: self.native.reduce({"action": "prepare"}))
        self.connection.executemany("INSERT INTO rhx_bulk_output(scope,stream,key,value) VALUES(?,?,?,?)",
            [(b"producer", b"records/", key, value) for key, value in
             ((b"b", b"second"), (b"a", b"first"), (b"b", b"second"))])
        normal = b"normalizer"
        self.unit(lambda: self.native.reduce({"action": "initialize", "scope": list(normal),
            "binding": list(b"b" * 32), "initialization": {"kind": "normalize",
            "source_scope": list(b"producer"), "stream": list(b"records/"), "duplicate_policy": "RequireIdentical"}}))
        complete = False
        for _ in range(100):
            drained = self.unit(lambda: self.pump.drain(normal, catalog_scope=b"producer", max_bytes=128, max_rows=1))
            if drained["records"]:
                continue
            if complete:
                break
            report = self.unit(lambda: self.native.reduce({"action": "step", "scope": list(normal),
                "binding": list(b"b" * 32), "budget": {"max_units": 1, "max_millis": 50, "max_output_bytes": self.files.max_segment_bytes}}))
            complete = report["step"]["completed"]
        else:
            self.fail("tiny native normalization did not finish")
        self.assertIsNone(self.connection.execute("SELECT 1 FROM rhx_bulk_output").fetchone())
        self.close()
        merged = self.merge("RequireIdentical")
        self.assertEqual(self.read_result(merged.cursor["result"]), [(b"a", b"first"), (b"b", b"second")])


if __name__ == "__main__":
    unittest.main()
