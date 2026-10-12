"""Bounded native merge/run transport, with transaction-coupled checkpoints.

Native producers normalize each physical segment before it enters this pump.
Separate segments are *not* concatenated: bounded native multiway merge creates strictly
ordered logical streams. Content hashes identify files, while the ordinal catalog
preserves logical segment occurrences (including duplicate content).

Every mutating call requires the caller's output transaction. Persist returned
cursors in that SAME database transaction; discard returned/in-memory state after
rollback. Files are durable before references/dequeue commit. This module never
commits, deletes a run file, compares scientific records, or publishes a Store.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import sqlite3
import time
from typing import Any, Callable, Mapping

from .json_support import canonical_json_bytes
from .retained_rebuild_contract import RebuildContractError
from .retained_rebuild_runs import RunFiles, _LENGTHS, register_run

PUMP_DDL = (
    "CREATE TABLE rhx_rebuild_pump_segments(scope BLOB NOT NULL, stream BLOB NOT NULL, "
    "ordinal INTEGER NOT NULL, run_id TEXT NOT NULL, "
    "PRIMARY KEY(scope,stream,ordinal)) WITHOUT ROWID"
)
_REF_COLUMNS = "run_id,byte_length,record_count,first_key,last_key,consumed_bytes,consumed_records"
_REF_KEYS = tuple(_REF_COLUMNS.split(","))
_OUTPUT = b"O/"
# Native bulk_assembly's physical queue envelope, not a scientific admission
# limit. In particular canonical target identities can exceed 256 KiB.
_MAX_WORK_KEY, _MAX_WORK_VALUE = 2_000_256, 8 * 1024 * 1024
# Working-set bound for fixed-size (ordinal, run_id) reference lookups, not a
# per-transaction or scientific row ceiling. A call may consume many pages.
_COLLECTION_PAGE_ROWS = 256


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RebuildContractError(message)


def _bytes(value: Any, label: str, *, maximum: int = 128) -> bytes:
    _require(type(value) is bytes and 0 < len(value) <= maximum, "invalid " + label)
    return value


def _upper(prefix: bytes) -> bytes:
    raw = bytearray(prefix)
    while raw and raw[-1] == 255:
        raw.pop()
    _require(bool(raw), "stream prefix lacks finite upper bound")
    raw[-1] += 1
    return bytes(raw)


def _positive(value: Any) -> int:
    _require(type(value) is int and value > 0, "pump budget must be a positive integer")
    return value


def _copy(value: Mapping[str, Any]) -> dict[str, Any]:
    # Private constant-size control state only, never source record payloads.
    return json.loads(canonical_json_bytes(value))


@contextmanager
def _checked_records(records):
    """Always close/verify a partial read without masking a consumer failure."""
    try:
        yield records
    except BaseException:
        try:
            records.close()
        except BaseException:
            pass  # The primary failed unit cannot commit either way.
        raise
    else:
        records.close()  # A verification failure rejects an otherwise good unit.


@dataclass(frozen=True)
class PumpStep:
    cursor: dict[str, Any]
    progressed: bool
    complete: bool
    required_bytes: int = 0
    records: int = 0
    # Framed transport extents, not filesystem verification/read amplification.
    # bytes remains the aggregate for callers which do not need direction.
    bytes: int = 0
    read_bytes: int = 0
    written_bytes: int = 0


class RunPump:
    def __init__(self, connection: sqlite3.Connection, files: RunFiles, native: Any, *,
                 frozen: Any = None, source_files: RunFiles | None = None,
                 merge_fan_in: int, max_cursor_bytes: int) -> None:
        _require(native.connection is connection, "pump and native connection differ")
        self.connection, self.files, self.native = connection, files, native
        self.frozen, self.source_files = frozen, source_files
        _require(type(merge_fan_in) is int and merge_fan_in >= 2
                 and type(max_cursor_bytes) is int and max_cursor_bytes > 0, "invalid assigned merge envelope")
        self.merge_fan_in, self.max_cursor_bytes = merge_fan_in, max_cursor_bytes
        if frozen is not None:
            from .retained_rebuild_extraction import FrozenExtraction
            _require(type(frozen) is FrozenExtraction and source_files is not None,
                     "prepared input requires its frozen extraction owner")
            frozen.validate_open()
            self._prepared = frozen.prepared_stream(source_files)
        else:
            _require(source_files is None, "source files lack frozen extraction binding")
            self._prepared = None

    def invalidate_residency(self) -> None:
        self.files.invalidate_residency()
        if self.source_files is not None and self.source_files is not self.files:
            self.source_files.invalidate_residency()

    def _transaction(self) -> None:
        _require(self.connection.in_transaction, "pump requires caller output/checkpoint transaction")

    def install(self) -> None:
        """Create once with the fresh native construction schema; never reset."""
        self._transaction()
        self.connection.execute(PUMP_DDL)

    def prepared_source(self) -> dict[str, str]:
        _require(self.frozen is not None, "prepared source owner is absent")
        self.frozen.validate_open()
        binding = self.frozen.prepared_stream(self.source_files)
        _require(binding == self._prepared, "prepared stream binding changed")
        return {"kind": "prepared", "scope": binding["scope"].hex(), "stream": binding["stream"].hex()}

    def prepared_grams_source(self, source_id: int, field: int) -> dict[str, Any]:
        _require(self.frozen is not None and type(source_id) is int and 0 < source_id < 1 << 63
                 and type(field) is int and field in (0, 1, 2, 3), "invalid prepared gram field")
        lane = self.frozen.prepared_grams_stream(self.source_files)
        row = self.frozen.connection.execute(
            "SELECT gram_runs,gram_records FROM rebuild_prepare_field WHERE source_id=? AND field=?",
            (source_id, field)).fetchone()
        _require(row is not None, "prepared gram field is absent")
        return {"kind": "prepared_grams", "scope": lane["scope"].hex(), "stream": lane["stream"].hex(),
                "source_id": source_id, "field": field}

    def native_source(self, scope: bytes, stream: bytes) -> dict[str, str]:
        source = {"kind": "native", "scope": _bytes(scope, "source scope").hex(),
                  "stream": _bytes(stream, "source stream", maximum=_MAX_WORK_KEY).hex()}
        self._source_closed(source)
        return source

    def _source_closed(self, source: Mapping[str, Any]) -> None:
        if source.get("kind") == "prepared_grams":
            _require(source == self.prepared_grams_source(source["source_id"], source["field"]),
                     "prepared gram source identity differs")
            return
        _require(set(source) == {"kind", "scope", "stream"}, "invalid pump source")
        scope, stream = bytes.fromhex(source["scope"]), bytes.fromhex(source["stream"])
        _bytes(scope, "source scope")
        _bytes(stream, "source stream", maximum=_MAX_WORK_KEY)
        if source["kind"] == "prepared":
            _require(source == self.prepared_source(), "prepared source identity differs")
        else:
            _require(source["kind"] == "native", "unknown pump source kind")
            row = self.connection.execute(
                "SELECT output_closed FROM rhx_bulk_streams WHERE scope=? AND stream=?", (scope, stream)).fetchone()
            _require(row is not None and row[0] == 1, "native producer is not closed")
            _require(self.connection.execute(
                "SELECT 1 FROM rhx_bulk_output WHERE scope=? AND stream=? LIMIT 1", (scope, stream)).fetchone() is None,
                "closed producer still has undrained output")
            _require(self.connection.execute(
                "SELECT 1 FROM rhx_bulk_packed_output WHERE scope=? AND stream=? LIMIT 1", (scope, stream)).fetchone() is None,
                "closed producer still has packed output")

    def _next_ordinal(self, scope: bytes, stream: bytes) -> int:
        row = self.connection.execute(
            "SELECT ordinal FROM rhx_rebuild_pump_segments WHERE scope=? AND stream=? ORDER BY ordinal DESC LIMIT 1",
            (scope, stream)).fetchone()
        return 0 if row is None else row[0] + 1

    def _append(self, scope: bytes, stream: bytes, reference: Mapping[str, Any]) -> None:
        register_run(self.connection, scope=scope, stream=stream, reference=reference)
        self.connection.execute("INSERT INTO rhx_rebuild_pump_segments VALUES(?,?,?,?)",
                                (scope, stream, self._next_ordinal(scope, stream), reference["run_id"]))

    def drain(self, scope: bytes, *, catalog_scope: bytes | None = None,
              max_bytes: int, max_rows: int) -> Mapping[str, int]:
        """Publish a bounded queue prefix and preserve each segment occurrence.

        ``catalog_scope`` routes an already-normalized batch back to its suspended
        producer. Its output stream is unchanged. The construction owner must
        drain every normalizer before resuming that producer; a native closure
        marker alone does not authorize skipping outstanding normalized output.
        """
        self._transaction()
        _bytes(scope, "output scope")
        destination = scope if catalog_scope is None else _bytes(catalog_scope, "catalog scope")
        limit = min(_positive(max_bytes), self.files.max_segment_bytes)
        _positive(max_rows)
        packed = self.connection.execute(
            "SELECT seq,stream,sha256,byte_count,record_count,first_key,last_key FROM rhx_bulk_packed_output "
            "WHERE scope=? ORDER BY seq LIMIT 1", (scope,)).fetchone()
        if packed is not None:
            if packed[3] > limit:
                return {"records": 0, "bytes": 0, "segments": 0, "required_bytes": packed[3]}
            raw = self.connection.execute("SELECT body FROM rhx_bulk_packed_output WHERE seq=? AND scope=?",
                                          (packed[0], scope)).fetchone()[0]
            reference = dict(zip(_REF_KEYS[:5], packed[2:]))
            reference = self.files.publish_packed(raw, reference=reference)
            self._append(destination, packed[1], reference)
            self.connection.execute("DELETE FROM rhx_bulk_packed_output WHERE seq=? AND scope=?", (packed[0], scope))
            return {"records": 1, "bytes": packed[3], "segments": 1, "required_bytes": 0}
        descriptors = self.connection.execute(
            "SELECT seq,length(key),length(value) FROM rhx_bulk_output WHERE scope=? ORDER BY seq LIMIT ?",
            (scope, _positive(max_rows))).fetchall()
        selected, extent = [], 0
        for sequence, key_size, value_size in descriptors:
            size = _LENGTHS.size + key_size + value_size
            if size > limit - extent:
                break
            selected.append(sequence)
            extent += size
        if not selected:
            return {"records": 0, "bytes": 0, "segments": 0,
                    "required_bytes": (_LENGTHS.size + descriptors[0][1] + descriptors[0][2]) if descriptors else 0}
        rows = self.connection.execute(
            "SELECT seq,stream,key,value FROM rhx_bulk_output WHERE scope=? AND seq<=? ORDER BY seq",
            (scope, selected[-1])).fetchall()
        _require([row[0] for row in rows] == selected, "native output changed during drain")
        groups: dict[bytes, list[tuple[bytes, bytes]]] = {}
        for _, stream, key, value in rows:
            groups.setdefault(stream, []).append((key, value))
        for stream, records in groups.items():
            # Native emit order is retained, never reordered/compared as science.
            # RunFiles checks the native-defined binary transport order.
            reference = self.files.publish(records)
            self._append(destination, stream, reference)
        self.connection.execute("DELETE FROM rhx_bulk_output WHERE scope=? AND seq<=?", (scope, selected[-1]))
        return {"records": len(rows), "bytes": extent, "segments": len(groups), "required_bytes": 0}

    def collect_step(self, cursor: Mapping[str, Any] | None, *, source_scope: bytes,
                     source_stream: bytes, destination_scope: bytes, destination_stream: bytes,
                     max_rows: int, should_stop: Callable[[], bool] = lambda: False) -> PumpStep:
        """Append bounded immutable references, including repeated occurrences.

        The source must already be closed and drained. The destination remains
        open until the construction owner has enumerated *all* its producers and
        calls close_collection. This operation copies no payload and does not
        turn independently sorted segments into an ordered logical stream.
        The caller's shared deadline/stop callback limits admission between
        references. Its returned prefix and the reference writes must commit in
        the same caller transaction; stopping admission never establishes EOF.
        """
        self._transaction()
        source = self.native_source(source_scope, source_stream)
        _bytes(destination_scope, "collection scope")
        _bytes(destination_stream, "collection stream", maximum=_MAX_WORK_KEY)
        _require((source_scope, source_stream) != (destination_scope, destination_stream),
                 "collection cannot append to itself")
        identity = hashlib.sha256(canonical_json_bytes([source, destination_scope.hex(), destination_stream.hex()])).hexdigest()
        initial = {"identity": identity, "next_source": 0,
                   "next_destination": self._next_ordinal(destination_scope, destination_stream),
                   "total_segments": self._next_ordinal(source_scope, source_stream), "done": False}
        state = initial if cursor is None else _copy(cursor)
        _require(set(state) == set(initial) and state["identity"] == identity and type(state["done"]) is bool
                 and state["total_segments"] == initial["total_segments"]
                 and all(type(state[key]) is int and state[key] >= 0 for key in ("next_source", "next_destination")),
                 "incompatible collection cursor")
        if state["done"]:
            return PumpStep(state, False, True)
        closed = self.connection.execute("SELECT output_closed FROM rhx_bulk_streams WHERE scope=? AND stream=?",
                                         (destination_scope, destination_stream)).fetchone()
        _require(closed is None or closed[0] == 0, "collection destination is closed")
        _require(self._next_ordinal(destination_scope, destination_stream) == state["next_destination"],
                 "collection destination changed outside its checkpoint")
        limit, collected = _positive(max_rows), 0
        while collected < limit and not should_stop():
            # Do not materialize the high outer safety-count ceiling before
            # checking time. Each indexed page contains only fixed-size run
            # identities; even an early stop retains at most this small page.
            rows = self.connection.execute(
                "SELECT ordinal,run_id FROM rhx_rebuild_pump_segments WHERE scope=? AND stream=? AND ordinal>=? "
                "ORDER BY ordinal LIMIT ?", (source_scope, source_stream, state["next_source"],
                                            min(limit - collected, _COLLECTION_PAGE_ROWS))).fetchall()
            if not rows:
                _require(state["next_source"] == self._next_ordinal(source_scope, source_stream),
                         "collection source extent changed")
                state["done"] = True
                break
            for ordinal, run_id in rows:
                if should_stop():
                    return PumpStep(state, bool(collected), False, records=collected)
                _require(ordinal == state["next_source"], "collection source has an ordinal gap")
                reference, _ = self._reference("native", source_scope, source_stream, run_id)
                self._append(destination_scope, destination_stream, reference)
                state["next_source"] += 1
                state["next_destination"] += 1
                collected += 1
        return PumpStep(state, bool(collected) or state["done"], state["done"], records=collected)

    def close_collection(self, scope: bytes, stream: bytes) -> None:
        """Close the aggregate only after caller's durable producer enumeration.

        This is a construction action, not a caller assertion of source custody.
        It shares the transaction which advances that enumeration to completion.
        Sources were independently checked by collect_step before references were
        appended; all native producer/normalizer closure remains caller-owned.
        """
        self._transaction()
        _bytes(scope, "collection scope")
        _bytes(stream, "collection stream", maximum=_MAX_WORK_KEY)
        _require(self.connection.execute("SELECT 1 FROM rhx_bulk_output WHERE scope=? AND stream=? LIMIT 1",
                                         (scope, stream)).fetchone() is None, "collection has undrained output")
        _require(self.connection.execute("SELECT 1 FROM rhx_bulk_packed_output WHERE scope=? AND stream=? LIMIT 1",
                                         (scope, stream)).fetchone() is None, "collection has packed output")
        self.connection.execute(
            "INSERT INTO rhx_bulk_streams(scope,stream,output_closed) VALUES(?,?,1) "
            "ON CONFLICT(scope,stream) DO UPDATE SET output_closed=1", (scope, stream))

    def _reference(self, origin: str, scope: bytes, stream: bytes, run_id: str) -> tuple[dict[str, Any], RunFiles]:
        if origin == "prepared":
            _require(self.frozen is not None, "frozen prepared catalog is absent")
            self.frozen.validate_open()
            catalog, files = self.frozen.connection, self.source_files
        else:
            _require(origin == "native", "invalid run origin")
            catalog, files = self.connection, self.files
        row = catalog.execute(f"SELECT {_REF_COLUMNS} FROM rhx_rebuild_runs WHERE scope=? AND stream=? AND run_id=?",
                              (scope, stream, run_id)).fetchone()
        _require(row is not None, "declared immutable run is absent")
        reference = dict(zip(_REF_KEYS, row))
        if origin == "prepared":
            _require(reference["consumed_bytes"] == reference["consumed_records"] == 0,
                     "frozen source consumption cursor changed")
        return reference, files

    def _segment(self, sequence: Mapping[str, Any], ordinal: int) -> tuple[dict[str, Any] | None, RunFiles, bool]:
        kind = sequence["kind"]
        if kind == "empty":
            return None, self.files, True
        scope, stream = bytes.fromhex(sequence["scope"]), bytes.fromhex(sequence["stream"])
        if kind == "prepared_field":
            _require(self.prepared_source() == {"kind": "prepared", "scope": sequence["scope"], "stream": sequence["stream"]},
                     "prepared field belongs to another frozen source")
            row = self.frozen.connection.execute(
                "SELECT next_segment FROM rebuild_prepare_field WHERE source_id=? AND field=?",
                (sequence["source_id"], sequence["field"])).fetchone()
            _require(row is not None and 0 <= ordinal <= row[0], "prepared field extent differs")
            if ordinal == row[0]:
                return None, self.source_files, True
            found = self.frozen.connection.execute(
                "SELECT run_id FROM rebuild_prepare_output WHERE source_id=? AND field=? AND segment=?",
                (sequence["source_id"], sequence["field"], ordinal)).fetchone()
            _require(found is not None, "prepared field segment is missing")
            reference, files = self._reference("prepared", scope, stream, found[0])
            return reference, files, False
        if kind == "single":
            if ordinal:
                return None, self.files, True
            reference, files = self._reference(sequence["origin"], scope, stream, sequence["run_id"])
            return reference, files, False
        _require(kind == "chain", "unknown logical run sequence")
        row = self.connection.execute(
            "SELECT run_id FROM rhx_rebuild_pump_segments WHERE scope=? AND stream=? AND ordinal=?",
            (scope, stream, ordinal)).fetchone()
        if row is not None:
            reference, files = self._reference("native", scope, stream, row[0])
            return reference, files, False
        _require(ordinal == self._next_ordinal(scope, stream), "logical run sequence has an ordinal gap")
        closed = self.connection.execute(
            "SELECT output_closed FROM rhx_bulk_streams WHERE scope=? AND stream=?", (scope, stream)).fetchone()
        pending = self.connection.execute(
            "SELECT 1 FROM rhx_bulk_output WHERE scope=? AND stream=? LIMIT 1", (scope, stream)).fetchone()
        packed = self.connection.execute(
            "SELECT 1 FROM rhx_bulk_packed_output WHERE scope=? AND stream=? LIMIT 1", (scope, stream)).fetchone()
        return None, self.files, closed is not None and closed[0] == 1 and pending is None and packed is None

    def feed(self, sequence: Mapping[str, Any], cursor: Mapping[str, Any] | None, *,
             scope: bytes, prefix: bytes, max_bytes: int, max_rows: int,
             should_stop: Callable[[], bool]) -> PumpStep:
        """Refill only an empty native input queue; absence is never guessed EOF."""
        return self._feed_packed(sequence, cursor, scope=scope, prefix=prefix,
                                 max_bytes=max_bytes, max_rows=max_rows, should_stop=should_stop)

    def _feed_packed(self, sequence, cursor, *, scope, prefix, max_bytes, max_rows, should_stop):
        self._transaction()
        _bytes(scope, "consumer scope")
        _bytes(prefix, "input prefix", maximum=_MAX_WORK_KEY)
        _positive(max_bytes)
        _positive(max_rows)
        identity = hashlib.sha256(canonical_json_bytes(sequence) + scope + b"\0" + prefix).hexdigest()
        initial = {"identity": identity, "ordinal": 0, "done": False, "completed_records": 0, "completed_bytes": 0}
        state = initial if cursor is None else _copy(cursor)
        _require(set(state) == set(initial) and state["identity"] == identity
                 and all(type(state[name]) is int and state[name] >= 0 for name in ("ordinal", "completed_records", "completed_bytes"))
                 and type(state["done"]) is bool, "incompatible packed feed cursor")
        saved = self.connection.execute(
            "SELECT next_ordinal,total_records,closed FROM rhx_bulk_packed_state WHERE scope=? AND stream=?", (scope, prefix)).fetchone()
        if saved is not None:
            _require(tuple(saved) == (state["ordinal"], state["completed_records"], int(state["done"])),
                     "packed admission and Core cursor disagree")
        else:
            _require(state["ordinal"] == state["completed_records"] == 0 and not state["done"],
                     "packed cursor lost native transport state")
        if state["done"] or should_stop():
            return PumpStep(state, False, state["done"])
        if self.connection.execute("SELECT 1 FROM rhx_bulk_packed_input WHERE scope=? AND stream=? LIMIT 1",
                                   (scope, prefix)).fetchone() is not None:
            return PumpStep(state, False, False)
        reference, files, ended = self._segment(sequence, state["ordinal"])
        if reference is None:
            if not ended:
                return PumpStep(state, False, False)
            self.native.packed({"action": "close", "scope": list(scope), "stream": list(prefix),
                                "ordinal": state["ordinal"], "records": state["completed_records"]}, b"")
            state["done"] = True
            return PumpStep(state, True, True)
        size = reference["byte_length"]
        if size > max_bytes:
            return PumpStep(state, False, False, required_bytes=size)
        with files.resident(reference, connection=self.connection) as resident:
            self.native.packed({"action": "admit", "scope": list(scope), "stream": list(prefix),
                "ordinal": state["ordinal"], "sha256": reference["run_id"], "records": reference["record_count"],
                "first_key": list(reference["first_key"]), "last_key": list(reference["last_key"])}, resident.body)
        state["ordinal"] += 1
        state["completed_records"] += reference["record_count"]
        state["completed_bytes"] += size
        return PumpStep(state, True, False, records=1, bytes=size, read_bytes=size)

    def feed_prepared_field(self, cursor: Mapping[str, Any] | None, *, source_id: int,
                            field: int, scope: bytes, max_bytes: int, max_rows: int,
                            should_stop: Callable[[], bool]) -> PumpStep:
        """Feed exact indexed frozen field frames; close only that field prefix.

        FrozenExtraction has already verified contiguous segments and final
        native frame closure. Keys retain source/field/segment bytes unchanged;
        no scientific frame is decoded or compared by this transport.
        """
        _require(type(source_id) is int and 0 < source_id < 1 << 63
                 and type(field) is int and field in (0, 1, 2, 3), "invalid prepared field identity")
        source = self.prepared_source()
        sequence = {**source, "kind": "prepared_field", "source_id": source_id, "field": field}
        prefix = b"prepared/" + source_id.to_bytes(8, "big") + field.to_bytes(4, "big")
        return self._feed(sequence, cursor, scope=scope, prefix=prefix, record_prefix=b"prepared/",
                          max_bytes=max_bytes, max_rows=max_rows, should_stop=should_stop)

    def _feed(self, sequence: Mapping[str, Any], cursor: Mapping[str, Any] | None, *,
              scope: bytes, prefix: bytes, record_prefix: bytes, max_bytes: int, max_rows: int,
              should_stop: Callable[[], bool]) -> PumpStep:
        self._transaction()
        _bytes(scope, "consumer scope")
        _bytes(prefix, "input prefix", maximum=_MAX_WORK_KEY)
        _positive(max_bytes)
        _positive(max_rows)
        identity = hashlib.sha256(canonical_json_bytes(sequence) + scope + b"\0" + prefix).hexdigest()
        initial = {"identity": identity, "ordinal": 0, "done": False, "completed_records": 0, "completed_bytes": 0}
        state = initial if cursor is None else _copy(cursor)
        _require(set(state) == set(initial) and state["identity"] == identity
                 and all(type(state[key]) is int and state[key] >= 0
                         for key in ("ordinal", "completed_records", "completed_bytes")) and type(state["done"]) is bool,
                 "incompatible feed cursor")
        marker = self.connection.execute(
            "SELECT input_closed FROM rhx_bulk_streams WHERE scope=? AND stream=?", (scope, prefix)).fetchone()
        if state["done"]:
            _require(marker is not None and marker[0] == 1, "completed feed lost its durable EOF marker")
            return PumpStep(state, False, True)
        if should_stop():
            return PumpStep(state, False, False)
        _require(marker is None or marker[0] == 0, "input EOF precedes its durable feed cursor")
        if self.connection.execute("SELECT 1 FROM rhx_bulk_work WHERE scope=? AND key>=? AND key<? LIMIT 1",
                                   (scope, prefix, _upper(prefix))).fetchone() is not None:
            return PumpStep(state, False, False)
        reference, files, ended = self._segment(sequence, state["ordinal"])
        if reference is None:
            if ended:
                self.connection.execute(
                    "INSERT INTO rhx_bulk_streams(scope,stream,input_closed) VALUES(?,?,1) "
                    "ON CONFLICT(scope,stream) DO UPDATE SET input_closed=1", (scope, prefix))
                state["done"] = True
                return PumpStep(state, True, True)
            return PumpStep(state, False, False)
        # Each occurrence owns its own target cursor, even when file hashes are
        # equal. This mirrors only the selected source reference, not a level.
        receipt_stream = b"feed/" + hashlib.sha256(prefix).digest() + state["ordinal"].to_bytes(8, "big")
        register_run(self.connection, scope=scope, stream=receipt_stream, reference=reference)
        saved = self.connection.execute(
            "SELECT consumed_bytes,consumed_records FROM rhx_rebuild_runs WHERE scope=? AND stream=? AND run_id=?",
            (scope, receipt_stream, reference["run_id"])).fetchone()
        offset, count = saved
        _require(0 <= offset <= reference["byte_length"] and 0 <= count <= reference["record_count"],
                 "run consumption exceeds its immutable extent")
        if offset == reference["byte_length"]:
            _require(count == reference["record_count"], "run byte and record completion differ")
            state["ordinal"] += 1
            return PumpStep(state, True, False)
        before, inserted = offset, 0
        # Closing the generator is important: RunFiles validates its held file
        # identity in the context-manager exit even when our row budget stops it.
        with _checked_records(files.records(reference, offset=offset, max_bytes=max_bytes)) as records:
            for key, value, successor in records:
                if should_stop():
                    break
                _require(len(record_prefix) + len(key) <= _MAX_WORK_KEY and len(value) <= _MAX_WORK_VALUE,
                         "record exceeds the native physical transport envelope")
                _require((record_prefix + key).startswith(prefix), "record falls outside the selected input stream")
                self.connection.execute("INSERT INTO rhx_bulk_work(scope,key,value) VALUES(?,?,?)",
                                        (scope, record_prefix + key, value))
                offset, count = successor, count + 1
                inserted += 1
                if inserted >= max_rows:
                    break
        _require(count <= reference["record_count"], "run contains more records than its reference")
        if inserted:
            self.connection.execute(
                "UPDATE rhx_rebuild_runs SET consumed_bytes=?,consumed_records=? WHERE scope=? AND stream=? AND run_id=?",
                (offset, count, scope, receipt_stream, reference["run_id"]))
            state["completed_records"] += inserted
            state["completed_bytes"] += offset - before
            if offset == reference["byte_length"]:
                _require(count == reference["record_count"], "run byte and record completion differ")
                state["ordinal"] += 1
            return PumpStep(state, True, False, records=inserted, bytes=offset - before,
                            read_bytes=offset - before)
        if should_stop():
            return PumpStep(state, False, False)
        # records() returning nothing with bytes left means insufficient budget,
        # not EOF. Inspect only the fixed transport header, not semantic values.
        required = files.next_record_extent(reference, offset)
        return PumpStep(state, False, False, required_bytes=required)

    @staticmethod
    def _scope(identity: str, level: int, group: int) -> bytes:
        return b"merge/" + hashlib.sha256(bytes.fromhex(identity) + level.to_bytes(8, "big") + group.to_bytes(8, "big")).digest()

    def _sequence_record_count(self, sequence: Mapping[str, Any], binding: bytes) -> int:
        if sequence["kind"] == "empty":
            return 0
        scope, stream = bytes.fromhex(sequence["scope"]), bytes.fromhex(sequence["stream"])
        if sequence["kind"] == "single":
            reference, _ = self._reference(sequence["origin"], scope, stream, sequence["run_id"])
            return reference["record_count"]
        _require(sequence["kind"] == "chain" and stream == _OUTPUT, "group input is not a completed native merge")
        self._source_closed({"kind": "native", "scope": scope.hex(), "stream": stream.hex()})
        summary = self.native.construct({"action": "inspect", "scope": list(scope), "binding": list(binding)})
        _require(summary["kind"] == "merge_many" and summary["complete"] is True,
                 "previous native merge is not complete")
        return summary["rows_written"]

    def _initial_group(self, state: dict[str, Any]) -> list[dict[str, str]]:
        source = state["source"]
        scope, stream = bytes.fromhex(source["scope"]), bytes.fromhex(source["stream"])
        if source["kind"] == "prepared_grams":
            rows = self.frozen.connection.execute(
                "SELECT segment,gram_run_id FROM rebuild_prepare_output INDEXED BY rebuild_prepare_output_grams "
                "WHERE source_id=? AND field=? AND segment>? "
                "AND gram_run_id IS NOT NULL ORDER BY segment LIMIT ?",
                (source["source_id"], source["field"], -1 if state["after"] is None else state["after"], state["fan_in"])).fetchall()
            _require(len(rows) == min(state["fan_in"], max(0, state["input_groups"] - state["fan_in"] * state["group"])),
                     "prepared gram catalog differs from frozen extent")
            if rows:
                state["after"] = rows[-1][0]
            return [{"kind": "single", "origin": "prepared", "scope": source["scope"],
                     "stream": source["stream"], "run_id": row[1]} for row in rows]
        if source["kind"] == "prepared":
            rows = self.frozen.connection.execute(
                "SELECT run_id FROM rhx_rebuild_runs WHERE scope=? AND stream=? AND run_id>? ORDER BY run_id LIMIT ?",
                (scope, stream, state["after"] or "", state["fan_in"])).fetchall()
            _require(len(rows) == min(state["fan_in"], max(0, state["input_groups"] - state["fan_in"] * state["group"])),
                     "prepared merge catalog differs from frozen extent")
            if rows:
                state["after"] = rows[-1][0]
            return [{"kind": "single", "origin": "prepared", "scope": source["scope"],
                     "stream": source["stream"], "run_id": row[0]} for row in rows]
        rows = self.connection.execute(
            "SELECT ordinal,run_id FROM rhx_rebuild_pump_segments WHERE scope=? AND stream=? AND ordinal>? ORDER BY ordinal LIMIT ?",
            (scope, stream, -1 if state["after"] is None else state["after"], state["fan_in"])).fetchall()
        expected = 0 if state["after"] is None else state["after"] + 1
        _require(all(row[0] == expected + index for index, row in enumerate(rows)),
                 "merge source has an ordinal gap")
        if not rows:
            _require(expected == state["input_groups"], "merge source extent changed")
        if rows:
            state["after"] = rows[-1][0]
        return [{"kind": "single", "origin": "native", "scope": source["scope"],
                 "stream": source["stream"], "run_id": row[1]} for row in rows]

    def merge_step(self, cursor: Mapping[str, Any] | None, *, source: Mapping[str, Any],
                   binding: bytes, pump_id: bytes, duplicate_policy: str, max_bytes: int,
                   max_rows: int, max_millis: int, should_stop: Callable[[], bool],
                   max_output_bytes: int | None = None,
                   deadline_monotonic: float | None = None) -> PumpStep:
        """One bounded action of a native grouped fan-in reduction.

        ``cursor['result']`` is an ordered chain only after complete=True. The
        main construction driver feeds that chain into an ordinary/native stage.
        Pending source queues or open producer catalogs cannot define this input.
        """
        self._transaction()
        _require(type(binding) is bytes and len(binding) == 32, "invalid native merge binding")
        _bytes(pump_id, "pump identity")
        _require(duplicate_policy in ("Reject", "RequireIdentical"), "unknown native duplicate policy")
        _positive(max_bytes)
        _positive(max_rows)
        output_limit = min(max_bytes, 64 * 1024 * 1024) if max_output_bytes is None else _positive(max_output_bytes)
        _require(min(max_bytes, 64 * 1024 * 1024) <= output_limit <= 64 * 1024 * 1024,
                 "invalid merge output envelope")
        _require(type(max_millis) is int and 0 < max_millis <= 5000, "invalid native step duration")
        self._source_closed(source)
        identity = hashlib.sha256(canonical_json_bytes([source, self.merge_fan_in, self.max_cursor_bytes])
                                  + binding + pump_id + duplicate_policy.encode()).hexdigest()
        if source["kind"] == "prepared_grams":
            source_groups = self.frozen.connection.execute(
                "SELECT gram_runs FROM rebuild_prepare_field WHERE source_id=? AND field=?",
                (source["source_id"], source["field"])).fetchone()[0]
        elif source["kind"] == "prepared":
            source_groups = self.frozen.validate_open()["work"]["prepared_chunks"]
        else:
            source_groups = self._next_ordinal(bytes.fromhex(source["scope"]), bytes.fromhex(source["stream"]))
        initial = {"version": 2, "identity": identity, "source": dict(source), "level": 0,
                   "group": 0, "input_groups": source_groups, "source_groups": source_groups,
                   "fan_in": self.merge_fan_in, "groups_total": (source_groups + self.merge_fan_in - 1) // self.merge_fan_in,
                   "after": None, "current": None, "done": False, "result": None,
                   "groups_completed": 0, "last_group_records": 0, "result_records": None}
        state = initial if cursor is None else _copy(cursor)
        _require(set(state) == set(initial) and state["version"] == 2 and state["identity"] == identity
                 and state["source"] == dict(source) and state["source_groups"] == source_groups
                 and state["fan_in"] == self.merge_fan_in and type(state["done"]) is bool, "incompatible merge pump cursor")
        for name in ("level", "group", "groups_completed", "input_groups", "last_group_records", "groups_total"):
            _require(type(state[name]) is int and 0 <= state[name] < (1 << 64), "invalid merge ordinal")
        if state["done"] or should_stop():
            return PumpStep(state, False, state["done"])
        current = state["current"]
        if current is None:
            if state["level"] == 0 and source_groups == 0:
                state.update(done=True, result={"kind": "empty"}, result_records=0)
                return PumpStep(state, True, True)
            if state["group"] == state["groups_total"]:
                if state["groups_total"] == 1:
                    state.update(done=True, result_records=state["last_group_records"],
                        result={"kind": "chain", "scope": self._scope(identity, state["level"], 0).hex(), "stream": _OUTPUT.hex()})
                else:
                    groups = state["groups_total"]
                    state.update(input_groups=groups, groups_total=(groups + state["fan_in"] - 1) // state["fan_in"],
                                 level=state["level"] + 1, group=0, after=None)
                return PumpStep(state, True, state["done"])
            original_after = state["after"]
            if state["level"] == 0:
                sequences = self._initial_group(state)
            else:
                count = state["input_groups"]
                _require(type(count) is int and count > 1, "invalid merge pass group count")
                sequences = [{"kind": "chain", "scope": self._scope(identity, state["level"] - 1, group).hex(),
                              "stream": _OUTPUT.hex()}
                             for group in range(state["fan_in"] * state["group"], min(state["fan_in"] * (state["group"] + 1), count))]
            _require(bool(sequences), "nonempty merge group disappeared")
            if state["level"] == 0 and source_groups == 1:
                sequence = sequences[0]
                reference, files = self._reference(sequence["origin"], bytes.fromhex(sequence["scope"]),
                                                   bytes.fromhex(sequence["stream"]), sequence["run_id"])
                if reference["byte_length"] > max_bytes:
                    state["after"] = original_after
                    return PumpStep(state, False, False, required_bytes=reference["byte_length"])
                with files.resident(reference, connection=self.connection) as resident:
                    files.inspect_resident(reference, resident, self.native.packed)
                state.update(done=True, result=sequence, result_records=reference["record_count"])
                return PumpStep(state, True, True, records=1, bytes=reference["byte_length"], read_bytes=reference["byte_length"])
            scope = self._scope(identity, state["level"], state["group"])
            total_records = sum(self._sequence_record_count(sequence, binding) for sequence in sequences)
            progress = self.native.construct({"action": "initialize", "scope": list(scope), "binding": list(binding),
                "initialization": {"kind": "merge_many", "input_prefixes": [list(self._input_prefix(index)) for index in range(len(sequences))],
                    "output_prefix": list(_OUTPUT), "duplicate_policy": duplicate_policy, "max_cursor_bytes": self.max_cursor_bytes}})
            state["current"] = {"scope": scope.hex(), "inputs": sequences,
                                "feed_cursors": [None] * len(sequences), "progress": _copy(progress),
                                "total_records": total_records}
            return PumpStep(state, True, False)
        _require(type(current) is dict and set(current) == {
                    "scope", "inputs", "feed_cursors", "progress", "total_records"}
                 and current["scope"] == self._scope(identity, state["level"], state["group"]).hex()
                 and 0 < len(current["inputs"]) == len(current["feed_cursors"]) <= self.merge_fan_in
                 and type(current["total_records"]) is int and current["total_records"] >= 0,
                 "incompatible current merge group")
        scope = bytes.fromhex(current["scope"])
        drained = self.drain(scope, max_bytes=max_bytes, max_rows=max_rows)
        if drained["records"] or drained["required_bytes"]:
            return PumpStep(state, bool(drained["records"]), False, drained["required_bytes"],
                            drained["records"], drained["bytes"], written_bytes=drained["bytes"])
        for index, sequence in enumerate(current["inputs"]):
            fed = self.feed(sequence, current["feed_cursors"][index], scope=scope, prefix=self._input_prefix(index),
                            max_bytes=max_bytes, max_rows=max_rows, should_stop=should_stop)
            current["feed_cursors"][index] = fed.cursor
            if fed.progressed or fed.required_bytes or should_stop():
                return PumpStep(state, fed.progressed, False, fed.required_bytes, fed.records, fed.bytes,
                                read_bytes=fed.read_bytes, written_bytes=fed.written_bytes)
        # Source/drain/feed work spends the caller's same transaction deadline.
        # Preserve its returned cursors when admission stops; an exception here
        # would prevent the caller from saving those valid prefixes.
        if should_stop():
            return PumpStep(state, False, False)
        if deadline_monotonic is not None:
            remaining = int((deadline_monotonic - time.monotonic()) * 1000)
            if remaining <= 0:
                return PumpStep(state, False, False)
            max_millis = min(max_millis, max(1, remaining // 2))
        report = self.native.construct({"action": "step", "scope": list(scope), "binding": list(binding),
            "budget": {"max_units": max_rows, "max_millis": max_millis,
                       "max_output_bytes": output_limit}})
        current["progress"] = _copy(report["state"])
        completed_group = False
        if report["state"]["complete"]:
            closed = self.connection.execute(
                "SELECT output_closed FROM rhx_bulk_streams WHERE scope=? AND stream=?", (scope, _OUTPUT)).fetchone()
            _require(closed is not None and closed[0] == 1, "native completed without output closure")
            if (self.connection.execute("SELECT 1 FROM rhx_bulk_output WHERE scope=? LIMIT 1", (scope,)).fetchone() is None
                    and self.connection.execute("SELECT 1 FROM rhx_bulk_packed_output WHERE scope=? LIMIT 1", (scope,)).fetchone() is None):
                state.update(group=state["group"] + 1, current=None,
                             groups_completed=state["groups_completed"] + 1,
                             last_group_records=report["state"]["rows_written"])
                completed_group = True
        return PumpStep(state, completed_group or report["step"]["units"] > 0, False,
                        records=report["step"]["units"])

    @staticmethod
    def _input_prefix(index: int) -> bytes:
        return b"I/" + index.to_bytes(8, "big") + b"/"

    def retire_step(self, scope: bytes, stream: bytes, *, max_rows: int) -> Mapping[str, int | bool]:
        """Retire only released construction metadata, never immutable files.

        The owning completed-stage lifecycle must first release all consumers.
        Retaining files/byte references preserves expensive build recovery. This
        operation supplies no authority to delete an artifact or live frontier.
        """
        self._transaction()
        _bytes(scope, "retired scope")
        _bytes(stream, "retired stream", maximum=_MAX_WORK_KEY)
        _require(self.connection.execute(
            "SELECT 1 FROM rhx_bulk_output WHERE scope=? AND stream=? LIMIT 1", (scope, stream)).fetchone() is None,
            "cannot retire undrained segment metadata")
        _require(self.connection.execute(
            "SELECT 1 FROM rhx_bulk_packed_output WHERE scope=? AND stream=? LIMIT 1", (scope, stream)).fetchone() is None,
            "cannot retire undrained packed metadata")
        rows = self.connection.execute(
            "SELECT ordinal FROM rhx_rebuild_pump_segments WHERE scope=? AND stream=? ORDER BY ordinal LIMIT ?",
            (scope, stream, _positive(max_rows))).fetchall()
        self.connection.executemany("DELETE FROM rhx_rebuild_pump_segments WHERE scope=? AND stream=? AND ordinal=?",
                                    ((scope, stream, row[0]) for row in rows))
        remaining = self.connection.execute(
            "SELECT 1 FROM rhx_rebuild_pump_segments WHERE scope=? AND stream=? LIMIT 1", (scope, stream)).fetchone()
        return {"removed": len(rows), "complete": remaining is None}

    def drop_empty_catalog(self) -> None:
        self._transaction()
        _require(self.connection.execute("SELECT 1 FROM rhx_rebuild_pump_segments LIMIT 1").fetchone() is None,
                 "pump catalog still retains segment consumers")
        self.connection.execute("DROP TABLE rhx_rebuild_pump_segments")
