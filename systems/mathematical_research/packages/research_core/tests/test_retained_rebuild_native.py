"""Loaded native transport/cursor guards. Run only in the admitted RH staging lane."""

from __future__ import annotations

import hashlib
import sqlite3
import struct
import time
import unittest

from research_core.native_store import NativeConnection
from research_core.retained_rebuild_contract import RebuildContractError
from research_core.retained_rebuild_native import (
    FIELD_CHUNK, PREPARED_CHUNK, FoldCursor, FrameCodec, NativeBulk, sha256_step,
)


class RetainedNativeFrameTests(unittest.TestCase):
    def test_fixed_binary_frame_binds_identity_extent_and_continuation(self) -> None:
        codec = FrameCodec("a" * 64, "b" * 64, 4096)
        raw = codec.field_chunk(unit=7, source=9, field=2, segment=0,
                                cursor=FoldCursor(), final=False, data=b"x\xc3")
        frame, = codec.frames(raw)
        self.assertEqual(raw[:8], b"RHXPRP02")
        self.assertEqual(struct.unpack("<HHI", raw[8:16]), (2, FIELD_CHUNK, 0))
        self.assertEqual(frame.digest, hashlib.sha256(raw[:96] + raw[128:]).digest())
        self.assertEqual(frame.unit, 7)
        with self.assertRaises(RebuildContractError):
            tuple(FrameCodec("c" * 64, "b" * 64, 4096).frames(raw))
        with self.assertRaises(RebuildContractError):
            tuple(codec.frames(raw[:-1]))
        with self.assertRaises(RebuildContractError):
            tuple(codec.frames(raw[:-1] + b"z"))
        with self.assertRaises(RebuildContractError):
            tuple(codec.frames(b"RHXBLK01" + raw[8:]))
        for mutable in (bytearray(raw), memoryview(bytearray(raw)).toreadonly()):
            with self.assertRaises(RebuildContractError):
                tuple(codec.frames(mutable))
        with self.assertRaises(RebuildContractError):
            FoldCursor(1, 1, "x", b"x").validate()

    def test_loaded_chunked_preparation_matches_literal_unicode_positions_and_resume(self) -> None:
        connection = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(connection.close)
        NativeConnection(connection)  # Missing/mismatched admitted library fails this gate.
        connection.execute("CREATE TABLE fixture_committed_units(unit INTEGER PRIMARY KEY, response BLOB NOT NULL)")
        bulk = NativeBulk(connection, {
            "build_digest": "a" * 64, "workers": 1, "max_inflight": 2,
            "memory_bytes": 8 * 1024 * 1024, "max_chunk_bytes": 4096,
            "max_frame_payload": 1024 * 1024, "max_batch_input": 1024 * 1024,
            "max_batch_frames": 2, "max_response_bytes": 2 * 1024 * 1024,
            "max_call_ms": 50,
        })
        raw = "Aß\u0130Z".encode("utf-8")
        parts = (raw[:2], raw[2:4], raw[4:])  # Split both multi-byte scalars.
        cursor, text, grams = FoldCursor(), bytearray(), []
        for ordinal, part in enumerate(parts):
            request = bulk.codec.field_chunk(unit=ordinal + 1, source=4, field=2,
                segment=ordinal, cursor=cursor, final=ordinal == len(parts) - 1, data=part)
            # The retained scheduler receives checked raw frames first, then
            # inspects one issued sorted result at a time before publication.
            frames, state = bulk.prepare_raw(request)
            deadline = time.monotonic() + 10
            while state["pending"]:
                self.assertLess(time.monotonic(), deadline, "bounded preparation did not finish")
                more, state = bulk.prepare_raw()
                frames += more
            prepared = tuple(bulk.inspect_sorted(frame) for frame in frames)
            self.assertEqual(state["failed_total"], 0)
            self.assertEqual(len(prepared), 1)
            item = prepared[0]
            self.assertEqual(item.request_digest, request[96:128])
            self.assertEqual((item.source, item.field, item.segment), (4, 2, ordinal))
            self.assertEqual(item.cursor.raw_bytes, sum(map(len, parts[:ordinal + 1])))
            cursor = item.cursor
            text.extend(item.folded_utf8)
            offset = 0
            keys = []
            while offset < len(item.gram_run):
                key_bytes, value_bytes = struct.unpack_from("<QQ", item.gram_run, offset)
                self.assertEqual(value_bytes, 0)
                offset += 16
                keys.append(bytes(item.gram_run[offset:offset + key_bytes]))
                offset += key_bytes
            self.assertEqual(offset, item.text.gram_bytes)
            self.assertEqual(len(keys), item.text.sorted_records)
            self.assertEqual(keys, sorted(set(keys)))
            self.assertEqual(hashlib.sha256(item.gram_run).digest(), item.text.gram_digest)
            self.assertEqual(hashlib.sha256(item.text.frame.raw).digest(), item.text_digest)
            grams.extend(keys)
            # This is an explicit transport fixture checkpoint, not a fake
            # production source receipt or completed scientific construction.
            connection.execute("BEGIN")
            connection.execute("INSERT INTO fixture_committed_units VALUES(?,?)", (item.frame.unit, item.response_digest))
            connection.execute("COMMIT")
            bulk.acknowledge_sorted(item)
        self.assertEqual(text.decode(), "assi\u0307z")
        self.assertEqual(cursor.folded_scalars, 6)
        self.assertTrue(cursor.finished)
        self.assertIn(b"ssi\0\0" + (1).to_bytes(8, "big"), grams)
        self.assertIn("i\u0307z".encode() + b"\0\0" + (3).to_bytes(8, "big"), grams)

    def test_loaded_sorted_result_rejects_rechecksummed_substitution_and_unacknowledged_phase_change(self) -> None:
        connection = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(connection.close)
        NativeConnection(connection)
        bulk = NativeBulk(connection, {
            "build_digest": "a" * 64, "workers": 1, "max_inflight": 2,
            "memory_bytes": 8 * 1024 * 1024, "max_chunk_bytes": 4096,
            "max_frame_payload": 1024 * 1024, "max_batch_input": 1024 * 1024,
            "max_batch_frames": 2, "max_response_bytes": 2 * 1024 * 1024, "max_call_ms": 50})
        request = bulk.codec.field_chunk(unit=1, source=4, field=2, segment=0,
            cursor=FoldCursor(), final=True, data=b"abcabc\0")
        frames, state = bulk.prepare_raw(request)
        deadline = time.monotonic() + 10
        while state["pending"]:
            self.assertLess(time.monotonic(), deadline)
            more, state = bulk.prepare_raw()
            frames += more
        item = bulk.inspect_sorted(frames[0])
        self.assertGreater(item.gram_count, item.text.sorted_records)
        # Both nested and outer checksums are recomputed: they do not grant a
        # ticket for data the native worker never derived from this request.
        text_payload = bytes(item.text.frame.payload[:-1]) + b"x"
        changed_text = bulk.codec.encode(item.text.frame.kind, item.frame.unit, text_payload)
        changed_payload = struct.pack("<Q", len(changed_text)) + changed_text + struct.pack("<Q", len(item.gram_run)) + bytes(item.gram_run)
        forged, = bulk.codec.frames(bulk.codec.encode(PREPARED_CHUNK, item.frame.unit, bytes(changed_payload)))
        with self.assertRaises(sqlite3.DatabaseError):
            bulk.inspect_sorted(forged)
        config = {"action": "configure_assembly", "memory_bytes": 128 * 1024 * 1024,
            "cache_bytes": 32 * 1024 * 1024, "packed_target_bytes": 4 * 1024 * 1024, "max_batch_bytes": 16 * 1024 * 1024}
        with self.assertRaises(sqlite3.DatabaseError):
            bulk.control(config)
        connection.execute("BEGIN")
        connection.execute("CREATE TABLE fixture_committed_sorted(unit INTEGER PRIMARY KEY,response BLOB)")
        connection.execute("INSERT INTO fixture_committed_sorted VALUES(?,?)", (item.frame.unit, item.response_digest))
        connection.execute("COMMIT")
        bulk.acknowledge_sorted(item)
        bulk.acknowledge_sorted(item)  # Exact lost-ack replay is harmless.
        bulk.control(config)
        status = bulk.control({"action": "assembly_status"})
        self.assertTrue(status["configured"])
        self.assertEqual(status["assembly"]["memory_bytes"], config["memory_bytes"])

    def test_loaded_resumable_sha_matches_monolithic_across_reopened_connections(self) -> None:
        payload = (b"exact-source\x00" * 4097) + "ß".encode()
        state = None
        digest = None
        pieces = (payload[:63], payload[63:12000], payload[12000:])
        for ordinal, chunk in enumerate(pieces):
            connection = sqlite3.connect(":memory:", isolation_level=None)
            try:
                NativeConnection(connection)
                state, digest = sha256_step(connection, state, chunk, ordinal == len(pieces) - 1)
            finally:
                connection.close()
        self.assertEqual(digest, hashlib.sha256(payload).digest())
        connection = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(connection.close)
        NativeConnection(connection)
        replay, repeated = sha256_step(connection, state, b"", True)
        self.assertEqual((replay, repeated), (state, digest))
        with self.assertRaises((RebuildContractError, sqlite3.Error)):
            sha256_step(connection, b"", b"", False)
        with self.assertRaises(sqlite3.Error):
            sha256_step(connection, state, b"extra", True)


if __name__ == "__main__":
    unittest.main()
