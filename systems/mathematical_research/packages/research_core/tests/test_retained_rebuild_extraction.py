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
            results.append(self.codec.prepared(issued))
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

    def _open(self, *, initialize=True):
        with patch.object(extraction, "SourceExtractor", _ProtocolSource):
            self.stage = extraction.ExtractionStage(self.source_path, self.connection, self.request,
                source_file_identity=extraction._identity(extraction._plain(self.source_path, protected=True)),
                native=self.native, files=self.files, initialize=initialize, field_chunk_bytes=64)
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
