"""Connect authenticated field chunks to persistent native lexical workers.

Source cursor, prepared block reference and lexical continuation are committed
in the same *working* database transaction.  This database is not the serving
target.  External blocks are immutable and durable before their references;
unreferenced bounded output after a crash is retained, not evidence of success.
"""

from __future__ import annotations

import sqlite3
import struct
import time
from typing import Any, Callable, Mapping

from .retained_rebuild_contract import RebuildContractError
from .retained_rebuild_job import StopRequested
from .retained_rebuild_native import FoldCursor, NativeBulk, Prepared, _Reader
from .retained_rebuild_runs import RUN_DDL, RunFiles, register_run


_DDL = (
    "CREATE TABLE IF NOT EXISTS rebuild_prepare_state (singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
    "next_unit INTEGER NOT NULL, completed_chunks INTEGER NOT NULL, raw_bytes INTEGER NOT NULL, "
    "folded_bytes INTEGER NOT NULL, gram_rows INTEGER NOT NULL, sorted_gram_rows INTEGER NOT NULL, gram_runs INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS rebuild_prepare_field (source_id INTEGER NOT NULL, field INTEGER NOT NULL, "
    "next_segment INTEGER NOT NULL, cursor BLOB NOT NULL, gram_runs INTEGER NOT NULL, gram_records INTEGER NOT NULL, "
    "PRIMARY KEY(source_id,field)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rebuild_prepare_output (source_id INTEGER NOT NULL, field INTEGER NOT NULL, "
    "segment INTEGER NOT NULL, unit INTEGER NOT NULL, request_sha256 BLOB NOT NULL, run_id TEXT NOT NULL, "
    "gram_run_id TEXT, response_sha256 BLOB NOT NULL, text_sha256 BLOB NOT NULL, "
    "PRIMARY KEY(source_id,field,segment)) WITHOUT ROWID",
    "CREATE INDEX IF NOT EXISTS rebuild_prepare_output_grams ON rebuild_prepare_output(source_id,field,segment) "
    "WHERE gram_run_id IS NOT NULL",
)


def _cursor(raw: bytes) -> FoldCursor:
    reader = _Reader(raw)
    result = reader.cursor()
    reader.finish()
    return result


class FieldPreparer:
    def __init__(self, connection: sqlite3.Connection, extractor: Any, native: NativeBulk,
                 files: RunFiles, *, observe: Callable[[Mapping[str, Any]], None] | None = None) -> None:
        self.connection, self.extractor, self.native, self.files = connection, extractor, native, files
        self.observe = observe
        self.diagnostics_complete = True
        # Bounded, disposable native results, never a recovery authority. The
        # source queue and lexical cursor advance only with their outer COMMIT.
        self._batch: dict[str, Any] | None = None
        self._staged: Prepared | None = None

    @property
    def has_pending(self) -> bool:
        return self._batch is not None

    def _observe(self) -> None:
        batch = self._batch
        if batch is None or self.observe is None:
            return
        try:
            # Completed means committed prefix frames, not native emissions.
            self.observe({"unit": "prepared_chunks", "completed_units": batch["committed"],
                "total_units": len(batch["chunks"]), "pending_units": len(batch["chunks"]) - batch["committed"],
                "read_bytes": batch["raw_bytes"], "written_bytes": batch["folded_bytes"]})
        except Exception:
            self.diagnostics_complete = False

    def committed(self) -> None:
        """Called by ExtractionStage only after its actual successful COMMIT."""
        item = self._staged
        if item is None:
            return
        batch = self._batch
        assert batch is not None
        batch["frames"].pop(item.frame.unit)
        batch["committed"] += 1
        batch["folded_bytes"] += len(item.folded_utf8)
        self._staged = None
        self._observe()
        if batch["committed"] == len(batch["chunks"]):
            self._batch = None
        # This releases an ephemeral native ticket, not durable work. If the
        # response is lost, ExtractionStage closes and a new process recovers
        # the already committed prefix; it must never publish this frame twice.
        self.native.acknowledge_sorted(item)

    def _receive(self, frames: bytes = b"") -> None:
        batch = self._batch
        assert batch is not None
        output, state = self.native.prepare_raw(frames)
        for frame in output:
            if frame.unit in batch["seen"] or frame.unit not in batch["pending"]:
                raise RebuildContractError("native prepared an unexpected or duplicate unit")
            batch["seen"].add(frame.unit)
            batch["frames"][frame.unit] = frame
        if state["failed_total"]:
            raise RebuildContractError("native preparation returned failed outcomes")
        batch["native_pending"] = state["pending"]
        if state["pending"] != len(batch["pending"]) - len(batch["seen"]):
            raise RebuildContractError("native pending count differs from submitted batch")
        if not state["pending"] and batch["seen"] != set(batch["pending"]):
            raise RebuildContractError("native response omitted a submitted unit")
        self._observe()

    def initialize(self) -> None:
        if not self.connection.in_transaction:
            raise RebuildContractError("preparation initialization requires work transaction")
        for statement in _DDL:
            self.connection.execute(statement)
        if self.connection.execute("SELECT 1 FROM sqlite_master WHERE name='rhx_rebuild_runs'").fetchone() is None:
            self.connection.execute(RUN_DDL)
        self.connection.execute("INSERT OR IGNORE INTO rebuild_prepare_state VALUES(1,1,0,0,0,0,0,0)")

    def step(self, *, max_chunks: int, max_bytes: int, deadline_monotonic: float,
             stop_requested: Callable[[], bool]) -> Mapping[str, int]:
        if not self.connection.in_transaction:
            raise RebuildContractError("preparation requires work transaction")
        if self._staged is not None:
            raise RebuildContractError("prepared frame awaits its owning COMMIT")
        if type(max_chunks) is not int or max_chunks < 1 or type(max_bytes) is not int or max_bytes < 1:
            raise RebuildContractError("preparation requires a positive work envelope", reason="resource_budget", operation="bulk_prepare")
        empty = {"chunks": 0, "raw_bytes": 0, "folded_bytes": 0, "gram_rows": 0, "required_bytes": 0}
        if stop_requested():
            raise StopRequested()
        if time.monotonic() >= deadline_monotonic:
            return empty
        # One call decodes/publishes at most ONE prefix frame. Parallel native
        # submission remains bounded by its configured batch/inflight envelope.
        try:
            if self._batch is None:
                selected = self._submit(max_chunks=max_chunks, max_bytes=max_bytes)
                if selected is not None:
                    return {**empty, "required_bytes": selected}
            batch = self._batch
            assert batch is not None
            unit = batch["first_unit"] + batch["committed"]
            while unit not in batch["frames"]:
                if stop_requested():
                    raise StopRequested()
                if time.monotonic() >= deadline_monotonic:
                    return empty
                self._receive()
            if stop_requested():
                raise StopRequested()
            # Receiving a complete batch is not permission to start its costly
            # decoding/publication after the scheduling budget has expired.
            if time.monotonic() >= deadline_monotonic:
                return empty
            row, previous, digest = batch["pending"][unit]
            if len(row["utf8"]) > max_bytes:
                return {**empty, "required_bytes": len(row["utf8"])}
            current = self.connection.execute("SELECT next_unit FROM rebuild_prepare_state WHERE singleton=1").fetchone()
            if current is None or current[0] != unit:
                raise RebuildContractError("native batch cache differs from committed prefix")
            lexical = self.connection.execute(
                "SELECT next_segment,cursor FROM rebuild_prepare_field WHERE source_id=? AND field=?",
                (row["source_id"], row["field"])).fetchone()
            if ((lexical is None and (row["segment"] != 0 or previous != FoldCursor()))
                    or (lexical is not None and (lexical[0] != row["segment"] or _cursor(lexical[1]) != previous))):
                raise RebuildContractError("cached lexical cursor differs from committed field")
            item = self.native.inspect_sorted(batch["frames"][unit])
            if (item.request_digest != digest
                    or (item.source, item.field, item.segment) != (row["source_id"], row["field"], row["segment"])
                    or item.cursor.raw_bytes != row["end"]
                    or item.cursor.folded_scalars < previous.folded_scalars
                    or item.cursor.finished != bool(row["is_last"])):
                raise RebuildContractError("native prepared cursor does not bind exact source chunk")
            # Once this bounded frame starts, finish its durable publication and
            # scalar cursor update. A scheduling target is not a rollback timer.
            # The caller closes the tiny outer checkpoint/COMMIT immediately.
            reference = self.files.publish(((struct.pack(">QIQ", item.source, item.field, item.segment), bytes(item.text.frame.raw)),))
            register_run(self.connection, scope=self.native.codec.build, stream=b"prepared", reference=reference)
            public = {**reference, "first_key": reference["first_key"].hex(), "last_key": reference["last_key"].hex()}
            gram_reference = None
            gram_public = None
            if item.text.sorted_records:
                gram_reference = self.files.publish_packed(item.gram_run, reference={
                    "run_id": item.text.gram_digest.hex(), "byte_length": item.text.gram_bytes,
                    "record_count": item.text.sorted_records, "first_key": item.text.first_key, "last_key": item.text.last_key})
                register_run(self.connection, scope=self.native.codec.build, stream=b"prepared-grams", reference=gram_reference)
                gram_public = {**gram_reference, "first_key": gram_reference["first_key"].hex(), "last_key": gram_reference["last_key"].hex()}
            self.connection.execute(
                "INSERT INTO rebuild_prepare_field VALUES(?,?,?,?,?,?) ON CONFLICT(source_id,field) "
                "DO UPDATE SET next_segment=excluded.next_segment,cursor=excluded.cursor,"
                "gram_runs=gram_runs+excluded.gram_runs,gram_records=gram_records+excluded.gram_records",
                (item.source, item.field, item.segment + 1, item.cursor.encode(), int(gram_reference is not None), item.text.sorted_records))
            self.connection.execute("INSERT INTO rebuild_prepare_output VALUES(?,?,?,?,?,?,?,?,?)",
                (item.source, item.field, item.segment, item.frame.unit, item.request_digest, reference["run_id"],
                 None if gram_reference is None else gram_reference["run_id"], item.response_digest, item.text_digest))
            self.extractor.acknowledge_chunks([row], run_reference={"segments": [{"text": public, "grams": gram_public,
                "response_sha256": item.response_digest.hex(), "text_sha256": item.text_digest.hex()}], "kind": "prepared_sorted_chunks.v2"})
            raw_bytes, folded_bytes = len(row["utf8"]), len(item.folded_utf8)
            self.connection.execute(
                "UPDATE rebuild_prepare_state SET next_unit=?,completed_chunks=completed_chunks+1,"
                "raw_bytes=raw_bytes+?,folded_bytes=folded_bytes+?,gram_rows=gram_rows+?,"
                "sorted_gram_rows=sorted_gram_rows+?,gram_runs=gram_runs+? WHERE singleton=1",
                (unit + 1, raw_bytes, folded_bytes, item.gram_count, item.text.sorted_records, int(gram_reference is not None)))
            self._staged = item  # Cache does not advance before outer COMMIT.
            return {"chunks": 1, "raw_bytes": raw_bytes, "folded_bytes": folded_bytes,
                "gram_rows": item.gram_count, "required_bytes": 0}
        except BaseException:
            try:
                self.native.cancel()
            except Exception:
                self.diagnostics_complete = False
            raise

    def _submit(self, *, max_chunks: int, max_bytes: int) -> int | None:
        # Reserve exact conservative header/cursor overhead before selecting
        # source chunks. A caller's row budget cannot over-admit the pool or
        # batch envelope; legal long fields continue through subsequent chunks.
        max_chunks = min(max_chunks, self.native.config["max_batch_frames"], self.native.config["max_inflight"])
        max_bytes = min(max_bytes, self.native.config["max_batch_input"] - max_chunks * 256)
        if max_chunks < 1 or max_bytes < 1:
            raise RebuildContractError("preparation batch has no available resource envelope", reason="resource_budget", operation="bulk_prepare")
        selected = self.extractor.ready_chunks({"max_units": max_chunks, "max_bytes": max_bytes})
        chunks = selected["chunks"]
        if not chunks:
            return selected.get("required_bytes") or 0
        if len({(row["source_id"], row["field"]) for row in chunks}) != len(chunks):
            raise RebuildContractError("one batch contains dependent chunks of the same field")
        state = self.connection.execute("SELECT next_unit FROM rebuild_prepare_state WHERE singleton=1").fetchone()
        if state is None:
            raise RebuildContractError("preparation state is missing")
        next_unit = int(state[0])
        pending: dict[int, tuple[Mapping[str, Any], FoldCursor, bytes]] = {}
        frames: list[bytes] = []
        for position, row in enumerate(chunks):
            previous = self.connection.execute(
                "SELECT next_segment,cursor FROM rebuild_prepare_field WHERE source_id=? AND field=?",
                (row["source_id"], row["field"]),
            ).fetchone()
            cursor = FoldCursor() if previous is None else _cursor(previous[1])
            segment = 0 if previous is None else int(previous[0])
            if row["segment"] != segment or row["offset"] != cursor.raw_bytes or row["end"] != row["offset"] + len(row["utf8"]):
                raise RebuildContractError("field source and preparation cursors differ")
            unit = next_unit + position
            frame = self.native.codec.field_chunk(unit=unit, source=row["source_id"], field=row["field"],
                segment=segment, cursor=cursor, final=bool(row["is_last"]), data=row["utf8"])
            frames.append(frame)
            pending[unit] = row, cursor, frame[96:128]
        if sum(map(len, frames)) > self.native.config["max_batch_input"]:
            raise RebuildContractError("prepared batch framing exceeds admitted bytes", reason="resource_budget", operation="bulk_prepare")
        self._batch = {"chunks": chunks, "first_unit": next_unit, "pending": pending,
            "frames": {}, "seen": set(), "committed": 0, "native_pending": len(chunks),
            "raw_bytes": sum(len(row["utf8"]) for row in chunks), "folded_bytes": 0}
        self._receive(b"".join(frames))
        return None
