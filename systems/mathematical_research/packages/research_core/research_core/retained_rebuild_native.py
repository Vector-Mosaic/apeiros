"""Bounded typed bulk transport; scientific authentication stays in Core.

The binary grammar is owned by native_index_engine/src/bulk_frame.rs.  This
adapter neither sends JSON source contents nor materializes complete fields.
Returned frames remain useful immutable blocks; a caller commits their durable
references and the successor lexical cursor together, never on submit.
"""

from __future__ import annotations

import hashlib
import sqlite3
import struct
from dataclasses import dataclass
from typing import Any, Iterator, Mapping

from .json_support import canonical_json_bytes, loads_strict_json_object
from .retained_rebuild_contract import RebuildContractError

MAGIC = b"RHXPRP02"
VERSION = 2
HEADER = struct.Struct("<8sHHI32s32sQQ")
HEADER_BYTES = 128
FIELD_CHUNK = 1
PREPARED_CHUNK = 2
FIELD_BEGIN = 3
BATCH_STATE = 4
UNIT_ERROR = 5
PREPARED_TEXT = 6
# sqlite_shim.c caps the sum of SHA checkpoint and chunk BLOB arguments.
_SHA256_ARGUMENT_BYTES = 64 * 1024 * 1024
_SHA256_STATE_BYTES = 192


def configured_profile_digest(connection, format_id: str) -> str:
    """Resolve physical identity only; this is not ordinary Store admission.

    Retained provenance and graph receipts select their own exact format. A
    successor's current default must not reinterpret an original legacy record.
    """
    from .native_store import bridge_for

    return configured_bridge_profile_digest(bridge_for(connection), format_id)


def configured_bridge_profile_digest(bridge, format_id: str) -> str:
    """Metadata-only dispatch shared by retained target and isolated graph readers."""
    from .native_store import LEGACY_FORMAT_ID, PREDECESSOR_FORMAT_ID, POSTING_SEGMENT_FORMAT_ID

    if format_id == bridge.format_id and format_id in (LEGACY_FORMAT_ID, PREDECESSOR_FORMAT_ID, POSTING_SEGMENT_FORMAT_ID):
        return bridge.profile_digest
    if format_id == LEGACY_FORMAT_ID and bridge.format_id in (PREDECESSOR_FORMAT_ID, POSTING_SEGMENT_FORMAT_ID):
        return bridge.legacy_profile_digest
    if format_id == PREDECESSOR_FORMAT_ID and bridge.format_id == POSTING_SEGMENT_FORMAT_ID:
        return bridge.predecessor_profile_digest
    raise RebuildContractError("retained format differs from configured native profiles")


def _physical_integer(value: Any, bits: int) -> int:
    if type(value) is not int or not 0 <= value < (1 << bits):
        raise RebuildContractError("invalid physical bulk ordinal")
    return value


@dataclass(frozen=True)
class FoldCursor:
    raw_bytes: int = 0
    folded_scalars: int = 0
    tail: str = ""
    pending: bytes = b""
    finished: bool = False

    def validate(self) -> None:
        _physical_integer(self.raw_bytes, 64)
        _physical_integer(self.folded_scalars, 64)
        if (len(self.tail) != min(2, self.folded_scalars) or len(self.pending) > 3
                or self.raw_bytes < len(self.pending) or type(self.finished) is not bool
                or any(0xD800 <= ord(char) <= 0xDFFF for char in self.tail)):
            raise RebuildContractError("invalid lexical continuation")
        if self.pending:
            try:
                self.pending.decode("utf-8")
            except UnicodeDecodeError as error:
                if error.start != 0 or error.reason != "unexpected end of data" or self.finished:
                    raise RebuildContractError("invalid UTF-8 continuation") from error
            else:
                raise RebuildContractError("complete scalar stored as pending input")

    def encode(self) -> bytes:
        self.validate()
        return (struct.pack("<QQB", self.raw_bytes, self.folded_scalars, len(self.tail))
                + b"".join(struct.pack("<I", ord(char)) for char in self.tail)
                + bytes((len(self.pending),)) + self.pending + bytes((int(self.finished),)))


class _Reader:
    def __init__(self, value: bytes | memoryview) -> None:
        self.value = memoryview(value)
        self.offset = 0

    def take(self, length: int) -> memoryview:
        if length < 0 or length > len(self.value) - self.offset:
            raise RebuildContractError("truncated native bulk record")
        result = self.value[self.offset:self.offset + length]
        self.offset += length
        return result

    def number(self, grammar: str) -> int:
        size = struct.calcsize(grammar)
        return struct.unpack(grammar, self.take(size))[0]

    def boolean(self) -> bool:
        value = self.number("<B")
        if value > 1:
            raise RebuildContractError("noncanonical bulk boolean")
        return bool(value)

    def blob(self) -> memoryview:
        return self.take(self.number("<Q"))

    def scalar(self) -> str:
        number = self.number("<I")
        if number > 0x10FFFF or 0xD800 <= number <= 0xDFFF:
            raise RebuildContractError("invalid bulk Unicode scalar")
        return chr(number)

    def cursor(self) -> FoldCursor:
        raw, folded, tails = self.number("<Q"), self.number("<Q"), self.number("<B")
        if tails > 2:
            raise RebuildContractError("oversized lexical suffix")
        tail = "".join(self.scalar() for _ in range(tails))
        pending_length = self.number("<B")
        if pending_length > 3:
            raise RebuildContractError("oversized UTF-8 suffix")
        cursor = FoldCursor(raw, folded, tail, bytes(self.take(pending_length)), self.boolean())
        cursor.validate()
        return cursor

    def finish(self) -> None:
        if self.offset != len(self.value):
            raise RebuildContractError("trailing native bulk record fields")


@dataclass(frozen=True)
class Frame:
    kind: int
    unit: int
    digest: bytes
    payload: memoryview
    raw: memoryview


@dataclass(frozen=True)
class PreparedText:
    frame: Frame
    request_digest: bytes
    source: int
    field: int
    segment: int
    cursor: FoldCursor
    folded_utf8: memoryview
    gram_count: int
    sorted_records: int
    gram_digest: bytes
    gram_bytes: int
    first_key: bytes
    last_key: bytes


@dataclass(frozen=True)
class Prepared:
    """An issued native sorted result; spans retain one immutable response."""
    frame: Frame
    text: PreparedText
    response_digest: bytes
    text_digest: bytes
    gram_run: memoryview

    @property
    def request_digest(self) -> bytes:
        return self.text.request_digest

    @property
    def source(self) -> int:
        return self.text.source

    @property
    def field(self) -> int:
        return self.text.field

    @property
    def segment(self) -> int:
        return self.text.segment

    @property
    def cursor(self) -> FoldCursor:
        return self.text.cursor

    @property
    def folded_utf8(self) -> memoryview:
        return self.text.folded_utf8

    @property
    def gram_count(self) -> int:
        return self.text.gram_count


class FrameCodec:
    def __init__(self, build_digest: str, casefold_digest: str, max_payload: int) -> None:
        try:
            self.build = bytes.fromhex(build_digest)
            self.casefold = bytes.fromhex(casefold_digest)
        except ValueError as error:
            raise RebuildContractError("invalid bulk binding digest") from error
        if len(self.build) != 32 or len(self.casefold) != 32 or type(max_payload) is not int or max_payload <= 0:
            raise RebuildContractError("invalid bulk transport binding")
        self.max_payload = max_payload

    def encode(self, kind: int, unit: int, payload: bytes) -> bytes:
        if kind not in (1, 2, 3, 4, 5, 6) or len(payload) > self.max_payload:
            raise RebuildContractError("bulk record exceeds execution envelope")
        header = HEADER.pack(MAGIC, VERSION, kind, 0, self.build, self.casefold,
                             _physical_integer(unit, 64), len(payload))
        digest = hashlib.sha256(header)
        digest.update(payload)
        return header + digest.digest() + payload

    def field_chunk(self, *, unit: int, source: int, field: int, segment: int,
                    cursor: FoldCursor, final: bool, data: bytes) -> bytes:
        if cursor.finished or type(final) is not bool or type(data) is not bytes:
            raise RebuildContractError("invalid next field chunk")
        payload = (struct.pack("<QIQ", _physical_integer(source, 64),
                               _physical_integer(field, 32), _physical_integer(segment, 64))
                   + cursor.encode() + bytes((int(final),)) + struct.pack("<Q", len(data)) + data)
        return self.encode(FIELD_CHUNK, unit, payload)

    def field_begin(self, *, unit: int, source: int, field: int, variant: int,
                    name: int, raw_bytes: int, raw_digest: bytes) -> bytes:
        if variant not in (0, 1) or name not in (0, 1, 2, 3) or len(raw_digest) != 32:
            raise RebuildContractError("invalid field declaration")
        return self.encode(FIELD_BEGIN, unit, struct.pack(
            "<QIBBQ32s", _physical_integer(source, 64), _physical_integer(field, 32),
            variant, name, _physical_integer(raw_bytes, 64), raw_digest,
        ))

    def frames(self, data: bytes | memoryview) -> Iterator[Frame]:
        if not (type(data) is bytes or (type(data) is memoryview and data.readonly
                and data.c_contiguous and data.ndim == 1 and data.format == "B" and type(data.obj) is bytes)):
            raise RebuildContractError("native frame backing must be immutable bytes")
        view = memoryview(data)
        offset = 0
        while offset < len(view):
            if len(view) - offset < HEADER_BYTES:
                raise RebuildContractError("truncated native frame header")
            magic, version, kind, flags, build, fold, unit, length = HEADER.unpack(view[offset:offset + 96])
            if (magic != MAGIC or version != VERSION or flags != 0 or kind not in (1, 2, 3, 4, 5, 6)
                    or build != self.build or fold != self.casefold):
                raise RebuildContractError("native frame binding or version differs")
            if length > self.max_payload or length > len(view) - offset - HEADER_BYTES:
                raise RebuildContractError("native frame exceeds bounded response")
            end = offset + HEADER_BYTES + length
            payload = view[offset + HEADER_BYTES:end]
            actual = hashlib.sha256(view[offset:offset + 96])
            actual.update(payload)
            digest = bytes(view[offset + 96:offset + HEADER_BYTES])
            if actual.digest() != digest:
                raise RebuildContractError("native frame checksum differs", reason="invalid_checksum", operation="frame_decode")
            yield Frame(kind, unit, digest, payload, view[offset:end])
            offset = end

    def prepared_text(self, frame: Frame) -> PreparedText:
        """Decode bounded metadata, not the already native-sorted gram records.

        Publication requires NativeBulk.inspect_sorted's issued-ticket check.
        A reopened text frame derives authority from its frozen paired receipt,
        never from this syntactic decoder or a caller-supplied sorted flag.
        """
        if frame.kind != PREPARED_TEXT:
            raise RebuildContractError("expected prepared text frame")
        reader = _Reader(frame.payload)
        digest = bytes(reader.take(32))
        source, field, segment = reader.number("<Q"), reader.number("<I"), reader.number("<Q")
        cursor = reader.cursor()
        count, records, gram_bytes = (reader.number("<Q") for _ in range(3))
        gram_digest = bytes(reader.take(32))
        first, last = bytes(reader.blob()), bytes(reader.blob())
        folded = reader.blob()
        reader.finish()
        if (records > count or records == 0 and (gram_bytes or first or last or gram_digest != hashlib.sha256(b"").digest())
                or records > 0 and (gram_bytes < records * 17 or not first or first > last)):
            raise RebuildContractError("prepared sorted run extent differs")
        return PreparedText(frame, digest, source, field, segment, cursor, folded,
                            count, records, gram_digest, gram_bytes, first, last)

    def batch_state(self, frame: Frame) -> dict[str, Any]:
        if frame.kind != BATCH_STATE or frame.unit != 0:
            raise RebuildContractError("missing native batch state")
        reader = _Reader(frame.payload)
        digest = bytes(reader.take(32))
        names = ("accepted_this_call", "accepted_total", "emitted_total", "pending", "failed_total")
        result = {name: reader.number("<Q") for name in names}
        result.update(batch_digest=digest, state=reader.number("<B"))
        reader.finish()
        if (result["state"] not in (0, 1, 2)
                or result["accepted_this_call"] > result["accepted_total"]
                or result["failed_total"] > result["emitted_total"]
                or result["emitted_total"] + result["pending"] != result["accepted_total"]
                or result["state"] in (0, 2) and result["pending"] != 0):
            raise RebuildContractError("inconsistent native batch state")
        return result


class NativeConstruction:
    """Caller-transaction native reduction/assembly without a worker pool."""

    def __init__(self, connection: sqlite3.Connection, *, format_id: str | None = None) -> None:
        self.connection = connection
        self.format_id = format_id
        if format_id is not None:
            from .native_store import FORMAT_ID, LEGACY_FORMAT_ID, bridge_for

            bridge = bridge_for(connection)
            if format_id not in (LEGACY_FORMAT_ID, FORMAT_ID) or format_id != bridge.format_id:
                raise RebuildContractError("retained construction requires its exact runtime format")

    def _format_request(self, request: Mapping[str, Any]) -> dict[str, Any]:
        selected = dict(request)
        if self.format_id is not None:
            from .native_store import LEGACY_FORMAT_ID

            if "format_id" in selected and selected["format_id"] != self.format_id:
                raise RebuildContractError("native construction request changed its selected format")
            # The original v2 library has a closed grammar without this field.
            if self.format_id == LEGACY_FORMAT_ID:
                selected.pop("format_id", None)
            else:
                selected["format_id"] = self.format_id
        return selected

    def control(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        if request.get("action") == "configure":
            request = self._format_request(request)
        raw = self.connection.execute("SELECT rhx_bulk_control(?)", (canonical_json_bytes(request).decode(),)).fetchone()[0]
        return loads_strict_json_object(raw)

    def packed(self, request: Mapping[str, Any], body: bytes | memoryview = b"") -> Mapping[str, Any]:
        if not self.connection.in_transaction:
            raise RebuildContractError("packed transport requires its owning transaction")
        raw = self.connection.execute("SELECT rhx_bulk_packed(?,?)", (canonical_json_bytes(request).decode(), body)).fetchone()[0]
        return loads_strict_json_object(raw)

    def construct(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        if not self.connection.in_transaction:
            raise RebuildContractError("native construction requires output transaction")
        raw = self.connection.execute("SELECT rhx_bulk_construct(?)", (canonical_json_bytes(self._format_request(request)).decode(),)).fetchone()[0]
        return loads_strict_json_object(raw)

    def reduce(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        if not self.connection.in_transaction:
            raise RebuildContractError("native reduction requires output transaction")
        raw = self.connection.execute("SELECT rhx_rebuild_reduce(?)", (canonical_json_bytes(self._format_request(request)).decode(),)).fetchone()[0]
        return loads_strict_json_object(raw)

    def manifest(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        if not self.connection.in_transaction:
            raise RebuildContractError("native manifest requires output transaction")
        raw = self.connection.execute("SELECT rhx_rebuild_manifest(?)", (canonical_json_bytes(self._format_request(request)).decode(),)).fetchone()[0]
        return loads_strict_json_object(raw)


class NativeBulk(NativeConstruction):
    """Closed SQL symbols on an already configured, admitted native connection."""

    def __init__(self, connection: sqlite3.Connection, config: Mapping[str, Any]) -> None:
        super().__init__(connection, format_id=config.get("format_id"))
        self.config = dict(config)
        self.max_response_bytes = config["max_response_bytes"]
        self.configuration = self.control({"action": "configure", **config})
        if (self.configuration.get("configured") is not True
                or self.configuration.get("build_digest") != config["build_digest"]
                or self.format_id is not None and (
                    self.configuration.get("format_id") != self.format_id
                    or self.configuration.get("projection_profile_digest")
                        != configured_profile_digest(connection, self.format_id))):
            raise RebuildContractError("native preparation configuration differs", reason="binding_mismatch", operation="bulk_control")
        expansion = self.configuration.get("max_expansion")
        if type(expansion) is not int or expansion < 1:
            raise RebuildContractError("native casefold expansion bound is missing", reason="binding_mismatch", operation="bulk_control")
        # Actual admitted Folder metadata controls the physical chunk size.
        # This only narrows the configured pool's permissive raw-unit envelope;
        # arbitrary scientific fields continue across more chunks.
        wire_limit = min(config["max_frame_payload"], config["max_response_bytes"] - 201)
        chunk_limit = (wire_limit - 1024) // (124 * expansion) - 3
        if chunk_limit < 4:
            raise RebuildContractError("native casefold unit cannot fit the selected response envelope",
                                       reason="resource_budget", operation="bulk_control")
        self.config["max_chunk_bytes"] = min(config["max_chunk_bytes"], chunk_limit)
        self.codec = FrameCodec(config["build_digest"], self.configuration["casefold_digest"], config["max_frame_payload"])

    def prepare(self, frames: bytes = b"") -> tuple[tuple[Prepared, ...], Mapping[str, Any]]:
        output, state = self.prepare_raw(frames)
        return tuple(self.inspect_sorted(frame) for frame in output), state

    def inspect_sorted(self, frame: Frame) -> Prepared:
        """Validate one response against the native driver's issued ticket.

        No semantic per-gram Python pass or source-content JSON transport. The
        returned text/gram views hold the same immutable bounded response.
        """
        if frame.kind != PREPARED_CHUNK:
            raise RebuildContractError("expected native sorted result")
        raw = self.connection.execute("SELECT rhx_bulk_inspect_sorted(?)", (frame.raw,)).fetchone()[0]
        value = loads_strict_json_object(raw)
        keys = {"unit", "source", "field", "segment", "request_sha256", "response_sha256", "text_sha256", "gram_sha256",
                "text_offset", "text_bytes", "gram_offset", "gram_bytes", "generated_occurrences", "sorted_records",
                "first_key", "last_key", "cursor"}
        if set(value) != keys:
            raise RebuildContractError("native sorted inspection shape differs")
        for name in ("unit", "source", "field", "segment", "text_offset", "text_bytes", "gram_offset", "gram_bytes",
                     "generated_occurrences", "sorted_records"):
            _physical_integer(value[name], 64)
        digests = {}
        for name in ("request_sha256", "response_sha256", "text_sha256", "gram_sha256"):
            encoded = value[name]
            if type(encoded) is not str or len(encoded) != 64 or any(c not in "0123456789abcdef" for c in encoded):
                raise RebuildContractError("native sorted inspection digest differs")
            digests[name] = bytes.fromhex(encoded)
        def octets(name: str) -> bytes:
            values = value[name]
            if type(values) is not list or any(type(n) is not int or not 0 <= n <= 255 for n in values):
                raise RebuildContractError("native sorted inspection boundary differs")
            return bytes(values)
        start, size, gram_start, gram_size = (value[name] for name in ("text_offset", "text_bytes", "gram_offset", "gram_bytes"))
        if (value["unit"] != frame.unit or start != HEADER_BYTES + 8 or size < HEADER_BYTES
                or gram_start != start + size + 8 or gram_start + gram_size != len(frame.raw)
                or struct.unpack_from("<Q", frame.raw, HEADER_BYTES)[0] != size
                or struct.unpack_from("<Q", frame.raw, start + size)[0] != gram_size):
            raise RebuildContractError("native sorted inspection spans differ")
        text_frames = tuple(self.codec.frames(frame.raw[start:start + size]))
        if len(text_frames) != 1:
            raise RebuildContractError("native sorted text frame differs")
        text = self.codec.prepared_text(text_frames[0])
        cursor = value["cursor"]
        expected_cursor = {"raw_bytes": text.cursor.raw_bytes, "folded_scalars": text.cursor.folded_scalars,
            "tail": [ord(char) for char in text.cursor.tail], "pending": list(text.cursor.pending), "finished": text.cursor.finished}
        cursor_types = (type(cursor) is dict and set(cursor) == set(expected_cursor)
            and type(cursor["finished"]) is bool
            and all(type(cursor[name]) is int for name in ("raw_bytes", "folded_scalars"))
            and all(type(cursor[name]) is list and all(type(n) is int for n in cursor[name]) for name in ("tail", "pending")))
        if (not cursor_types or cursor != expected_cursor
                or (text.frame.unit, text.source, text.field, text.segment, text.request_digest)
                != (frame.unit, value["source"], value["field"], value["segment"], digests["request_sha256"])
                or (text.gram_count, text.sorted_records, text.gram_bytes, text.gram_digest, text.first_key, text.last_key)
                != (value["generated_occurrences"], value["sorted_records"], gram_size, digests["gram_sha256"], octets("first_key"), octets("last_key"))):
            raise RebuildContractError("native sorted inspection metadata differs")
        return Prepared(frame, text, digests["response_sha256"], digests["text_sha256"], frame.raw[gram_start:])

    def acknowledge_sorted(self, item: Prepared) -> None:
        self.control({"action": "acknowledge_sorted", "unit": item.frame.unit,
            "request_sha256": item.request_digest.hex(), "response_sha256": item.response_digest.hex()})

    def prepare_raw(self, frames: bytes = b"") -> tuple[tuple[Frame, ...], Mapping[str, Any]]:
        """Receive a bounded response without serially decoding every gram.

        Envelope binding, extent, checksum and terminal-state checks stay here.
        Each result still requires native issued-ticket inspection before
        publication; the extraction owner schedules those bounded frames.
        """
        raw = self.connection.execute("SELECT rhx_bulk_prepare(?)", (frames,)).fetchone()[0]
        if type(raw) is not bytes or len(raw) > self.max_response_bytes:
            raise RebuildContractError("invalid native bulk response extent")
        prepared: list[Frame] = []
        state = None
        for frame in self.codec.frames(raw):
            if state is not None:
                raise RebuildContractError("native state is not the final frame")
            if frame.kind == PREPARED_CHUNK:
                prepared.append(frame)
            elif frame.kind == BATCH_STATE:
                state = self.codec.batch_state(frame)
            elif frame.kind == UNIT_ERROR:
                # The native safe error is intentionally not copied into public
                # readback. Exact unit/request identifiers remain in the frame.
                raise RebuildContractError("native lexical preparation failed")
            else:
                raise RebuildContractError("unexpected native response record")
        if state is None:
            raise RebuildContractError("native response lacks final batch state")
        return tuple(prepared), state

    def cancel(self) -> Mapping[str, Any]:
        return self.control({"action": "cancel"})


def sha256_step(connection: sqlite3.Connection, state: bytes | None, chunk: bytes,
                final: bool) -> tuple[bytes, bytes | None]:
    """Resume exact SHA256; portable state can contain sensitive pending bytes.

    The native resumable_hash owner validates chaining state and length.  Never
    export this state through public diagnostics or replace it with chunk hashes.
    NULL alone starts a new hash; empty BLOB is not a reset instruction.
    Transport splits do not commit or publish intermediate states: the caller
    still owns one logical chunk and its atomic source-cursor checkpoint.
    """
    if state is not None and (type(state) is not bytes or len(state) != _SHA256_STATE_BYTES):
        raise RebuildContractError("invalid resumable hash checkpoint extent", reason="invalid_cursor", operation="sha256_step")
    if type(chunk) is not bytes or type(final) is not bool:
        raise RebuildContractError("invalid resumable hash input")
    if len(chunk) > _SHA256_ARGUMENT_BYTES:
        raise RebuildContractError("resumable hash chunk exceeds the per-unit transport budget",
                                   reason="resource_budget", operation="sha256_step")
    expected_length = int.from_bytes(state[16:24], "big") if state is not None else 0
    offset = 0
    with memoryview(chunk) as data:
        while True:  # Empty chunks still validate/finalize the native state once.
            allowance = _SHA256_ARGUMENT_BYTES - (len(state) if state is not None else 0)
            end = min(len(chunk), offset + allowance)
            transport_final = final and end == len(chunk)
            raw = connection.execute("SELECT rhx_sha256_step(?,?,?)",
                                     (state, data[offset:end], int(transport_final))).fetchone()[0]
            if (type(raw) is not bytes or len(raw) != _SHA256_STATE_BYTES or raw[:8] != b"RHXSHA01"
                    or raw[8] not in (0, 1) or raw[9:16] != bytes(7)
                    or hashlib.sha256(raw[:160]).digest() != raw[160:]
                    or bool(raw[8]) != transport_final
                    or not transport_final and raw[128:160] != bytes(32)):
                raise RebuildContractError("invalid native resumable hash response", reason="invalid_format", operation="sha256_step")
            expected_length += end - offset
            if int.from_bytes(raw[16:24], "big") != expected_length:
                raise RebuildContractError("native resumable hash length differs")
            if end == len(chunk):
                return raw, raw[128:160] if final else None
            state, offset = raw, end
