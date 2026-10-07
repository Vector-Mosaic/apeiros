"""Actual sealed-extension transport checks; no compiler or mock fallback."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import struct
import time
import unittest

from rust_index_engine_adapter import RustIndexConnection


class NativeBulkTransportTests(unittest.TestCase):
    def connection(self):
        connection = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(connection.close)
        RustIndexConnection(connection)
        return connection

    @staticmethod
    def hash_step(connection, state, data, final=False):
        return connection.execute("SELECT rhx_sha256_step(?,?,?)", (state, data, int(final))).fetchone()[0]

    def test_hash_checkpoint_reopen_and_reject_corruption(self):
        first = self.connection()
        prefix = b"a" * 65
        state = self.hash_step(first, None, prefix)
        self.assertEqual((len(state), state[:8], state[8]), (192, b"RHXSHA01", 0))
        self.assertEqual(int.from_bytes(state[16:24], "big"), len(prefix))
        first.close()
        second = self.connection()
        tail = b"b" * 100003
        final = self.hash_step(second, state, tail, True)
        self.assertEqual(final[128:160], hashlib.sha256(prefix + tail).digest())
        self.assertEqual(final[160:], hashlib.sha256(final[:160]).digest())
        self.assertEqual(self.hash_step(second, state, tail, True), final)
        self.assertEqual(self.hash_step(second, final, b"", True), final)
        with self.assertRaisesRegex(sqlite3.DatabaseError, "already finalized"):
            self.hash_step(second, final, b"x")
        for bad in (b"", state[:-1], bytes([state[0] ^ 1]) + state[1:]):
            with self.subTest(length=len(bad)):
                with self.assertRaises(sqlite3.DatabaseError):
                    self.hash_step(second, bad, b"x")
        # A valid checksum cannot turn inconsistent length into resumable state.
        corrupt = bytearray(state)
        corrupt[23] ^= 1
        corrupt[160:] = hashlib.sha256(corrupt[:160]).digest()
        with self.assertRaisesRegex(sqlite3.DatabaseError, "native operation=sha256_step reason=invalid_cursor;"):
            self.hash_step(second, bytes(corrupt), b"x")
        empty = self.hash_step(second, None, b"", True)
        self.assertEqual(empty[128:160], hashlib.sha256(b"").digest())

    def test_binary_sql_types_and_directonly(self):
        connection = self.connection()
        for parameters in (("", b"a", 1), (None, "a", 1), (None, b"a", "1"),
                           (None, b"a", 2), (None, b"a", -1), (None, b"a", None)):
            with self.subTest(types=tuple(type(value).__name__ for value in parameters)):
                with self.assertRaises(sqlite3.DatabaseError):
                    connection.execute("SELECT rhx_sha256_step(?,?,?)", parameters).fetchone()
        connection.execute("CREATE VIEW forbidden_hash AS SELECT rhx_sha256_step(NULL,x'',1)")
        with self.assertRaises(sqlite3.DatabaseError):
            connection.execute("SELECT * FROM forbidden_hash").fetchall()
        with self.assertRaisesRegex(sqlite3.DatabaseError, "BLOB"):
            connection.execute("SELECT rhx_bulk_prepare('')").fetchone()

    def test_prepare_frames_limits_and_cancellation(self):
        connection = self.connection()
        build = hashlib.sha256(b"bounded literal transport fixture").digest()
        control = {"action":"configure", "build_digest":build.hex(), "workers":1,
            "max_inflight":2, "memory_bytes":2 * 1024 * 1024, "max_chunk_bytes":16,
            "max_frame_payload":8192, "max_batch_input":32768, "max_batch_frames":64,
            "max_response_bytes":8192, "max_call_ms":10}
        response = json.loads(connection.execute("SELECT rhx_bulk_control(?)", (json.dumps(control),)).fetchone()[0])
        self.assertEqual(response["format_id"], "rhx-temporal-compact-v2")
        folder = bytes.fromhex(response["casefold_digest"])
        self.assertEqual(len(folder),32)

        def frame(unit, text):
            raw = text.encode()
            cursor = struct.pack("<QQBBB", 0, 0, 0, 0, 0)
            body = struct.pack("<QIQ", unit, 2, 0) + cursor + b"\x01" + struct.pack("<Q",len(raw)) + raw
            header = b"RHXBLK01" + struct.pack("<HHI", 1, 1, 0) + build + folder + struct.pack("<QQ",unit,len(body))
            return header + hashlib.sha256(header + body).digest() + body

        def frames(raw):
            offset, output = 0, []
            while offset < len(raw):
                header = raw[offset:offset + 128]
                self.assertEqual(len(header), 128)
                self.assertEqual(header[:8], b"RHXBLK01")
                self.assertEqual(header[16:80], build + folder)
                kind = struct.unpack_from("<H", header, 10)[0]
                unit, size = struct.unpack_from("<QQ", header, 80)
                body = raw[offset + 128:offset + 128 + size]
                self.assertEqual(len(body),size)
                self.assertEqual(header[96:],hashlib.sha256(header[:96] + body).digest())
                output.append((kind,unit,body))
                offset += 128 + size
            self.assertEqual(output[-1][0],4)
            return output

        good = frame(1,"Straße")
        with self.assertRaises(sqlite3.DatabaseError):
            connection.execute("SELECT rhx_bulk_prepare(?)", (good + b"truncated",)).fetchone()
        idle = frames(connection.execute("SELECT rhx_bulk_prepare(?)", (b"",)).fetchone()[0])[-1][2]
        self.assertEqual(struct.unpack_from("<QQQQQ", idle, 32), (0,0,0,0,0))
        self.assertEqual(idle[-1],0)
        expected = {unit: "strasse" for unit in range(1,33)}
        request = b"".join(frame(unit,"Straße") for unit in expected)
        collected = {}
        deadline = time.monotonic() + 10
        while True:
            raw = connection.execute("SELECT rhx_bulk_prepare(?)", (request,)).fetchone()[0]
            request = b""
            self.assertLessEqual(len(raw),control["max_response_bytes"])
            values = frames(raw)
            for kind,unit,body in values[:-1]:
                self.assertEqual(kind,2)
                self.assertNotIn(unit,collected)
                self.assertEqual(body[:32],frame(unit,"Straße")[96:128])
                self.assertEqual(struct.unpack_from("<QIQ",body,32),(unit,2,0))
                raw_bytes, scalar_count = struct.unpack_from("<QQ",body,52)
                self.assertEqual((raw_bytes,scalar_count),(7,7))
                offset = 68
                tail_count = body[offset]
                offset += 1 + 4 * tail_count
                pending_count = body[offset]
                offset += 1 + pending_count
                self.assertEqual(body[offset],1)
                offset += 1
                length = struct.unpack_from("<Q",body,offset)[0]
                offset += 8
                collected[unit] = body[offset:offset + length].decode()
                offset += length
                count = struct.unpack_from("<Q",body,offset)[0]
                offset += 8
                grams = []
                for _ in range(count):
                    width = body[offset]
                    offset += 1
                    text = "".join(chr(struct.unpack_from("<I",body,offset + 4*n)[0]) for n in range(width))
                    offset += 4 * width
                    position = struct.unpack_from("<Q",body,offset)[0]
                    offset += 8
                    grams.append((text,position))
                self.assertEqual(offset,len(body))
                text = expected[unit]
                self.assertEqual(grams,[(text[end + 1-width:end + 1],end + 1-width)
                    for end in range(len(text)) for width in range(1,min(3,end+1)+1)])
            state = values[-1][2]
            if state[-1] == 2:
                self.assertEqual(struct.unpack_from("<QQQQQ",state,32)[1:], (32,32,0,0))
                break
            self.assertLess(time.monotonic(),deadline,"bounded native preparation did not complete")
            time.sleep(0.001)
        self.assertEqual(collected,expected)
        cancelled = json.loads(connection.execute("SELECT rhx_bulk_control(?)", ('{"action":"cancel"}',)).fetchone()[0])
        self.assertTrue(cancelled["cancelled"])
        self.assertEqual(cancelled["not_emitted_units"],[])
        with self.assertRaisesRegex(sqlite3.DatabaseError,"cancelled"):
            connection.execute("SELECT rhx_bulk_prepare(?)", (b"",)).fetchone()
        with self.assertRaisesRegex(sqlite3.DatabaseError,"once"):
            connection.execute("SELECT rhx_bulk_control(?)", (json.dumps(control),)).fetchone()
