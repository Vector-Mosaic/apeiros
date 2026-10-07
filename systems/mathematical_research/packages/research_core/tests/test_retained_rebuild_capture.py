"""Focused replay tests, not independent journal/root authentication proofs.

Fixtures supply the predecessor extractor's already-authenticated construction
tables. Canonical Capture/coverage/projector code remains real. Full admission,
root5 reconstruction and publication qualification belong to their owners.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core import workspace_store as store
from research_core.json_support import canonical_json_bytes
from research_core.retained_rebuild_capture import CaptureReplay


def text(value):
    return canonical_json_bytes(value).decode("utf-8")


class Fixture:
    def __init__(self, root: Path):
        self.source_path, self.target_path = root / "source.sqlite", root / "target.sqlite"
        self.source = sqlite3.connect(self.source_path)
        self.source.row_factory = sqlite3.Row
        self.target = sqlite3.connect(self.target_path)
        self.events = {}
        self.heads = {}
        self.source.execute("CREATE TABLE project_commit(commit_no INTEGER PRIMARY KEY)")
        for table in ("blob", "raw_capture", "raw_capture_artifact", "evidence_item_revision",
                      "evidence_capture_source", "capture_scope_annotation_revision",
                      "executive_epoch_event", "continuation_checkpoint"):
            spec = store._ROOT6_AUXILIARY_SPECS[store.AuxiliaryTable(table)]
            integer = {"revision", "predecessor_revision", "ordinal", "event_ordinal",
                       "predecessor_event_ordinal", "project_commit_no", "evidence_revision",
                       "source_ordinal", "artifact_ordinal", "byte_length"}
            columns = [f'"{column}" {"INTEGER" if column in integer else "TEXT"}' for column in spec.columns]
            if spec.stored_row_digest:
                columns.append("row_digest TEXT")
            columns.append("PRIMARY KEY(" + ",".join(spec.primary_key) + ")")
            self.source.execute(f"CREATE TABLE {table}(" + ",".join(columns) + ")")
        self.target.executescript("""
            CREATE TABLE rebuild_source_state(singleton INTEGER PRIMARY KEY,binding_json TEXT,state_json TEXT);
            CREATE TABLE rebuild_source_journal(sequence_no INTEGER PRIMARY KEY,project_commit INTEGER,digest TEXT,row_json TEXT);
            CREATE TABLE rebuild_source_auxiliary(table_name TEXT,primary_key_json TEXT,sequence_no INTEGER,
                project_commit INTEGER,reference_json TEXT,PRIMARY KEY(table_name,primary_key_json,sequence_no));
            CREATE TABLE emitted(identity TEXT,kind TEXT,revision INTEGER,variant TEXT,current INTEGER,
                origin INTEGER,source_origin INTEGER,payload TEXT,fields TEXT,descriptor TEXT,
                PRIMARY KEY(identity,kind,revision,variant));
        """)

    def close(self):
        self.source.close()
        self.target.close()

    def add(self, table, values, commit):
        spec = store._ROOT6_AUXILIARY_SPECS[store.AuxiliaryTable(table)]
        row = {column: values.get(column) for column in spec.columns}
        digest = store._row_digest(table, row)
        physical = {**row, **({"row_digest": digest} if spec.stored_row_digest else {})}
        self.source.execute(f"INSERT INTO {table}(" + ",".join(physical) + ") VALUES(" +
                            ",".join("?" for _ in physical) + ")", tuple(physical.values()))
        ref = {"table": table, "primary_key": {key: row[key] for key in spec.primary_key}, "row_digest": digest}
        self.events.setdefault(commit, []).append(ref)
        return row

    def capture(self, identity, commit, *, epoch=None, artifacts=1, assignment="assignment"):
        # Deliberately put artifacts before Capture in the journal, as the real
        # writer can: replay must initialize custody before coverage rows.
        for ordinal in range(artifacts):
            digest = hashlib.sha256(f"{identity}/{ordinal}".encode()).hexdigest()
            self.add("blob", {"sha256": digest}, commit)
            self.add("raw_capture_artifact", {"capture_id": identity, "ordinal": ordinal,
                "role": "output", "logical_name": f"result-{ordinal}", "blob_sha256": digest}, commit)
        return self.add("raw_capture", {"capture_id": identity, "project_id": "p", "mission_id": "m",
            "executive_epoch_id": epoch, "capture_kind": "output", "observation_id": "observation-" + identity,
            "assignment_id": assignment, "provenance_json": text({"root_thread_id": "root"}),
            "completion_json": None, "created_at": "fixture"}, commit)

    def checkpoint(self, commit):
        self.add("continuation_checkpoint", {"checkpoint_id": f"checkpoint-{commit}", "mission_id": "m",
            "executive_epoch_id": "checkpoint-epoch", "project_commit_no": commit, "document_json": "{}",
            "payload_digest": "a" * 64, "created_actor": "root", "created_at": "fixture"}, commit)

    def epoch(self, identity, *, authorized=1, bound=2, failed=None):
        predecessor = None
        events = [("authorized", authorized, {"mission_root": {}, "predecessor_checkpoint": None}),
                  ("bound", bound, {"goal_thread_id": "goal", "workspace_root": "fixture"})]
        if failed is not None:
            events.append(("failed_before_checkpoint", failed, {"reconciliation": {"stage": "goal_runtime", "failure_reason": "fixture"}}))
        for ordinal, (kind, commit, extra) in enumerate(events, 1):
            event = {"schema_version": 1, "kind": kind, "executive_epoch_id": identity, "mission_id": "m", **extra}
            digest = hashlib.sha256(canonical_json_bytes(event)).hexdigest()
            self.add("executive_epoch_event", {"executive_epoch_id": identity, "event_ordinal": ordinal,
                "mission_id": "m", "project_commit_no": commit, "event_kind": kind, "event_json": text(event),
                "event_digest": digest, "predecessor_event_ordinal": None if ordinal == 1 else ordinal - 1,
                "predecessor_event_digest": predecessor, "created_actor": "root", "created_at": "fixture"}, commit)
            predecessor = digest

    def evidence(self, identity, revision, commit, *, covered=True, duplicates=1):
        # NULL models the physical schema10 column on a retained root5 row. Its
        # authenticated origin comes from the journal table, never this pointer.
        self.add("evidence_item_revision", {"evidence_id": identity, "revision": revision,
            "subject_json": text({"mission_id": "m"}), "project_commit_no": None}, commit)
        if covered:
            for ordinal in range(duplicates):
                self.add("evidence_capture_source", {"evidence_id": identity, "evidence_revision": revision,
                    "source_ordinal": ordinal, "capture_id": "c", "artifact_ordinal": 0,
                    "exact_scope_json": text({"coverage": "complete_artifact"})}, commit)
        self.heads.setdefault(commit, []).append({"evidence_id": identity,
            "expected_revision": None if revision == 1 else revision - 1, "target_revision": revision})

    def annotation(self, revision, commit, *, lifecycle="active"):
        self.add("capture_scope_annotation_revision", {"annotation_id": "annotation", "revision": revision,
            "capture_id": "c", "annotation_kind": "reviewed-no-current-semantic-delta",
            "exact_scope_json": text({"coverage": "complete artifact", "artifact_ordinal": 0}),
            "lifecycle": lifecycle, "predecessor_revision": None if revision == 1 else revision - 1,
            "created_actor": "root", "created_epoch_id": "epoch", "created_at": "fixture", "payload_digest": "a" * 64}, commit)

    def seal(self, cut):
        self.binding = {"request_sha256": "b" * 64, "source": {"project_id": "p", "project_commit": cut}}
        self.target.execute("INSERT INTO rebuild_source_state VALUES(1,?,?)", (text(self.binding),
            text({"journal_prefix_complete": True, "source_authentication_complete": True})))
        for commit in range(1, cut + 1):
            self.source.execute("INSERT INTO project_commit VALUES(?)", (commit,))
            refs = self.events.get(commit, [])
            self.target.execute("INSERT INTO rebuild_source_journal VALUES(?,?,?,?)", (commit, commit, "d" * 64,
                text({"command_kind": "commit_raw_capture" if any(ref["table"] == "raw_capture" for ref in refs) else "fixture",
                      "auxiliary_writes_json": text(refs), "evidence_head_advances_json": text(self.heads.get(commit, []))})))
            for ref in refs:
                self.target.execute("INSERT INTO rebuild_source_auxiliary VALUES(?,?,?,?,?)",
                    (ref["table"], text(ref["primary_key"]), commit, commit, text(ref)))
        self.source.commit()
        self.target.commit()
        self.source.execute("BEGIN")
        self.target.execute("BEGIN")

    def emit(self, source, *, current):
        for variant, fields in source.fields.items():
            self.target.execute("INSERT INTO emitted VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(identity,kind,revision,variant) "
                "DO UPDATE SET current=max(current,excluded.current)", (source.identity, source.kind, source.revision,
                variant, int(current), source.origin_commit, source.source_origin_commit, text(source.document),
                text(fields), text(source.inventory_metadata)))

    def replay(self):
        return CaptureReplay(self.source, self.target, self.binding, emit_source=self.emit)

    def step(self, *, max_units=1, max_bytes=1_000_000):
        progress = self.replay().step({"max_units": max_units, "max_bytes": max_bytes})
        self.target.commit()
        self.target.execute("BEGIN")
        return progress

    def finish(self, *, max_units=1):
        for _ in range(2000):
            progress = self.step(max_units=max_units)
            if progress["complete"]:
                return
            if "required_bytes" in progress and progress["units"] == 0:
                raise AssertionError(progress)
        raise AssertionError("fixture replay did not finish")

    def reopen(self):
        self.target.commit()
        self.close()
        self.source = sqlite3.connect(self.source_path)
        self.source.row_factory = sqlite3.Row
        self.target = sqlite3.connect(self.target_path)
        self.source.execute("BEGIN")
        self.target.execute("BEGIN")

    def roots(self, identity="c"):
        return self.target.execute("SELECT revision,current,descriptor FROM emitted WHERE identity=? "
            "AND kind='capture' AND variant='root' ORDER BY revision", (identity,)).fetchall()


class RetainedCaptureReplayTests(unittest.TestCase):
    def fixture(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        fixture = Fixture(Path(directory.name))
        self.addCleanup(fixture.close)
        return fixture

    def test_immutable_sources_and_distinct_root_occurrences_survive_cold_resume(self):
        fixture = self.fixture()
        fixture.capture("c", 1, artifacts=2)
        fixture.checkpoint(2)
        fixture.checkpoint(3)  # No descriptor change once already before baseline.
        fixture.seal(3)
        for _ in range(5):
            fixture.step()
        fixture.reopen()
        with patch.object(store, "_validated_journal_index", side_effect=AssertionError("global index")), \
             patch.object(store, "_validated_transition_journal_chain", side_effect=AssertionError("whole history")), \
             patch.object(store, "_validated_raw_capture_read_from_connection", side_effect=AssertionError("custody fallback")):
            fixture.finish()
        self.assertEqual([(row[0], row[1]) for row in fixture.roots()], [(1, 0), (2, 1)])
        immutable = fixture.target.execute("SELECT identity,revision,current,origin,source_origin FROM emitted "
            "WHERE variant='delegated' ORDER BY identity").fetchall()
        self.assertEqual(immutable, [("c", 0, 1, 1, 1), ("c#0", 0, 1, 1, 1), ("c#1", 0, 1, 1, 1)])
        self.assertEqual(fixture.step()["complete"], True)

    def test_checkpoint_fanout_cursor_is_durable_and_does_not_publish_intermediate_event(self):
        fixture = self.fixture()
        for ordinal in range(12):
            fixture.capture(f"c{ordinal:02}", ordinal + 1)
        fixture.checkpoint(13)
        fixture.seal(13)
        observed_cursor = None
        for _ in range(300):
            fixture.step()
            tasks = fixture.target.execute("SELECT payload_json FROM rebuild_capture_work WHERE stage=2").fetchall()
            for row in tasks:
                task = json.loads(row[0])
                if task["kind"] == "origins" and task["after"][1] == "c04":
                    observed_cursor = task
                    break
            if observed_cursor is not None:
                break
        self.assertIsNotNone(observed_cursor)
        self.assertEqual(fixture.target.execute("SELECT count(*) FROM emitted WHERE variant='root' AND revision=13").fetchone()[0], 0)
        fixture.reopen()
        fixture.finish()
        self.assertEqual(fixture.target.execute("SELECT count(*) FROM emitted WHERE variant='root' AND revision=13 AND current=1").fetchone()[0], 12)

    def test_failed_terminal_boundary_updates_old_output_and_late_output(self):
        fixture = self.fixture()
        fixture.epoch("epoch", failed=5)
        fixture.capture("c", 3, epoch="epoch")
        fixture.checkpoint(4)
        fixture.checkpoint(6)
        fixture.capture("late", 7, epoch="epoch")
        fixture.checkpoint(8)
        fixture.seal(8)
        fixture.finish()
        history = fixture.roots()
        self.assertEqual([row[0] for row in history], [3, 4, 5, 6])
        descriptors = [json.loads(row[2])["capture_descriptor"] for row in history]
        self.assertTrue(descriptors[2]["failed_interval_or_late_output"])
        self.assertFalse(descriptors[3]["failed_interval_or_late_output"])
        self.assertEqual([row[0] for row in fixture.roots("late")], [7, 8])

    def test_evidence_set_dedup_and_overlapping_coverers_emit_only_boolean_changes(self):
        fixture = self.fixture()
        fixture.capture("c", 1)
        fixture.evidence("a", 1, 2, duplicates=2)
        fixture.evidence("b", 1, 3)
        fixture.evidence("a", 2, 4, covered=False)
        fixture.evidence("b", 2, 5, covered=False)
        fixture.seal(5)
        fixture.finish()
        self.assertEqual([row[0] for row in fixture.roots()], [1, 2, 5])
        self.assertEqual(fixture.target.execute("SELECT coverer_count FROM rebuild_capture_artifact").fetchone()[0], 0)

    def test_annotation_reopening_restores_pending_without_changing_custody(self):
        fixture = self.fixture()
        fixture.epoch("epoch")
        fixture.capture("c", 3, epoch="epoch")
        fixture.annotation(1, 4)
        fixture.annotation(2, 5, lifecycle="removed")
        fixture.seal(5)
        fixture.finish()
        self.assertEqual([row[0] for row in fixture.roots()], [3, 4, 5])
        self.assertEqual(fixture.target.execute("SELECT count(*) FROM emitted WHERE variant='delegated' AND kind='capture'").fetchone()[0], 1)

    def test_capture_epoch_must_have_been_bound_strictly_before_custody(self):
        fixture = self.fixture()
        fixture.epoch("epoch", bound=3)
        fixture.capture("c", 3, epoch="epoch")
        fixture.seal(3)
        with self.assertRaisesRegex(store.WorkspaceIntegrityError, "then-bound"):
            fixture.finish()

    def test_oversized_journal_and_capture_group_stay_pending_without_cursor_or_output(self):
        fixture = self.fixture()
        fixture.capture("c", 1, artifacts=3, assignment="long-" * 500)
        fixture.seal(1)
        progress = fixture.step(max_bytes=1)
        self.assertEqual(progress["journal_sequence"], 0)
        self.assertGreater(progress["required_bytes"], 1)
        for _ in range(20):
            fixture.step()
            if (fixture.target.execute("SELECT count(*) FROM rebuild_capture_item").fetchone()[0]
                    and not fixture.target.execute("SELECT 1 FROM rebuild_capture_work LIMIT 1").fetchone()):
                break
        progress = fixture.step(max_bytes=10)
        self.assertEqual(progress["units"], 0)
        self.assertGreater(progress["required_bytes"], 10)
        self.assertEqual(fixture.target.execute("SELECT count(*) FROM emitted").fetchone()[0], 0)
        fixture.reopen()
        fixture.finish()
        self.assertEqual(len(fixture.roots()), 1)

    def test_callback_output_and_replay_cursor_rollback_together(self):
        fixture = self.fixture()
        fixture.capture("c", 1)
        fixture.seal(1)
        for _ in range(10):
            fixture.step()
            if (fixture.target.execute("SELECT count(*) FROM rebuild_capture_item").fetchone()[0]
                    and not fixture.target.execute("SELECT 1 FROM rebuild_capture_work LIMIT 1").fetchone()):
                break
        before = fixture.target.execute("SELECT state_json FROM rebuild_capture_state").fetchone()[0]
        calls = []

        def failing_emit(source, *, current):
            fixture.emit(source, current=current)
            calls.append(source)
            raise RuntimeError("injected callback failure")

        replay = CaptureReplay(fixture.source, fixture.target, fixture.binding, emit_source=failing_emit)
        with self.assertRaisesRegex(RuntimeError, "injected"):
            replay.step({"max_units": 1, "max_bytes": 1_000_000})
        self.assertEqual(len(calls), 1)
        fixture.target.rollback()
        fixture.target.execute("BEGIN")
        self.assertEqual(fixture.target.execute("SELECT count(*) FROM emitted").fetchone()[0], 0)
        self.assertEqual(fixture.target.execute("SELECT state_json FROM rebuild_capture_state").fetchone()[0], before)
        fixture.finish()
        self.assertEqual(len(fixture.roots()), 1)

    def test_wrong_binding_missing_blob_origin_and_unfinished_authentication_fail_closed(self):
        fixture = self.fixture()
        fixture.capture("c", 1)
        fixture.seal(1)
        fixture.replay()
        wrong = {**fixture.binding, "request_sha256": "c" * 64}
        with self.assertRaisesRegex(ValueError, "another request"):
            CaptureReplay(fixture.source, fixture.target, wrong, emit_source=fixture.emit)
        fixture.target.execute("UPDATE rebuild_source_state SET state_json=?", (text({"journal_prefix_complete": True}),))
        with self.assertRaisesRegex(ValueError, "completed source authentication"):
            fixture.step()
        fixture.target.execute("UPDATE rebuild_source_state SET state_json=?", (text({"journal_prefix_complete": True, "source_authentication_complete": True}),))
        fixture.target.execute("DELETE FROM rebuild_source_auxiliary WHERE table_name='blob'")
        with self.assertRaisesRegex(store.WorkspaceIntegrityError, "exact authenticated journal origin"):
            fixture.finish()

    def test_caller_transactions_are_required(self):
        fixture = self.fixture()
        fixture.capture("c", 1)
        fixture.seal(1)
        fixture.target.commit()
        with self.assertRaisesRegex(ValueError, "held source snapshot"):
            fixture.replay()

    def test_stop_request_saves_only_completed_units_and_cold_resume_continues(self):
        fixture = self.fixture()
        fixture.capture("c", 1)
        fixture.seal(1)
        with patch("research_core.retained_rebuild_capture.time.monotonic", return_value=10):
            result = fixture.replay().step({"max_units": 100, "max_bytes": 1_000_000,
                "deadline_monotonic": 11, "stop_requested": iter((False, True)).__next__})
        self.assertTrue(result["stopped"])
        self.assertEqual(result["units"], 1)
        self.assertEqual(result["journal_sequence"], 1)
        self.assertEqual(result["completed_journal_sequence"], 0)
        self.assertEqual(fixture.target.execute("SELECT count(*) FROM rebuild_capture_item").fetchone()[0], 0)
        fixture.reopen()
        fixture.finish()
        self.assertEqual(len(fixture.roots()), 1)

    def test_expired_deadline_stops_before_first_unit(self):
        fixture = self.fixture()
        fixture.capture("c", 1)
        fixture.seal(1)
        with patch("research_core.retained_rebuild_capture.time.monotonic", return_value=10):
            result = fixture.replay().step({"max_units": 100, "max_bytes": 1_000_000,
                "deadline_monotonic": 9})
        self.assertTrue(result["stopped"])
        self.assertEqual(result["units"], 0)
        self.assertEqual(result["journal_sequence"], 0)
        self.assertEqual(fixture.target.execute("SELECT count(*) FROM rebuild_capture_work").fetchone()[0], 0)
        fixture.finish()
        self.assertEqual(len(fixture.roots()), 1)


if __name__ == "__main__":
    unittest.main()
