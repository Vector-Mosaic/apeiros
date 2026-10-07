"""Run-pump transport guards and real native merge cases; staging execution only."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from research_core.retained_rebuild_contract import RebuildContractError
from research_core.retained_rebuild_native import NativeConstruction
from research_core.retained_rebuild_run_pump import RunPump, _checked_records
from research_core.retained_rebuild_runs import RUN_DDL, RunFiles


class _NoNativeCalls:
    """Transport tests never replace a native comparator with Python sorting."""
    def __init__(self, connection):
        self.connection = connection

    def construct(self, request):
        raise AssertionError("transport-only fixture cannot construct")


class _PumpFixture(unittest.TestCase):
    native_merge = False

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="rh-run-pump-")
        self.root = Path(self.temporary.name).resolve()
        self.addCleanup(self._cleanup_files)
        self.files = RunFiles(self.root / "runs", max_segment_bytes=1024 * 1024)
        self.connection = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(self.connection.close)
        if self.native_merge:
            from research_core.native_store import NativeConnection
            from research_core.native_store_profile import declared_schema
            NativeConnection(self.connection)  # Missing admitted library fails this selected gate.
            self.native = NativeConstruction(self.connection)
            self.connection.execute("BEGIN")
            for statement in declared_schema()["main"]:
                self.connection.execute(statement)
            self.native.construct({"action": "prepare", "first_page": 1})
        else:
            self.native = _NoNativeCalls(self.connection)
            self.connection.execute("BEGIN")
            for statement in (
                "CREATE TABLE rhx_bulk_work(scope BLOB NOT NULL,key BLOB NOT NULL,value BLOB NOT NULL,PRIMARY KEY(scope,key)) WITHOUT ROWID",
                "CREATE TABLE rhx_bulk_output(seq INTEGER PRIMARY KEY AUTOINCREMENT,scope BLOB NOT NULL,stream BLOB NOT NULL,key BLOB NOT NULL,value BLOB NOT NULL)",
                "CREATE INDEX pump_test_output_scope ON rhx_bulk_output(scope,seq)",
                "CREATE TABLE rhx_bulk_streams(scope BLOB NOT NULL,stream BLOB NOT NULL,input_closed INTEGER NOT NULL DEFAULT 0,output_closed INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(scope,stream)) WITHOUT ROWID",
            ):
                self.connection.execute(statement)
        self.connection.execute(RUN_DDL)
        self.connection.execute("CREATE TABLE pump_test_checkpoint(singleton INTEGER PRIMARY KEY,body TEXT NOT NULL)")
        self.connection.execute("INSERT INTO pump_test_checkpoint VALUES(1,'null')")
        self.pump = RunPump(self.connection, self.files, self.native)
        self.pump.install()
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
            return result
        except BaseException:
            self.connection.rollback()
            raise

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


class RunPumpTransportTests(_PumpFixture):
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
        paths = tuple(self.files.root.iterdir())
        self.assertEqual(len(paths), 1)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM rhx_rebuild_pump_segments").fetchone()[0], 0)
        repeated = self.unit(lambda: self.pump.drain(b"producer", max_bytes=4096, max_rows=1))
        self.assertEqual(first, repeated)
        self.assertEqual(tuple(self.files.root.iterdir()), paths)

    def test_collection_replays_atomically_and_closes_only_after_all_producers(self):
        self.emit([(b"a", b"same")])
        self.emit([(b"a", b"same")])
        self.close()
        def collect(cursor):
            return self.pump.collect_step(cursor, source_scope=b"producer", source_stream=b"records/",
                destination_scope=b"aggregate", destination_stream=b"records/", max_rows=1)
        rolled_back = self.unit(lambda: collect(None), rollback=True)
        self.assertEqual(rolled_back.cursor["next_source"], 1)
        self.assertIsNone(self.saved())
        first = self.unit(lambda: collect(None))
        self.assertEqual(first.cursor["total_segments"], 2)
        second = self.unit(lambda: collect(first.cursor))
        final = self.unit(lambda: collect(second.cursor))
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
        self.assertIsNone(self.connection.execute("SELECT 1 FROM rhx_bulk_work").fetchone())
        fed = self.feed(stopped.cursor)
        self.assertEqual(fed.cursor["completed_records"], 1)
        self.assertEqual((fed.bytes, fed.read_bytes, fed.written_bytes), (21, 21, 0))
        self.assertEqual(tuple(self.connection.execute("SELECT key,value FROM rhx_bulk_work").fetchone()), (b"in/a", b"body"))
        self.connection.execute("DELETE FROM rhx_bulk_work")  # Fixture consumer accepts its bounded queue.
        complete = self.feed(fed.cursor)
        self.assertTrue(complete.complete)
        self.assertEqual(self.connection.execute("SELECT input_closed FROM rhx_bulk_streams WHERE scope=? AND stream=?",
                                                 (b"consumer", b"in/")).fetchone()[0], 1)

    def test_end_of_current_segment_is_not_end_of_an_open_stream(self):
        self.emit([(b"a", b"one")])
        fed = self.feed()
        self.connection.execute("DELETE FROM rhx_bulk_work")
        waiting = self.feed(fed.cursor)
        self.assertFalse(waiting.complete)
        self.assertFalse(waiting.progressed)
        self.emit([(b"b", b"two")])
        self.close()
        last = self.feed(waiting.cursor)
        self.assertEqual(last.cursor["completed_records"], 2)
        self.connection.execute("DELETE FROM rhx_bulk_work")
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
        self.assertEqual(self.connection.execute("SELECT key FROM rhx_bulk_work").fetchone()[0], b"in/" + key)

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
        paths = set(self.files.root.iterdir())
        first = self.unit(lambda: self.pump.retire_step(b"producer", b"records/", max_rows=1))
        self.assertEqual(first, {"removed": 1, "complete": False})
        with self.assertRaisesRegex(RebuildContractError, "still retains"):
            self.unit(self.pump.drop_empty_catalog)
        self.unit(lambda: self.pump.retire_step(b"producer", b"records/", max_rows=1))
        self.unit(self.pump.drop_empty_catalog)
        self.assertEqual(set(self.files.root.iterdir()), paths)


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
            pump = RunPump(self.connection, self.files, self.native, frozen=frozen, source_files=fixture.files)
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
    native_merge = True

    def merge(self, policy="Reject", *, rollback_first=False, max_output_bytes=None):
        source = self.pump.native_source(b"producer", b"records/")
        cursor = None
        self.merge_read_bytes = self.merge_written_bytes = 0
        for index in range(800):
            result = self.unit(lambda: self.pump.merge_step(cursor, source=source, binding=b"b" * 32,
                pump_id=b"test-merge", duplicate_policy=policy, max_bytes=128, max_rows=1,
                max_millis=50, should_stop=lambda: False, max_output_bytes=max_output_bytes),
                rollback=rollback_first and index == 0)
            self.assertEqual(result.bytes, result.read_bytes + result.written_bytes)
            self.assertLessEqual(result.read_bytes + result.written_bytes, 128)
            self.assertFalse(result.read_bytes and result.written_bytes)
            if not (rollback_first and index == 0):
                self.merge_read_bytes += result.read_bytes
                self.merge_written_bytes += result.written_bytes
            cursor = self.saved()  # Resume only the state coupled to committed output.
            if cursor is not None and cursor["current"] is not None:
                pair = cursor["current"]
                self.assertLessEqual(pair["progress"]["left_consumed"] + pair["progress"]["right_consumed"],
                                     pair["total_records"])
            if result.complete:
                return result
        self.fail("bounded native merge did not complete the tiny fixture")

    def read_result(self, sequence):
        cursor, output = None, []
        for _ in range(100):
            result = self.feed(cursor, sequence=sequence, max_rows=1)
            output.extend(self.connection.execute("SELECT key,value FROM rhx_bulk_work WHERE scope=? ORDER BY key",
                                                   (b"consumer",)).fetchall())
            self.connection.execute("DELETE FROM rhx_bulk_work WHERE scope=?", (b"consumer",))
            cursor = result.cursor
            if result.complete:
                return [(key.removeprefix(b"in/"), value) for key, value in output]
        self.fail("bounded final stream did not finish")

    def test_multiple_individually_sorted_segments_require_external_native_merge(self):
        for records in ([(b"d", b"4"), (b"g", b"7")], [(b"a", b"1"), (b"f", b"6")],
                        [(b"c", b"3"), (b"e", b"5")], [(b"b", b"2")], [(b"h", b"8")]):
            self.emit(records)
        self.close()
        # Transport's remaining allowance need not shrink the admitted native
        # output-record envelope; drain/feed still obey their smaller bound.
        merged = self.merge(rollback_first=True, max_output_bytes=4096)
        self.assertEqual(merged.cursor["result_records"], 8)
        self.assertGreater(self.merge_read_bytes, 0)
        self.assertGreater(self.merge_written_bytes, 0)
        self.assertGreaterEqual(merged.cursor["level"], 2)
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

    def test_closed_empty_input_has_real_native_closure_and_zero_result_rows(self):
        self.close()
        result = self.merge()
        self.assertEqual(result.cursor["result_records"], 0)
        self.assertEqual(self.read_result(result.cursor["result"]), [])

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
                "binding": list(b"b" * 32), "budget": {"max_units": 1, "max_millis": 50, "max_output_bytes": 128}}))
            complete = report["step"]["completed"]
        else:
            self.fail("tiny native normalization did not finish")
        self.assertIsNone(self.connection.execute("SELECT 1 FROM rhx_bulk_output").fetchone())
        self.close()
        merged = self.merge("RequireIdentical")
        self.assertEqual(self.read_result(merged.cursor["result"]), [(b"a", b"first"), (b"b", b"second")])


if __name__ == "__main__":
    unittest.main()
