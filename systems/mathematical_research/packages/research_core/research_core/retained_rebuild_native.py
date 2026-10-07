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

MAGIC = b"RHXBLK01"
HEADER = struct.Struct("<8sHHI32s32sQQ")
HEADER_BYTES = 128
FIELD_CHUNK = 1
PREPARED_CHUNK = 2
FIELD_BEGIN = 3
BATCH_STATE = 4
UNIT_ERROR = 5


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
class Prepared:
    frame: Frame
    request_digest: bytes
    source: int
    field: int
    segment: int
    cursor: FoldCursor
    folded_utf8: memoryview
    gram_count: int
    gram_bytes: memoryview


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
        if kind not in (1, 2, 3, 4, 5) or len(payload) > self.max_payload:
            raise RebuildContractError("bulk record exceeds execution envelope")
        header = HEADER.pack(MAGIC, 1, kind, 0, self.build, self.casefold,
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

    def frames(self, data: bytes) -> Iterator[Frame]:
        view = memoryview(data)
        offset = 0
        while offset < len(view):
            if len(view) - offset < HEADER_BYTES:
                raise RebuildContractError("truncated native frame header")
            magic, version, kind, flags, build, fold, unit, length = HEADER.unpack(view[offset:offset + 96])
            if (magic != MAGIC or version != 1 or flags != 0 or kind not in (1, 2, 3, 4, 5)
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

    def prepared(self, frame: Frame) -> Prepared:
        if frame.kind != PREPARED_CHUNK:
            raise RebuildContractError("expected prepared field chunk")
        reader = _Reader(frame.payload)
        digest = bytes(reader.take(32))
        source, field, segment = reader.number("<Q"), reader.number("<I"), reader.number("<Q")
        cursor = reader.cursor()
        folded = reader.blob()
        # One bounded chunk, never an entire scientific field.
        bytes(folded).decode("utf-8", errors="strict")
        count = reader.number("<Q")
        if count > (len(reader.value) - reader.offset) // 13:
            raise RebuildContractError("gram count exceeds returned frame")
        start = reader.offset
        for _ in range(count):
            width = reader.number("<B")
            if width not in (1, 2, 3):
                raise RebuildContractError("invalid prepared gram width")
            for _ in range(width):
                reader.scalar()
            position = reader.number("<Q")
            if position + width > cursor.folded_scalars:
                raise RebuildContractError("prepared position outside field prefix")
        reader.finish()
        return Prepared(frame, digest, source, field, segment, cursor, folded,
                        count, reader.value[start:])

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

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def construct(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        if not self.connection.in_transaction:
            raise RebuildContractError("native construction requires output transaction")
        raw = self.connection.execute("SELECT rhx_bulk_construct(?)", (canonical_json_bytes(request).decode(),)).fetchone()[0]
        return loads_strict_json_object(raw)

    def reduce(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        if not self.connection.in_transaction:
            raise RebuildContractError("native reduction requires output transaction")
        raw = self.connection.execute("SELECT rhx_rebuild_reduce(?)", (canonical_json_bytes(request).decode(),)).fetchone()[0]
        return loads_strict_json_object(raw)

    def manifest(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        if not self.connection.in_transaction:
            raise RebuildContractError("native manifest requires output transaction")
        raw = self.connection.execute("SELECT rhx_rebuild_manifest(?)", (canonical_json_bytes(request).decode(),)).fetchone()[0]
        return loads_strict_json_object(raw)


class NativeBulk(NativeConstruction):
    """Closed SQL symbols on an already configured, admitted native connection."""

    def __init__(self, connection: sqlite3.Connection, config: Mapping[str, Any]) -> None:
        self.connection = connection
        self.config = dict(config)
        self.max_response_bytes = config["max_response_bytes"]
        self.configuration = self.control({"action": "configure", **config})
        if (self.configuration.get("configured") is not True
                or self.configuration.get("build_digest") != config["build_digest"]):
            raise RebuildContractError("native preparation configuration differs", reason="binding_mismatch", operation="bulk_control")
        self.codec = FrameCodec(config["build_digest"], self.configuration["casefold_digest"], config["max_frame_payload"])

    def control(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        raw = self.connection.execute("SELECT rhx_bulk_control(?)", (canonical_json_bytes(request).decode(),)).fetchone()[0]
        return loads_strict_json_object(raw)

    def prepare(self, frames: bytes = b"") -> tuple[tuple[Prepared, ...], Mapping[str, Any]]:
        output, state = self.prepare_raw(frames)
        return tuple(self.codec.prepared(frame) for frame in output), state

    def prepare_raw(self, frames: bytes = b"") -> tuple[tuple[Frame, ...], Mapping[str, Any]]:
        """Receive a bounded response without serially decoding every gram.

        Envelope binding, extent, checksum and terminal-state checks stay here.
        Each Prepared body still requires codec.prepared before publication;
        the extraction owner can schedule those bounded frames separately.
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
    """
    if state is not None and (type(state) is not bytes or len(state) != 192):
        raise RebuildContractError("invalid resumable hash checkpoint extent", reason="invalid_cursor", operation="sha256_step")
    if type(chunk) is not bytes or type(final) is not bool:
        raise RebuildContractError("invalid resumable hash input")
    raw = connection.execute("SELECT rhx_sha256_step(?,?,?)", (state, chunk, int(final))).fetchone()[0]
    if (type(raw) is not bytes or len(raw) != 192 or raw[:8] != b"RHXSHA01"
            or raw[8] not in (0, 1) or raw[9:16] != bytes(7)
            or hashlib.sha256(raw[:160]).digest() != raw[160:]
            or bool(raw[8]) != final or not final and raw[128:160] != bytes(32)):
        raise RebuildContractError("invalid native resumable hash response", reason="invalid_format", operation="sha256_step")
    expected_length = len(chunk) + (int.from_bytes(state[16:24], "big") if state is not None else 0)
    if int.from_bytes(raw[16:24], "big") != expected_length:
        raise RebuildContractError("native resumable hash length differs")
    return raw, raw[128:160] if final else None
