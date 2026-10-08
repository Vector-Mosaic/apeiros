"""Staging-only extractor cursor/transport tests, not bulk qualification.

The journal fixture uses the real canonical row authenticator.  Directly issued
SourceProjection values in the field tests isolate UTF-8 transport; they do not
stand in for source custody, retained-history or Capture replay qualification.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from research_core import workspace_store as store
from research_core.json_support import canonical_json_bytes
from research_core.owner_content_access import SourceProjection
from research_core.retained_rebuild_source import SourceExtractor


def _json(value):
    return canonical_json_bytes(value).decode("utf-8")


def _sha(value):
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _rows(cursor):
    return [tuple(row) for row in cursor]


def _source():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE workspace_metadata(singleton INTEGER PRIMARY KEY,project_id TEXT,"
        "current_project_commit INTEGER,current_root_digest TEXT,transition_head_digest TEXT,canonical_authority_digest TEXT)")
    db.execute("CREATE TABLE project_commit(commit_no INTEGER PRIMARY KEY,project_id TEXT,"
        "root_digest TEXT,transition_head_digest TEXT,canonical_authority_digest TEXT,command_id TEXT,created_by TEXT,created_at TEXT)")
    db.execute("CREATE TABLE command_result(command_id TEXT PRIMARY KEY,actor TEXT,request_digest TEXT,writer_epoch INTEGER,"
        "project_commit_no INTEGER,created_at TEXT,result_json TEXT,result_digest TEXT)")
    db.execute("CREATE INDEX result_commit ON command_result(project_commit_no)")
    db.execute("CREATE TABLE writer_epoch(epoch INTEGER PRIMARY KEY,project_id TEXT,owner TEXT,lifecycle TEXT,"
        "creation_basis TEXT,predecessor_epoch INTEGER,takeover_evidence_json TEXT,created_at TEXT,closed_at TEXT,row_digest TEXT)")
    writer = dict(epoch=1, project_id="project", owner="fixture", lifecycle="offline", creation_basis="fixture",
        predecessor_epoch=None, takeover_evidence_json="{}", created_at="2026-10-07T00:00:00Z", closed_at=None)
    db.execute("INSERT INTO writer_epoch VALUES(?,?,?,?,?,?,?,?,?,?)", (*writer.values(), store._writer_digest(writer)))
    db.execute("INSERT INTO project_commit VALUES(?,?,?,?,?,?,?,?)", (0, "project", "9" * 64, None, "a" * 64, None, "fixture", writer["created_at"]))
    db.execute("CREATE TABLE transition_journal(sequence_no INTEGER PRIMARY KEY,project_id TEXT,"
        "project_commit_no INTEGER,command_id TEXT,command_kind TEXT,request_digest TEXT,actor TEXT,writer_epoch INTEGER,"
        "changed_heads_json TEXT,auxiliary_writes_json TEXT,auxiliary_writes_digest TEXT,"
        "evidence_head_advances_json TEXT,evidence_head_advances_digest TEXT,authorization_json TEXT,"
        "canonical_effect TEXT,predecessor_digest TEXT,created_at TEXT,digest_sha256 TEXT,changed_head_rows_json TEXT,result_payload_digest TEXT)")
    previous = None
    for number in (1, 2):
        reference = f"context:context.fixture@{number}"
        changed = [{"reference": reference, "payload_digest": str(number) * 64, "row_digest": "3" * 64}]
        advances = ([{"evidence_id": "evidence.internal", "target_revision": 1,
            "target_payload_digest": "4" * 64, "expected_revision": None, "expected_payload_digest": None}] if number == 1 else [])
        auxiliary = ([{"table": "blob", "primary_key": {"blob_sha256": "6" * 64},
            "row_digest": "7" * 64}] if number == 1 else [])
        authorization = {}
        body = {"sequence_no": number, "project_id": "project", "project_commit_no": number,
            "command_id": f"command.{number}", "command_kind": "fixture", "request_digest": "8" * 64,
            "actor": "fixture", "writer_epoch": 1, "changed_heads": [reference],
            "auxiliary_writes_digest": _sha(auxiliary), "evidence_head_advances_digest": _sha(advances),
            "authorization_digest": _sha(authorization), "canonical_effect": "none",
            "predecessor_digest": previous, "created_at": "2026-10-07T00:00:00Z",
            "changed_head_rows_digest": _sha(changed), "result_payload_digest": _sha({"fixture": number})}
        digest = _sha(body)
        db.execute("INSERT INTO transition_journal VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            number, "project", number, body["command_id"], "fixture", body["request_digest"], "fixture", 1,
            _json([reference]), _json(auxiliary), _sha(auxiliary), _json(advances), _sha(advances), _json(authorization),
            "none", previous, body["created_at"], digest, _json(changed), body["result_payload_digest"],
        ))
        db.execute("INSERT INTO project_commit VALUES(?,?,?,?,?,?,?,?)", (
            number, "project", "9" * 64, digest, "a" * 64, body["command_id"], "fixture", body["created_at"],
        ))
        result = {"result": {"fixture": number}, "project_commit": number, "root_digest": "9" * 64,
            "transition_digest": digest, "changed_heads": [reference], "auxiliary_writes_digest": _sha(auxiliary),
            "evidence_head_advances_digest": _sha(advances), "auxiliary_write_count": len(auxiliary), "canonical_effect": "none"}
        db.execute("INSERT INTO command_result VALUES(?,?,?,?,?,?,?,?)", (
            body["command_id"], "fixture", body["request_digest"], 1, number, body["created_at"], _json(result), _sha(result),
        ))
        previous = digest
    db.execute("INSERT INTO workspace_metadata VALUES(1,?,?,?,?,?)", ("project", 2, "9" * 64, previous, "a" * 64))
    db.commit()
    db.execute("BEGIN")
    binding = {"request_sha256": "b" * 64, "source": {
        "backup_root": "/fixture/source", "manifest_sha256": "c" * 64, "database_sha256": "d" * 64,
        "project_id": "project", "project_commit": 2, "root_digest": "9" * 64,
        "transition_head_digest": previous, "canonical_authority_digest": "a" * 64,
        "captured_at": "2026-10-07T00:00:00Z",
    }}
    return db, binding


class RetainedRebuildSourceTests(unittest.TestCase):
    def setUp(self):
        self.source, self.binding = _source()
        self.addCleanup(self.source.close)
        self.target = sqlite3.connect(":memory:")
        self.target.row_factory = sqlite3.Row
        self.addCleanup(self.target.close)
        self.target.execute("BEGIN")
        self.extractor = SourceExtractor(self.source, self.target, self.binding, field_chunk_bytes=5)
        # Genesis envelope is its own admitted unit, not an uncounted setup walk.
        self.extractor.step({"max_units": 1, "max_bytes": 100000})

    def test_journal_prefix_resumes_without_global_authentication(self):
        with patch.object(store, "_validated_journal_index", side_effect=AssertionError("global index forbidden")), \
                patch.object(store, "_validated_transition_journal_chain", side_effect=AssertionError("global chain forbidden")):
            first = self.extractor.step({"max_units": 1, "max_bytes": 100000})
            self.assertEqual(first["authenticated_journal_prefix"], 1)
            self.assertFalse(first["journal_prefix_complete"])
            self.target.commit()
            self.target.execute("BEGIN")
            resumed = SourceExtractor(self.source, self.target, self.binding)
            second = resumed.step({"max_units": 1, "max_bytes": 100000})
            self.assertEqual(second["authenticated_journal_prefix"], 2)
            finished = resumed.step({"max_units": 1, "max_bytes": 100000})
        self.assertTrue(finished["journal_prefix_complete"])
        self.assertFalse(finished["source_authentication_complete"])
        self.assertFalse(finished["complete"])
        self.assertEqual(finished["phase"], "source_authentication")
        self.assertEqual(_rows(self.target.execute("SELECT kind,identity,revision,project_commit FROM rebuild_source_selection "
            "ORDER BY kind,project_commit")), [
                ("context", "context.fixture", 1, 1), ("context", "context.fixture", 2, 2),
                ("evidence", "evidence.internal", 1, 1),
            ])
        # The extractor retains unsearchable Evidence selection events too;
        # selection is not inferred solely from searchable source emissions.
        self.assertEqual(_rows(self.target.execute("SELECT table_name,sequence_no FROM rebuild_source_auxiliary")), [("blob", 1)])

    def test_row_budget_reports_pending_work_without_invalidating_content(self):
        pending = self.extractor.step({"max_units": 1, "max_bytes": 1})
        self.assertGreater(pending["required_bytes"], 1)
        self.assertEqual(pending["pending_unit"], "indivisible_canonical_row")
        self.assertEqual(pending["units"], 0)
        self.assertEqual(pending["authenticated_journal_prefix"], 0)
        accepted = self.extractor.step({"max_units": 1, "max_bytes": pending["required_bytes"]})
        self.assertEqual(accepted["authenticated_journal_prefix"], 1)

    def test_failure_rolls_back_cursor_and_all_outputs_of_step(self):
        self.source.execute("UPDATE transition_journal SET digest_sha256=? WHERE sequence_no=2", ("e" * 64,))
        with self.assertRaisesRegex(store.WorkspaceIntegrityError, "digest mismatch"):
            self.extractor.step({"max_units": 2, "max_bytes": 100000})
        self.assertEqual(self.target.execute("SELECT count(*) FROM rebuild_source_journal").fetchone()[0], 0)
        state = json.loads(self.target.execute("SELECT state_json FROM rebuild_source_state").fetchone()[0])
        self.assertEqual(state["next_sequence"], 1)
        self.assertTrue(self.target.in_transaction)

    def test_gap_cannot_be_reported_as_authenticated_tail(self):
        self.source.execute("DELETE FROM transition_journal WHERE sequence_no=1")
        with self.assertRaisesRegex(store.WorkspaceIntegrityError, "exact pinned tail"):
            self.extractor.step({"max_units": 1, "max_bytes": 100000})

    def test_actual_close_reopen_keeps_only_committed_prefix(self):
        with TemporaryDirectory(prefix="rh-source-cursor-") as directory:
            path = Path(directory) / "construction.sqlite3"
            target = sqlite3.connect(path)
            target.row_factory = sqlite3.Row
            try:
                target.execute("BEGIN")
                extractor = SourceExtractor(self.source, target, self.binding)
                extractor.step({"max_units": 2, "max_bytes": 100000})
                target.commit()
                target.execute("BEGIN")
                extractor.step({"max_units": 1, "max_bytes": 100000})
            finally:
                target.close()  # Second unit deliberately uncommitted.
            reopened = sqlite3.connect(path)
            reopened.row_factory = sqlite3.Row
            try:
                reopened.execute("BEGIN")
                extractor = SourceExtractor(self.source, reopened, self.binding)
                result = extractor.step({"max_units": 1, "max_bytes": 100000})
                self.assertEqual(result["authenticated_journal_prefix"], 2)
                self.assertEqual(_rows(reopened.execute("SELECT sequence_no FROM rebuild_source_journal ORDER BY sequence_no")), [(1,), (2,)])
            finally:
                reopened.close()

    def _projected(self):
        fields = {"id": "context.fixture", "title": "", "content": "a😀é𐐀z", "relationships": "[]"}
        return SourceProjection("project", "mission", "context", "context.fixture", 1,
            "1" * 64, 1, {"mission_id": "mission"}, {"root": fields, "delegated": fields}, selected_at_commit=1)

    def test_field_blocks_are_scalar_aligned_replayable_and_variant_qualified(self):
        source = self._projected()
        ids = self.extractor._emit_source(source, current=False)
        self.assertEqual(ids, (1, 2))
        # This test isolates transport; direct issuance does not authenticate a
        # scientific source and the overall extractor must remain incomplete.
        received = []
        while self.target.execute("SELECT 1 FROM rebuild_source_field WHERE complete=0 LIMIT 1").fetchone():
            result = self.extractor.step({"max_units": 1, "max_bytes": 5})
            self.assertFalse(result["complete"])
            chunks = self.extractor.ready_chunks({"max_units": 1, "max_bytes": 5})["chunks"]
            received.extend(chunks)
            # A protocol-only fixture receipt: this does not claim the real
            # filesystem run writer's fsync/publication qualification.
            self.extractor.acknowledge_chunks(chunks, run_reference={"fixture_run": len(received)})
        for source_id, variant in self.target.execute("SELECT source_id,variant FROM rebuild_source_item ORDER BY source_id"):
            for field_no, field_name in enumerate(("id", "title", "content", "relationships")):
                chunks = [(item["segment"], item["offset"], item["utf8"], item["is_last"]) for item in received
                    if item["source_id"] == source_id and item["field"] == field_no]
                self.assertEqual([row[0] for row in chunks], list(range(len(chunks))))
                self.assertEqual(sum(row[3] for row in chunks), 1)
                raw = b""
                for _segment, offset, part, _last in chunks:
                    self.assertEqual(offset, len(raw))
                    part.decode("utf-8")
                    self.assertLessEqual(len(part), 5)
                    raw += part
                self.assertEqual(raw.decode("utf-8"), source.fields[variant][field_name])
        self.assertEqual(self.extractor._emit_source(source, current=True), ids)
        self.assertEqual(_rows(self.target.execute("SELECT current_at_cut FROM rebuild_source_item")), [(1,), (1,)])
        self.assertIsNone(self.target.execute("SELECT utf8 FROM rebuild_source_field LIMIT 1").fetchone()[0])

    def test_ready_queue_backpressure_and_exact_acknowledgment_retry(self):
        self.extractor._emit_source(self._projected(), current=False)
        emitted = self.extractor.step({"max_units": 1, "max_bytes": 5})
        self.assertTrue(emitted["ready_chunks"])
        blocked = self.extractor.step({"max_units": 1, "max_bytes": 5})
        self.assertEqual(blocked["units"], 0)
        chunks = self.extractor.ready_chunks({"max_units": 1, "max_bytes": 5})["chunks"]
        wrong = [{**chunks[0], "segment": 10}]
        with self.assertRaisesRegex(store.WorkspaceIntegrityError, "exact queued prefix"):
            self.extractor.acknowledge_chunks(wrong, run_reference={"fixture_run": 1})
        receipt = self.extractor.acknowledge_chunks(chunks, run_reference={"fixture_run": 1})
        self.assertEqual(self.extractor.acknowledge_chunks(chunks, run_reference={"fixture_run": 1}), receipt)
        self.assertEqual(self.extractor.ready_chunks({"max_units": 1, "max_bytes": 5})["chunks"], [])

    def test_empty_field_emits_once_and_rejects_missing_or_inconsistent_bytes(self):
        fields = {name: "" for name in ("id", "title", "content", "relationships")}
        source = SourceProjection("project", "mission", "context", "context.fixture", 1,
            "1" * 64, 1, {}, {"root": fields}, selected_at_commit=1)
        self.assertEqual(self.extractor._emit_source(source, current=False), (1,))
        for raw, segment in ((None, 0), (b"x", 0), ("", 0), (b"", 1)):
            with self.subTest(raw_type=type(raw).__name__, segment=segment):
                self.target.execute("UPDATE rebuild_source_field SET utf8=?,next_segment=? "
                    "WHERE source_id=1 AND field_no=0", (raw, segment))
                with self.assertRaisesRegex(store.WorkspaceIntegrityError, "retained UTF-8 bytes"):
                    self.extractor.step({"max_units": 1, "max_bytes": 5})
                self.assertEqual(self.target.execute("SELECT count(*) FROM rebuild_source_chunk").fetchone()[0], 0)
                self.assertEqual(self.extractor._load_state()["field_chunks"], 0)
        self.target.execute("UPDATE rebuild_source_field SET utf8=?,next_segment=0 WHERE source_id=1 AND field_no=0", (b"",))
        result = self.extractor.step({"max_units": 1, "max_bytes": 5})
        self.assertEqual((result["units"], result["bytes"]), (1, 0))
        first = self.extractor.ready_chunks({"max_units": 1, "max_bytes": 5})["chunks"]
        self.assertEqual(first, [{"source_id": 1, "field": 0, "segment": 0, "offset": 0,
            "end": 0, "utf8": b"", "is_last": True}])
        self.assertEqual(tuple(self.target.execute("SELECT utf8,next_offset,next_segment,complete FROM rebuild_source_field "
            "WHERE source_id=1 AND field_no=0").fetchone()), (None, 0, 1, 1))
        self.extractor.acknowledge_chunks(first, run_reference={"fixture_run": 1})
        self.target.commit()
        self.target.execute("BEGIN")
        reopened = SourceExtractor(self.source, self.target, self.binding)
        reopened.step({"max_units": 1, "max_bytes": 5})
        second = reopened.ready_chunks({"max_units": 1, "max_bytes": 5})["chunks"]
        self.assertEqual([(row["field"], row["segment"], row["utf8"], row["is_last"]) for row in second], [(1, 0, b"", True)])

    def test_parallel_ready_batch_has_one_chunk_per_field_and_stable_fifo_prefix(self):
        self.extractor._emit_source(self._projected(), current=False)
        self.extractor.step({"max_units": 4, "max_bytes": 20})
        first = self.extractor.ready_chunks({"max_units": 4, "max_bytes": 20})["chunks"]
        self.assertEqual(len(first), 4)
        self.assertEqual(len({(item["source_id"], item["field"]) for item in first}), 4)
        self.extractor.acknowledge_consumed(first[:1], consumer_reference={"fixture_cursor": 1})
        self.extractor.step({"max_units": 4, "max_bytes": 20})
        following = self.extractor.ready_chunks({"max_units": 3, "max_bytes": 20})["chunks"]
        self.assertEqual(following, first[1:])
        # A newly eligible next segment cannot jump ahead of in-flight fields.
        self.extractor.acknowledge_consumed(following, consumer_reference={"fixture_cursor": 4})
        self._assert_verifier_prefix_reopen_and_atomic_ack()

    def _assert_verifier_prefix_reopen_and_atomic_ack(self):
        """Actual extractor queue + independent lexical consumer, not full source qualification."""
        from research_core import retained_rebuild_verify as verify
        from research_core.retained_rebuild_qualification import RetainedQualification

        raw = ("x" * 255 + "ß𐀀A\0" * 2048).encode("utf-8")
        fields = {"id": "", "title": "", "content": raw.decode("utf-8"), "relationships": ""}
        projection = SourceProjection("project", "mission", "context", "context.prefix", 1,
            "1" * 64, 1, {"mission_id": "mission"}, {"root": fields}, selected_at_commit=1)
        binding = {"request_sha256": self.binding["request_sha256"], "project_id": "project",
                   "source_cut": 2, "target_cut": 3, "target_descriptor": {"fixture": "independent"}}
        budget = {"max_units": 256, "max_bytes": 65536}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "verification.sqlite3"
            db = sqlite3.connect(path, isolation_level=None)
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            try:
                extractor = SourceExtractor(self.source, db, self.binding)
                extractor._emit_source(projection, current=True)
                extractor.step({"max_units": 4, "max_bytes": 65536})
                owner = verify.RetainedVerifier(db, binding)
                # Two distinct empty-final originals each acknowledge once.
                for _ in range(2):
                    empty = owner.input_step(extractor, budget)
                    self.assertEqual((empty["input_units"], empty["input_bytes"]), (1, 0))
                original = extractor.ready_chunks({"max_units": 1, "max_bytes": 65536})["chunks"][0]
                self.assertEqual(original["utf8"], raw)
                db.commit()
                db.execute("BEGIN")
                for options in ({"stop_requested": lambda: True}, {"deadline_monotonic": 1}):
                    completed = []
                    result = owner.input_step(extractor, {**budget, **options},
                        prefix_completion=lambda: completed.append(True))
                    self.assertEqual((result["field_bytes"], result["input_units"]), (0, 0))
                    self.assertEqual(completed, [])

                clock, stopping, finishing = [100.0], [False], [False]
                @contextmanager
                def finish():
                    finishing[0] = True
                    try:
                        yield
                    finally:
                        finishing[0] = False
                # Cross deadline DURING one admitted subpiece with a real SQL
                # progress handler, retain that prefix, never start a second.
                real_add = owner.add_field_chunk
                def expire(*args, **kwargs):
                    clock[0] = 102.0
                    return real_add(*args, **kwargs)
                db.set_progress_handler(lambda: int(not finishing[0] and clock[0] >= 101), 1)
                try:
                    with ExitStack() as contexts, patch.object(verify.time, "monotonic", side_effect=lambda: clock[0]), \
                            patch.object(owner, "add_field_chunk", side_effect=expire) as calls:
                        partial = owner.input_step(extractor, {**budget, "deadline_monotonic": 101},
                            prefix_completion=lambda: contexts.enter_context(finish()))
                        self.assertEqual(calls.call_count, 1)
                        self.assertTrue(finishing[0])
                finally:
                    db.set_progress_handler(None, 0)
                self.assertFalse(finishing[0])
                self.assertEqual((partial["field_bytes"], partial["input_bytes"], partial["input_units"]), (256, 256, 0))
                subphase, work = RetainedQualification._work("input", {**partial,
                    "source_progress": {"phase": "source_authentication"}})
                self.assertEqual((subphase, work["read_bytes"]), ("field_prefix", 256))
                self.assertEqual(extractor.ready_chunks({"max_units": 1, "max_bytes": 65536})["chunks"][0], original)
                self.assertEqual(bytes(db.execute("SELECT pending FROM rv_field WHERE name='content'").fetchone()[0]), b"\xc3")

                def reopen():
                    nonlocal db, extractor, owner
                    db.commit()
                    db.close()
                    db = sqlite3.connect(path, isolation_level=None)
                    db.row_factory = sqlite3.Row
                    db.execute("BEGIN")
                    extractor = SourceExtractor(self.source, db, self.binding)
                    owner = verify.RetainedVerifier(db, binding)
                reopen()
                saved = owner.progress()
                # Changed same-length original cannot be spliced onto a prefix.
                db.execute("UPDATE rebuild_source_chunk SET utf8=? WHERE field_no=2", (b"z" + raw[1:],))
                with self.assertRaisesRegex(verify.VerificationError, "queued chunk"):
                    owner.input_step(extractor, budget)
                db.rollback()
                db.execute("BEGIN")
                self.assertEqual(owner.progress(), saved)
                # Genuine SQL failure still rolls all current prefix outputs
                # and its cursor back; no source acknowledgment survives.
                db.execute("CREATE TRIGGER fail_prefix BEFORE INSERT ON rv_position BEGIN SELECT RAISE(ABORT,'injected'); END")
                with self.assertRaises(sqlite3.IntegrityError):
                    owner.input_step(extractor, budget)
                db.rollback()
                db.execute("BEGIN")
                reopen()
                self.assertEqual(owner.progress(), saved)
                self.assertEqual(extractor.ready_chunks({"max_units": 1, "max_bytes": 65536})["chunks"][0], original)
                # Stop during an admitted piece finishes only that piece.
                real_add = owner.add_field_chunk
                def request_stop(*args, **kwargs):
                    stopping[0] = True
                    return real_add(*args, **kwargs)
                with patch.object(owner, "add_field_chunk", side_effect=request_stop) as calls:
                    partial = owner.input_step(extractor, {**budget, "stop_requested": lambda: stopping[0]})
                    self.assertEqual(calls.call_count, 1)
                self.assertEqual((partial["field_bytes"], partial["input_units"]), (512, 0))
                reopen()
                # Batching is retained: three admitted pieces, not three
                # mandatory transactions. Every transaction then cold reopens.
                partial = owner.input_step(extractor, {**budget, "max_units": 3})
                self.assertEqual(partial["input_bytes"], 3 * 256)
                reopen()
                while db.execute("SELECT 1 FROM rebuild_source_chunk WHERE field_no=2").fetchone():
                    result = owner.input_step(extractor, {**budget, "max_units": 3})
                    self.assertLessEqual(result["input_bytes"], 3 * 256)
                    reopen()
                self.assertEqual(result["input_units"], 1)
                self.assertEqual(owner.progress()["field_bytes"], len(raw))
                self.assertIsNone(owner._cursor("input_chunk"))
                self.assertEqual(owner.input_step(extractor, budget)["input_units"], 1)  # Empty last field.
                self.assertEqual(db.execute("SELECT count(*) FROM rebuild_source_run").fetchone()[0], 4)
                folded = raw.decode().casefold()
                actual = b"".join(bytes(row[0]) for row in db.execute("SELECT body FROM rv_text WHERE name='content' ORDER BY offset"))
                self.assertEqual(actual, folded.encode())
                self.assertEqual({tuple(row) for row in db.execute("SELECT gram,width FROM rv_fact WHERE name='content'")},
                    {(folded[i:i+n], n) for n in (1, 2, 3) for i in range(len(folded)-n+1)})
                self.assertEqual({tuple(row) for row in db.execute("SELECT gram,position FROM rv_position WHERE name='content'")},
                    {(folded[i:i+3], i) for i in range(len(folded)-2)})
            finally:
                db.close()

    def test_ordinary_scope_shape_is_separate_from_current_membership(self):
        self.extractor._emit_source(self._projected(), current=False)
        self.assertEqual(_rows(self.target.execute("SELECT DISTINCT scope,member FROM rebuild_source_ordinary ORDER BY scope")),
            [("current_at_cut", 0), ("retained_history", 1)])
        header = self.extractor.source_group_input(1)
        self.assertEqual(header["variants"], ["delegated", "root"])
        self.assertEqual(header["presence"], {"known_omissions": False})
        self.assertIsNone(header["capture"])
        self.assertFalse({"document", "fields", "inventory_metadata"} & set(header["qualification"]))
        self.assertEqual(self.extractor.source_group_ids(1), {"delegated": 2, "root": 1})

    def _issued_projection(self, kind, row):
        identity = row.get("annotation_id", row.get("object_id"))
        fields = {"id": identity, "title": "", "content": "fixture", "relationships": "[]"}
        return SourceProjection("project", "mission", kind, identity, row["revision"], row["payload_digest"],
            row["origin"], {"mission_id": "mission"}, {"root": fields}, selected_at_commit=row["origin"])

    def test_annotation_selection_transport_uses_authenticated_final_head(self):
        # Stub issuance isolates transport after authentication, not annotation
        # custody.  The real dependency/head proof is covered by auth/replay tests.
        self.source.execute("CREATE TABLE capture_scope_annotation_revision(annotation_id TEXT,revision INTEGER,"
            "payload_digest TEXT,origin INTEGER,PRIMARY KEY(annotation_id,revision))")
        self.source.execute("CREATE TABLE capture_scope_annotation_head(annotation_id TEXT PRIMARY KEY,revision INTEGER,payload_digest TEXT)")
        for revision in (1, 2):
            self.source.execute("INSERT INTO capture_scope_annotation_revision VALUES(?,?,?,?)",
                ("annotation.fixture", revision, str(revision) * 64, revision))
        self.source.execute("INSERT INTO capture_scope_annotation_head VALUES(?,?,?)", ("annotation.fixture", 2, "2" * 64))
        authentication = SimpleNamespace(source_unit_bytes=lambda *_: 1, authenticate_source=self._issued_projection)
        state = self.extractor._load_state()
        with patch.object(SourceExtractor, "_source_tables", return_value=(("capture-annotation", "capture_scope_annotation_revision", "annotation_id"),)):
            for _ in range(2):
                self.extractor._source_row(state, 100000, authentication)
        self.assertEqual(_rows(self.target.execute("SELECT revision,project_commit FROM rebuild_source_selection "
            "WHERE kind='capture-annotation' ORDER BY project_commit")), [(1, 1), (2, 2)])
        self.assertEqual(_rows(self.target.execute("SELECT revision,current_at_cut FROM rebuild_source_item ORDER BY revision")), [(1, 0), (2, 1)])

    def test_genesis_selection_excludes_authenticated_headless_retention(self):
        self.source.execute("CREATE TABLE strategy_revision(object_id TEXT,revision INTEGER,payload_digest TEXT,"
            "origin INTEGER,PRIMARY KEY(object_id,revision))")
        self.source.execute("CREATE TABLE strategy_head(object_id TEXT PRIMARY KEY,revision INTEGER,payload_digest TEXT)")
        self.target.execute("CREATE TABLE rebuild_auth_lineage(kind TEXT,identity TEXT,revision INTEGER,headless INTEGER,PRIMARY KEY(kind,identity))")
        for identity, headless in (("strategy.genesis", 0), ("strategy.retained", 1)):
            self.source.execute("INSERT INTO strategy_revision VALUES(?,?,?,?)", (identity, 1, "1" * 64, 0))
            self.target.execute("INSERT INTO rebuild_auth_lineage VALUES(?,?,?,?)", ("strategy", identity, 1, headless))
        self.source.execute("INSERT INTO strategy_head VALUES(?,?,?)", ("strategy.genesis", 1, "1" * 64))
        authentication = SimpleNamespace(source_unit_bytes=lambda *_: 1, authenticate_source=self._issued_projection)
        state = self.extractor._load_state()
        with patch.object(SourceExtractor, "_source_tables", return_value=(("strategy", "strategy_revision", "object_id"),)):
            for _ in range(2):
                self.extractor._source_row(state, 100000, authentication)
        self.assertEqual(_rows(self.target.execute("SELECT identity,project_commit FROM rebuild_source_selection")), [("strategy.genesis", 0)])
        self.assertEqual(_rows(self.target.execute("SELECT identity,current_at_cut FROM rebuild_source_item ORDER BY identity")),
            [("strategy.genesis", 1), ("strategy.retained", 0)])
        self.assertEqual(self.target.execute("SELECT count(*) FROM rebuild_source_retirement").fetchone()[0], 0)

    def test_binding_and_transaction_guards(self):
        self.target.row_factory = None
        with self.assertRaisesRegex(ValueError, "sqlite3.Row"):
            SourceExtractor(self.source, self.target, self.binding)
        self.target.row_factory = sqlite3.Row
        changed = {**self.binding, "request_sha256": "f" * 64}
        with self.assertRaisesRegex(ValueError, "another request"):
            SourceExtractor(self.source, self.target, changed)
        self.target.commit()
        with self.assertRaisesRegex(ValueError, "transaction"):
            self.extractor.step({"max_units": 1, "max_bytes": 100000})

    def test_cooperative_stop_has_no_cursor_or_output_effect(self):
        result = self.extractor.step({"max_units": 1, "max_bytes": 100000, "stop_requested": lambda: True})
        self.assertTrue(result["stopped"])
        self.assertEqual(result["units"], 0)
        self.assertEqual(result["authenticated_journal_prefix"], 0)


if __name__ == "__main__":
    unittest.main()
