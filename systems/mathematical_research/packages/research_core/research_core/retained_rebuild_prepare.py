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
    "folded_bytes INTEGER NOT NULL, gram_rows INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS rebuild_prepare_field (source_id INTEGER NOT NULL, field INTEGER NOT NULL, "
    "next_segment INTEGER NOT NULL, cursor BLOB NOT NULL, PRIMARY KEY(source_id,field)) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS rebuild_prepare_output (source_id INTEGER NOT NULL, field INTEGER NOT NULL, "
    "segment INTEGER NOT NULL, unit INTEGER NOT NULL, request_sha256 BLOB NOT NULL, run_id TEXT NOT NULL, "
    "PRIMARY KEY(source_id,field,segment)) WITHOUT ROWID",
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

    def initialize(self) -> None:
        if not self.connection.in_transaction:
            raise RebuildContractError("preparation initialization requires work transaction")
        for statement in _DDL:
            self.connection.execute(statement)
        if self.connection.execute("SELECT 1 FROM sqlite_master WHERE name='rhx_rebuild_runs'").fetchone() is None:
            self.connection.execute(RUN_DDL)
        self.connection.execute("INSERT OR IGNORE INTO rebuild_prepare_state VALUES(1,1,0,0,0,0)")

    def step(self, *, max_chunks: int, max_bytes: int, deadline_monotonic: float,
             stop_requested: Callable[[], bool]) -> Mapping[str, int]:
        if not self.connection.in_transaction:
            raise RebuildContractError("preparation requires work transaction")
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
            return {"chunks": 0, "raw_bytes": 0, "folded_bytes": 0, "gram_rows": 0,
                    "required_bytes": selected.get("required_bytes") or 0}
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
        results: dict[int, Prepared] = {}
        # A rollback invalidates all in-flight results. This driver is cancelled
        # on any error; a resume creates a new connection/pool from saved cursors.
        try:
            output, batch = self.native.prepare(b"".join(frames))
            while True:
                for item in output:
                    if item.frame.unit in results or item.frame.unit not in pending:
                        raise RebuildContractError("native prepared an unexpected or duplicate unit")
                    row, previous, digest = pending[item.frame.unit]
                    if (item.request_digest != digest
                            or (item.source, item.field, item.segment) != (row["source_id"], row["field"], row["segment"])
                            or item.cursor.raw_bytes != row["end"]
                            or item.cursor.folded_scalars < previous.folded_scalars
                            or item.cursor.finished != bool(row["is_last"])):
                        raise RebuildContractError("native prepared cursor does not bind exact source chunk")
                    results[item.frame.unit] = item
                if batch["failed_total"]:
                    raise RebuildContractError("native preparation returned failed outcomes")
                if self.observe is not None:
                    try:
                        self.observe({"unit": "prepared_chunks", "completed_units": len(results),
                                      "total_units": len(chunks), "pending_units": len(chunks) - len(results),
                                      "read_bytes": sum(len(row["utf8"]) for row in chunks), "written_bytes": 0})
                    except Exception:
                        # This callback is diagnostic only. Durable state remains
                        # authoritative and the parent tracks delivery health.
                        self.diagnostics_complete = False
                if stop_requested():
                    raise StopRequested()
                if time.monotonic() >= deadline_monotonic:
                    raise RebuildContractError("native preparation exceeded selected unit deadline")
                if batch["pending"] == 0:
                    break
                output, batch = self.native.prepare()
            if set(results) != set(pending):
                raise RebuildContractError("native response omitted a submitted unit")
            # One prepared frame is a bounded block. Multiple worker results do
            # not become one unbounded file or one complete scientific field.
            references: list[Mapping[str, Any]] = []
            for item in results.values():
                reference = self.files.publish(((struct.pack(">QIQ", item.source, item.field, item.segment),
                                                 bytes(item.frame.raw)),))
                register_run(self.connection, scope=self.native.codec.build, stream=b"prepared", reference=reference)
                references.append({**reference, "first_key": reference["first_key"].hex(),
                                   "last_key": reference["last_key"].hex()})
                self.connection.execute(
                    "INSERT INTO rebuild_prepare_field VALUES(?,?,?,?) ON CONFLICT(source_id,field) "
                    "DO UPDATE SET next_segment=excluded.next_segment,cursor=excluded.cursor",
                    (item.source, item.field, item.segment + 1, item.cursor.encode()),
                )
                self.connection.execute("INSERT INTO rebuild_prepare_output VALUES(?,?,?,?,?,?)",
                    (item.source, item.field, item.segment, item.frame.unit, item.request_digest, reference["run_id"]))
            public_reference = {"segments": references, "kind": "prepared_field_chunks.v1"}
            self.extractor.acknowledge_chunks(chunks, run_reference=public_reference)
            raw_bytes = sum(len(row["utf8"]) for row in chunks)
            folded_bytes = sum(len(item.folded_utf8) for item in results.values())
            gram_rows = sum(item.gram_count for item in results.values())
            self.connection.execute(
                "UPDATE rebuild_prepare_state SET next_unit=?,completed_chunks=completed_chunks+?,"
                "raw_bytes=raw_bytes+?,folded_bytes=folded_bytes+?,gram_rows=gram_rows+? WHERE singleton=1",
                (next_unit + len(chunks), len(chunks), raw_bytes, folded_bytes, gram_rows),
            )
            return {"chunks": len(chunks), "raw_bytes": raw_bytes, "folded_bytes": folded_bytes,
                    "gram_rows": gram_rows, "required_bytes": 0}
        except BaseException:
            try:
                self.native.cancel()
            except Exception:
                self.diagnostics_complete = False  # Never replace the original failure.
            raise
