"""Stage protocol tests, authored for RH staging, not source/native qualification.

The explicit source-proof and empty-field native doubles isolate transaction,
closure, and freeze behavior. They must never be used to manufacture publication
evidence. Real source authentication and loaded native preparation have separate
gates; combined lifecycle qualification must use those real owners.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import struct
import tempfile
import time
import unittest
from unittest.mock import patch

from research_core import retained_rebuild_extraction as extraction
from research_core import workspace_recovery as recovery
from research_core.owner_content_access import SourceProjection
from research_core.retained_rebuild_contract import RebuildContractError, request_digest
from research_core.retained_rebuild_native import FoldCursor, FrameCodec, PREPARED_CHUNK, _Reader
from research_core.retained_rebuild_runs import RunFiles
from research_core.retained_rebuild_source import SourceExtractor
from test_retained_rebuild_job import request_fixture
from test_retained_rebuild_source import _source


class _ProtocolSource(SourceExtractor):
    def step(self, budget):
        state = self._load_state()
        if state["phase"] == "journals":
            fields = {name: "" for name in ("id", "title", "content", "relationships")}
            self._emit_source(SourceProjection("project", "mission", "context", "context.fixture", 1,
                "1" * 64, 1, {}, {"root": fields}, selected_at_commit=1), current=True)
            state.update(phase="final_fields", source_rows=1, genesis_complete=True, journal_prefix_complete=True,
                source_authentication_complete=True, capture_complete=True)
            self._save_state(state)
        return super().step(budget)


class _EmptyFieldNative:
    """Framing-only double: no Unicode/gram/candidate correctness claim."""

    def __init__(self, connection, request):
        self.connection = connection
        self.codec = FrameCodec(request_digest(request), "e" * 64, 1024 * 1024)
        self.config = {"max_inflight": 4, "max_batch_frames": 4, "max_batch_input": 1024 * 1024,
            "max_chunk_bytes": 65536}
        self.cancelled = False
        self.total = 0
        self.fail = None

    def prepare(self, frames=b""):
        output, state = self.prepare_raw(frames)
        return tuple(self.codec.prepared(frame) for frame in output), state

    def prepare_raw(self, frames=b""):
        if self.fail is not None:
            raise self.fail
        if self.cancelled:
            raise AssertionError("prepare after terminal cancel")
        results = []
        for frame in self.codec.frames(frames):
            reader = _Reader(frame.payload)
            source, field, segment = reader.number("<Q"), reader.number("<I"), reader.number("<Q")
            reader.cursor()
            final, raw = reader.boolean(), bytes(reader.blob())
            reader.finish()
            if raw or not final:
                raise AssertionError("test double accepts only final empty field")
            cursor = FoldCursor(finished=True)
            payload = frame.digest + struct.pack("<QIQ", source, field, segment) + cursor.encode() + struct.pack("<QQ", 0, 0)
            issued, = self.codec.frames(self.codec.encode(PREPARED_CHUNK, frame.unit, payload))
            results.append(issued)
        self.total += len(results)
        return tuple(results), {"pending": 0, "failed_total": 0, "accepted_total": self.total,
            "emitted_total": self.total, "accepted_this_call": len(results)}

    def cancel(self):
        self.cancelled = True
        return {"cancelled": True}


class RetainedExtractionStageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="rh-extraction-stage-")
        self.root = Path(self.temporary.name).resolve()
        self.source_path = self.root / "backup" / "workspace.sqlite3"
        self.source_path.parent.mkdir()
        memory, binding = _source()
        source = sqlite3.connect(self.source_path)
        try:
            memory.backup(source)
        finally:
            source.close()
            memory.close()
        recovery._make_owner_read_only(self.source_path)
        recovery._apply_windows_write_deny(self.source_path, deny_delete=False)
        self.request = request_fixture()
        self.request["source"] = {**binding["source"], "backup_root": str(self.source_path.parent)}
        self.database = self.root / "working.sqlite3"
        self.files = RunFiles(self.root / "runs", max_segment_bytes=1024 * 1024)
        self.connection = sqlite3.connect(self.database, isolation_level=None)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA synchronous=FULL")
        self.native = _EmptyFieldNative(self.connection, self.request)
        self.stage = None
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        if self.stage is not None:
            self.stage.close()
        self.connection.close()
        # These tiny protocol scratch databases contain no actual research build.
        for path in self.root.rglob("*"):
            if path.is_file():
                if os.name == "nt":
                    recovery._remove_windows_write_deny(path)
                os.chmod(path, 0o600)
        self.temporary.cleanup()

    def _open(self, *, initialize=True, transaction_observer=None):
        with patch.object(extraction, "SourceExtractor", _ProtocolSource):
            self.stage = extraction.ExtractionStage(self.source_path, self.connection, self.request,
                source_file_identity=extraction._identity(extraction._plain(self.source_path, protected=True)),
                native=self.native, files=self.files, initialize=initialize, field_chunk_bytes=64,
                transaction_observer=transaction_observer)
        return self.stage

    def _tail(self):
        return {**{key: self.request["source"][key] for key in ("project_id", "project_commit", "root_digest",
            "transition_head_digest", "canonical_authority_digest")}, "schema_version": 10, "root_digest_version": 6,
            "current_dependency_root_digest": "a" * 64, "current_dependency_entry_count": 0,
            "capture_coverage_root_digest": "b" * 64, "capture_coverage_entry_count": 0}

    def _step(self):
        # Isolated scalar-source handoff, never passed to real publication.
        with patch.object(self.stage, "_source_tail", side_effect=self._tail):
            return self.stage.step({"max_units": 1, "max_bytes": 1024 * 1024,
                "deadline_monotonic": time.monotonic() + 30, "stop_requested": lambda: False})

    def _complete(self):
        for _ in range(60):
            progress = self._step()
            if progress["complete"]:
                return progress
        self.fail("protocol fixture did not finish bounded closure")

    def test_empty_fields_receipts_freeze_reopen_and_live_reader(self):
        self._open()
        progress = self._complete()
        self.assertEqual(progress["source_phase"], "complete")
        self.assertEqual(progress["prepared_chunks"], 4)
        self.assertEqual(progress["fields_checked"], 4)
        self.assertEqual(progress["prepared_raw_bytes"], 0)
        self.assertGreater(progress["checkpoint_sequence"], 0)
        reference = self.stage.freeze()
        self.assertTrue(self.native.cancelled)
        self.assertEqual(extraction.recover_frozen(self.database, self.request), reference)
        with extraction.verify_frozen(reference, self.request) as frozen:
            self.assertEqual(frozen.publication_source_tail()["source_tail"], self._tail())
            self.assertEqual(frozen.construction_binding(), {"casefold_digest": "e" * 64,
                "request_sha256": request_digest(self.request)})
            self.assertEqual(frozen.prepared_stream(self.files), {"scope": bytes.fromhex(request_digest(self.request)), "stream": b"prepared"})
            self.assertEqual(frozen.source_group_ids(1), {"root": 1})
            frozen.connection.execute("PRAGMA query_only=OFF")
            with self.assertRaisesRegex(RebuildContractError, "connection or request"):
                frozen.validate_open()

    def test_step_commit_and_zero_work_stop_have_distinct_checkpoint_sequence(self):
        self._open()
        stopped = self.stage.step({"max_units": 1, "max_bytes": 1024, "stop_requested": lambda: True})
        self.assertTrue(stopped["stopped"])
        self.assertEqual(stopped["checkpoint_sequence"], 1)
        self.assertEqual(stopped["units"], 0)
        self.stage.close()
        self.connection = sqlite3.connect(self.database, isolation_level=None)
        self.connection.row_factory = sqlite3.Row
        self.native = _EmptyFieldNative(self.connection, self.request)
        self._open(initialize=False)
        self.assertEqual(self.stage.progress()["checkpoint_sequence"], 1)
        self.assertGreater(self._step()["units"], 0)

    def test_native_failure_rolls_back_and_retains_original_failure(self):
        self._open()
        self._step()  # One empty source chunk is committed, not yet prepared.
        failure = RuntimeError("fixture primary outcome")
        self.native.fail = failure
        with self.assertRaises(RuntimeError) as caught:
            self._step()
        self.assertIs(caught.exception, failure)
        reopened = sqlite3.connect(self.database)
        try:
            self.assertEqual(reopened.execute("SELECT count(*) FROM rebuild_source_chunk").fetchone()[0], 1)
            self.assertEqual(reopened.execute("SELECT completed_chunks FROM rebuild_prepare_state").fetchone()[0], 0)
        finally:
            reopened.close()
        self.assertTrue(self.database.exists())

    def test_measurement_observer_sees_real_commit_and_cannot_replace_failure(self):
        events = []
        def observe(event):
            events.append((event, self.connection.in_transaction))
        self._open(transaction_observer=observe)
        self.assertEqual(events, [("begin", False), ("commit_start", True), ("committed", False), ("end", False)])
        events.clear()
        self._step()
        self.assertEqual(events, [("begin", False), ("commit_start", True), ("committed", False), ("end", False)])
        failure = RuntimeError("original native error")
        self.native.fail = failure
        def broken_observer(event):
            observe(event)
            raise ValueError("private diagnostic failure")
        self.stage.transaction_observer = broken_observer
        events.clear()
        with self.assertRaises(RuntimeError) as caught:
            self._step()
        self.assertIs(caught.exception, failure)
        self.assertEqual(events, [("begin", False), ("rolled_back", False), ("end", False)])
        self.assertFalse(self.stage.diagnostics_complete)

    def test_parallel_receive_yields_then_publishes_one_committed_prefix_across_deadline(self):
        self._open()
        budget = {"max_units": 4, "max_bytes": 1024 * 1024,
            "deadline_monotonic": 10.0, "stop_requested": lambda: requested[0]}
        clock = [0.0]
        requested = [False]
        observations = []
        self.stage.preparer.observe = lambda value: observations.append((dict(value), self.connection.in_transaction))
        with patch("research_core.retained_rebuild_prepare.time.monotonic", side_effect=lambda: clock[0]), \
                patch.object(self.stage, "_source_tail", side_effect=self._tail):
            # Source extraction commits on its own; no native work shares its
            # possibly exhausted scheduling budget.
            self.stage.step(budget)
            self.assertEqual(self.connection.execute("SELECT count(*) FROM rebuild_source_chunk").fetchone()[0], 4)
            self.assertEqual(self.native.total, 0)
            receive = self.native.prepare_raw
            def reversed_receive(frames=b""):
                output, state = receive(frames)
                clock[0] = 11.0
                return tuple(reversed(output)), state
            with patch.object(self.native, "prepare_raw", side_effect=reversed_receive):
                progress = self.stage.step(budget)
            self.assertEqual(progress["prepared_chunks"], 0)
            self.assertEqual(self.native.total, 4)  # Received != durable completion.
            self.assertEqual(observations[-1][0]["completed_units"], 0)
            self.assertEqual(observations[-1][0]["pending_units"], 4)
            self.assertIsNone(self.stage.preparer._staged)
            clock[0] = 12.0
            budget["deadline_monotonic"] = 13.0
            publish = self.files.publish
            def crosses_target(records):
                reference = publish(records)
                clock[0] = 14.0
                requested[0] = True
                # An expired SQLite scheduling handler would interrupt this;
                # finishing the bounded frame/checkpoint must remain possible.
                self.connection.execute("WITH RECURSIVE n(v) AS (VALUES(0) UNION ALL SELECT v+1 FROM n WHERE v<2000) SELECT sum(v) FROM n").fetchone()
                return reference
            with patch.object(self.files, "publish", side_effect=crosses_target), \
                    patch.object(self.native, "prepare_raw", side_effect=AssertionError("do not receive another batch")):
                progress = self.stage.step(budget)
            self.assertEqual(progress["prepared_chunks"], 1)
            self.assertTrue(progress["stopped"])
            self.assertEqual(tuple(self.connection.execute("SELECT next_unit,completed_chunks FROM rebuild_prepare_state").fetchone()), (2, 1))
            self.assertEqual(tuple(self.connection.execute("SELECT field,unit FROM rebuild_prepare_output").fetchone()), (0, 1))
            self.assertEqual(self.connection.execute("SELECT count(*) FROM rebuild_source_chunk").fetchone()[0], 3)
            self.assertEqual(observations[-1][0]["completed_units"], 1)
            self.assertFalse(observations[-1][1])
            self.assertEqual(self.stage.preparer._batch["committed"], 1)
        # Lost process cache is not a checkpoint. Reopen reconstructs only the
        # remaining prefix, retaining contiguous IDs and the committed frame.
        self.stage.close()
        self.connection = sqlite3.connect(self.database, isolation_level=None)
        self.connection.row_factory = sqlite3.Row
        self.native = _EmptyFieldNative(self.connection, self.request)
        self._open(initialize=False)
        progress = self._complete()
        self.assertEqual(progress["prepared_chunks"], 4)
        self.assertEqual(self.native.total, 3)
        self.assertEqual([row[0] for row in self.connection.execute("SELECT unit FROM rebuild_prepare_output ORDER BY unit")], [1, 2, 3, 4])

    def test_prepared_prefix_exceptional_commit_and_stop_reopen_without_duplicate_output(self):
        self._open()
        self._step()  # Retain one queued source chunk before preparation.
        actual = self.connection
        failure = sqlite3.OperationalError("fixture exceptional commit")
        class CommitThenRaise:
            def __getattr__(self, name):
                return getattr(actual, name)
            def execute(self, statement, *args):
                answer = actual.execute(statement, *args)
                if statement == "COMMIT":
                    raise failure
                return answer
        self.stage.connection = CommitThenRaise()
        with self.assertRaises(sqlite3.OperationalError) as caught:
            self._step()
        self.assertIs(caught.exception, failure)
        self.assertTrue(self.stage.closed)
        self.assertEqual(self.stage.preparer._batch["committed"], 0)
        self.assertIsNotNone(self.stage.preparer._staged)
        self.connection = sqlite3.connect(self.database, isolation_level=None)
        self.connection.row_factory = sqlite3.Row
        self.native = _EmptyFieldNative(self.connection, self.request)
        self._open(initialize=False)
        self.assertEqual(self.stage.progress()["prepared_chunks"], 1)
        with patch.object(self.native, "prepare_raw", side_effect=AssertionError("stop cannot submit")):
            stopped = self.stage.step({"max_units": 4, "max_bytes": 1024 * 1024,
                "deadline_monotonic": time.monotonic() + 30, "stop_requested": lambda: True})
        self.assertTrue(stopped["stopped"])
        self.assertEqual(stopped["prepared_chunks"], 1)
        completed = self._complete()
        self.assertEqual(completed["prepared_chunks"], 4)
        self.assertEqual(self.connection.execute("SELECT count(*) FROM rebuild_prepare_output WHERE unit=1").fetchone()[0], 1)

    def test_cached_preparation_honors_smaller_budget_and_rejects_changed_unit(self):
        self._open()
        self._step()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            preparer = self.stage.preparer
            # Submission selects real source/lexical state, but no output or
            # source cursor has yet been made authoritative by this cache.
            preparer._submit(max_chunks=1, max_bytes=1024)
            row, _, _ = preparer._batch["pending"][1]
            with patch.dict(row, utf8=b"xx"):
                limited = preparer.step(max_chunks=1, max_bytes=1,
                    deadline_monotonic=time.monotonic() + 30, stop_requested=lambda: False)
            self.assertEqual(limited["required_bytes"], 2)
            self.assertEqual(limited["chunks"], 0)
            self.assertEqual(preparer._batch["committed"], 0)
            self.assertEqual(self.connection.execute("SELECT count(*) FROM rebuild_prepare_output").fetchone()[0], 0)
            # A duplicate response cannot overwrite a previously received frame.
            frame = preparer._batch["frames"][1]
            with patch.object(self.native, "prepare_raw", return_value=((frame,), {"pending": 0, "failed_total": 0})):
                with self.assertRaisesRegex(RebuildContractError, "duplicate unit"):
                    preparer._receive()
            self.connection.execute("UPDATE rebuild_prepare_state SET next_unit=2")
            with self.assertRaisesRegex(RebuildContractError, "committed prefix"):
                preparer.step(max_chunks=1, max_bytes=1024,
                    deadline_monotonic=time.monotonic() + 30, stop_requested=lambda: False)
        finally:
            self.connection.execute("ROLLBACK")

    def test_final_empty_field_cursor_is_required(self):
        self._open()
        for _ in range(60):
            progress = self._step()
            if progress["phase"] == "fields":
                break
        self.assertEqual(progress["phase"], "fields")
        self.connection.execute("UPDATE rebuild_prepare_field SET cursor=? WHERE source_id=1 AND field=0", (FoldCursor().encode(),))
        with self.assertRaisesRegex(RebuildContractError, "final prepared field"):
            self._step()
        self.assertTrue(self.database.exists())

    def test_complete_fold_cursor_must_match_retained_final_frame(self):
        self._open()
        for _ in range(60):
            if self._step()["phase"] == "outputs":
                break
        # This cursor is structurally valid, but no longer the issued final
        # empty-field cursor. Matching raw extent/finality alone is insufficient.
        self.connection.execute("UPDATE rebuild_prepare_field SET cursor=? WHERE source_id=1 AND field=0",
            (FoldCursor(0, 1, "x", b"", True).encode(),))
        with self.assertRaisesRegex(RebuildContractError, "final lexical cursor"):
            self._step()

    def test_interrupted_protection_resumes_closed_work_without_replay(self):
        self._open()
        self._complete()
        with patch.object(recovery, "_make_owner_read_only", side_effect=OSError("fixture interruption")):
            with self.assertRaises(OSError):
                self.stage.freeze()
        self.assertTrue(self.stage.closed)
        self.assertFalse(self.database.with_name(self.database.name + "-wal").exists())
        reference = extraction.recover_frozen(self.database, self.request)
        with extraction.verify_frozen(reference, self.request) as frozen:
            self.assertEqual(frozen.validate_open()["work"]["prepared_chunks"], 4)

    def test_explicit_initialize_never_resets_foreign_work(self):
        self.connection.execute("CREATE TABLE foreign_work(value TEXT)")
        with self.assertRaisesRegex(RebuildContractError, "empty working"):
            self._open()
        self.assertIsNotNone(self.connection.execute("SELECT name FROM sqlite_schema WHERE name='foreign_work'").fetchone())

    def test_incomplete_recovery_and_manual_frozen_issuance_are_rejected(self):
        self._open()
        self.stage.close()
        with self.assertRaisesRegex(RebuildContractError, "no matching closed"):
            extraction.recover_frozen(self.database, self.request)
        with self.assertRaisesRegex(RebuildContractError, "issued by verify_frozen"):
            extraction.FrozenExtraction(None, self.database, self.request, {})


if __name__ == "__main__":
    unittest.main()
