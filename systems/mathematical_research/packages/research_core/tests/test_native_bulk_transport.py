"""Actual sealed-extension transport checks; no compiler or mock fallback."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3
import struct
import tempfile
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
            header = b"RHXPRP02" + struct.pack("<HHI", 2, 1, 0) + build + folder + struct.pack("<QQ",unit,len(body))
            return header + hashlib.sha256(header + body).digest() + body

        def frames(raw):
            offset, output = 0, []
            while offset < len(raw):
                header = raw[offset:offset + 128]
                self.assertEqual(len(header), 128)
                self.assertEqual(header[:8], b"RHXPRP02")
                self.assertEqual(struct.unpack_from("<H", header, 8)[0], 2)
                self.assertEqual(header[16:80], build + folder)
                kind = struct.unpack_from("<H", header, 10)[0]
                unit, size = struct.unpack_from("<QQ", header, 80)
                body = raw[offset + 128:offset + 128 + size]
                self.assertEqual(len(body),size)
                self.assertEqual(header[96:],hashlib.sha256(header[:96] + body).digest())
                output.append((kind,unit,body,raw[offset:offset + 128 + size]))
                offset += 128 + size
            self.assertEqual(output[-1][0],4)
            return output

        good = frame(1,"Straße")
        legacy = bytearray(good)
        legacy[:8] = b"RHXBLK01"
        legacy[8:10] = struct.pack("<H",1)
        legacy[96:128] = hashlib.sha256(legacy[:96] + legacy[128:]).digest()
        with self.assertRaises(sqlite3.DatabaseError):
            connection.execute("SELECT rhx_bulk_prepare(?)", (bytes(legacy),)).fetchone()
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
            for kind,unit,body,issued in values[:-1]:
                self.assertEqual(kind,2)
                self.assertNotIn(unit,collected)
                inspection = json.loads(connection.execute("SELECT rhx_bulk_inspect_sorted(?)", (issued,)).fetchone()[0])
                self.assertEqual(inspection["response_sha256"], hashlib.sha256(issued).hexdigest())
                self.assertEqual(inspection["request_sha256"], frame(unit,"Straße")[96:128].hex())
                text_size = struct.unpack_from("<Q",body)[0]
                nested = body[8:8 + text_size]
                self.assertEqual(nested[:8], b"RHXPRP02")
                self.assertEqual(struct.unpack_from("<H",nested,10)[0],6)
                self.assertEqual(nested[96:128], hashlib.sha256(nested[:96] + nested[128:]).digest())
                self.assertEqual(inspection["text_sha256"], hashlib.sha256(nested).hexdigest())
                gram_size = struct.unpack_from("<Q",body,8 + text_size)[0]
                run = body[16 + text_size:]
                self.assertEqual(len(run), gram_size)
                self.assertEqual(inspection["gram_sha256"], hashlib.sha256(run).hexdigest())
                body = nested[128:]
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
                generated, sorted_count, run_bytes = struct.unpack_from("<QQQ",body,offset)
                offset += 24
                self.assertEqual(body[offset:offset + 32], hashlib.sha256(run).digest())
                offset += 32
                blobs = []
                for _ in range(3):
                    length = struct.unpack_from("<Q",body,offset)[0]
                    offset += 8
                    blobs.append(body[offset:offset + length])
                    offset += length
                collected[unit] = blobs[2].decode()
                self.assertEqual(offset,len(body))
                text = expected[unit]
                occurrences = [(text[end + 1-width:end + 1],0 if width < 3 else end + 1-width)
                    for end in range(len(text)) for width in range(1,min(3,end+1)+1)]
                keys = sorted({gram.encode() + b"\0\0" + position.to_bytes(8,"big")
                               for gram,position in occurrences})
                expected_run = b"".join(struct.pack("<QQ",len(key),0) + key for key in keys)
                self.assertEqual(run,expected_run)
                self.assertEqual((generated,sorted_count,run_bytes),(len(occurrences),len(keys),len(run)))
                self.assertEqual(blobs[:2],[keys[0],keys[-1]])
                if unit == 1:
                    changed = bytearray(issued)
                    changed[-1] ^= 1
                    changed[96:128] = hashlib.sha256(changed[:96] + changed[128:]).digest()
                    with self.assertRaises(sqlite3.DatabaseError):
                        connection.execute("SELECT rhx_bulk_inspect_sorted(?)",(bytes(changed),)).fetchone()
                acknowledgement = {"action":"acknowledge_sorted","unit":unit,
                    "request_sha256":inspection["request_sha256"],"response_sha256":inspection["response_sha256"]}
                # This transport-only fixture has no durable source-prefix consumer.
                connection.execute("SELECT rhx_bulk_control(?)",(json.dumps(acknowledgement),)).fetchone()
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


class NativePackedConstructionTests(unittest.TestCase):
    """Real SQLite/native callback boundaries, not a retained-build qualifier."""
    scope = b"packed-loaded-guard"
    binding = b"b" * 32
    batch_bytes = 16 * 1024 * 1024

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="rh-packed-loaded-")
        self.addCleanup(self.temporary.cleanup)
        self.database = Path(self.temporary.name) / "protocol.sqlite3"
        self.connection = None
        self.addCleanup(lambda: self.connection.close() if self.connection is not None else None)
        self.open()
        from research_core.native_store_profile import declared_schema
        self.connection.execute("BEGIN")
        for statement in declared_schema()["main"]:
            self.connection.execute(statement)
        self.call("rhx_bulk_construct", {"action":"prepare","first_page":1})
        self.connection.commit()

    def open(self, memory=512 * 1024 * 1024, *, assembly=None):
        from research_core.native_store import NativeConnection
        if self.connection is not None:
            self.connection.close()
        self.connection = sqlite3.connect(self.database, isolation_level=None)
        NativeConnection(self.connection)
        configuration = {"action":"configure_assembly","memory_bytes":memory,
            "cache_bytes":64 * 1024 * 1024,"packed_target_bytes":4 * 1024 * 1024,
            "max_batch_bytes":type(self).batch_bytes} if assembly is None else dict(assembly)
        self.batch_bytes = configuration["max_batch_bytes"]
        self.assembly_configuration = configuration
        self.call("rhx_bulk_control",configuration)

    def call(self, name, request, body=None):
        arguments = (json.dumps(request,separators=(",",":")),)
        if body is not None:
            arguments += (body,)
        return json.loads(self.connection.execute(
            f"SELECT {name}({','.join('?' for _ in arguments)})",arguments).fetchone()[0])

    def construct(self, action, **fields):
        return self.call("rhx_bulk_construct", {"action":action,"scope":list(self.scope),
            "binding":list(self.binding),**fields})

    def initialize(self, kind="merge_many", **fields):
        if kind == "merge_many":
            fields = {"input_prefixes":[list(prefix) for prefix in (b"a/",b"b/",b"c/")],
                "output_prefix":list(b"out/"),"duplicate_policy":"RequireIdentical",
                "max_cursor_bytes":96 * 1024 * 1024,**fields}
        return self.construct("initialize",initialization={"kind":kind,**fields})

    def admit(self, stream, rows):
        raw = b"".join(struct.pack("<QQ",len(key),len(value)) + key + value for key,value in rows)
        return self.call("rhx_bulk_packed", {"action":"admit","scope":list(self.scope),
            "stream":list(stream),"ordinal":0,"sha256":hashlib.sha256(raw).hexdigest(),
            "records":len(rows),"first_key":list(rows[0][0]),"last_key":list(rows[-1][0])},raw)

    def close_stream(self, stream, records):
        return self.call("rhx_bulk_packed", {"action":"close","scope":list(self.scope),
            "stream":list(stream),"ordinal":int(records > 0),"records":records},b"")

    def step(self):
        return self.construct("step",budget={"max_units":1,"max_millis":1000,
                                              "max_output_bytes":self.batch_bytes})

    def snapshot(self):
        return {table:self.connection.execute(f"SELECT * FROM {table} ORDER BY 1,2").fetchall()
                for table in ("rhx_bulk_cursor","rhx_bulk_packed_input","rhx_bulk_packed_state",
                              "rhx_bulk_packed_output","rhx_bulk_packed_modes","rhx_bulk_work")}

    def rollback(self):
        self.connection.rollback()
        self.call("rhx_bulk_control",{"action":"discard_assembly"})

    def drain(self):
        rows = []
        for (body,) in self.connection.execute("SELECT body FROM rhx_bulk_packed_output ORDER BY seq"):
            offset = 0
            while offset < len(body):
                key_bytes,value_bytes = struct.unpack_from("<QQ",body,offset)
                offset += 16
                rows.append((body[offset:offset + key_bytes],body[offset + key_bytes:offset + key_bytes + value_bytes]))
                offset += key_bytes + value_bytes
            self.assertEqual(offset,len(body))
        # This tiny protocol fixture asserts native queue/cursor atomicity only;
        # RunPump tests separately own fsync/publication of immutable run files.
        self.connection.execute("DELETE FROM rhx_bulk_packed_output")
        return rows

    def seed_merge(self):
        self.connection.execute("BEGIN")
        self.initialize()
        self.admit(b"a/",[(b"a",b"A"),(b"d",b"D")])
        self.admit(b"b/",[(b"a",b"A"),(b"c",b"C")])
        for stream,count in ((b"a/",2),(b"b/",2),(b"c/",0)):
            self.close_stream(stream,count)
        self.connection.commit()

    def test_packed_merge_checkpoint_rollback_and_cold_reopen(self):
        self.seed_merge()
        before = self.snapshot()
        self.connection.execute("CREATE TEMP TRIGGER reject_cursor BEFORE UPDATE ON main.rhx_bulk_cursor "
                                "BEGIN SELECT RAISE(ABORT,'guard cursor persistence failure'); END")
        self.connection.execute("BEGIN")
        with self.assertRaises(sqlite3.DatabaseError):
            self.step()
        self.rollback()
        self.assertEqual(self.snapshot(),before)
        self.connection.execute("DROP TRIGGER reject_cursor")
        self.connection.execute("BEGIN")
        self.step()
        rows = self.drain()
        self.connection.commit()
        self.assertEqual(rows,[(b"a",b"A")])
        self.assertEqual(self.connection.execute("SELECT read_records FROM rhx_bulk_packed_state "
            "WHERE stream IN (?,?) ORDER BY stream",(b"a/",b"b/")).fetchall(),[(1,),(1,)])
        self.open()  # Cold native State and exact same durable protocol database.
        for _ in range(12):
            self.connection.execute("BEGIN")
            result = self.step()
            rows.extend(self.drain())
            self.connection.commit()
            if result["step"]["completed"]:
                break
        else:
            self.fail("tiny loaded merge did not finish")
        self.assertEqual(rows,[(b"a",b"A"),(b"c",b"C"),(b"d",b"D")])
        self.assertEqual(result["state"]["input_consumed"],[2,2,0])
        self.assertEqual(result["state"]["duplicates_collapsed"],1)
        self.assertEqual(self.connection.execute("SELECT count(*) FROM rhx_bulk_packed_input").fetchone()[0],0)
        self.assertEqual(self.connection.execute("SELECT count(*) FROM rhx_bulk_packed_state WHERE batch_binding IS NOT NULL").fetchone()[0],0)
        self.assertEqual(self.connection.execute("SELECT output_closed FROM rhx_bulk_streams WHERE stream=?",(b"out/",)).fetchone()[0],1)
        self._wide_frontier_uses_exact_six_gib_profile()

    def _wide_frontier_uses_exact_six_gib_profile(self):
        import resource
        from research_core.retained_rebuild_runtime import assembly_configuration, resource_plan

        memory_bytes = 6 * 1024 ** 3
        request = {"resources":{"memory_bytes":memory_bytes,"workers":4,"unit_target_ms":1000}}
        plan = resource_plan(request)
        configuration = assembly_configuration(request)
        fan_in = plan["merge_fan_in"]
        self.assertGreaterEqual(fan_in,8)
        self.assertLessEqual(fan_in,16)
        self.assertEqual(configuration["max_batch_bytes"],64 * 1024 * 1024)
        self.scope = b"packed-six-gib-wide-guard"
        self.open(assembly=configuration)
        prefixes = [b"I/" + index.to_bytes(8,"big") + b"/" for index in range(fan_in)]
        key_bytes = 2_000_256 - len(prefixes[0])
        expected_hashes = {}
        expected_run_bytes = 0
        self.connection.execute("BEGIN")
        self.initialize(input_prefixes=[list(prefix) for prefix in prefixes],
            output_prefix=list(b"O/"),duplicate_policy="Reject",max_cursor_bytes=plan["max_cursor_bytes"])
        for index,prefix in enumerate(prefixes):
            rows = [(ordinal.to_bytes(2,"big") + b"\xff" * (key_bytes - 2),ordinal.to_bytes(2,"big"))
                    for ordinal in (index,index + fan_in)]
            for key,_ in rows:
                expected_hashes[int.from_bytes(key[:2],"big")] = hashlib.sha256(key).digest()
            expected_run_bytes += self.admit(prefix,rows)["byte_count"]
            self.close_stream(prefix,2)
        del rows, key
        self.connection.commit()

        # Compare only the small initial cursor and scalar queue metadata. Do not
        # retain copies of every wide body or later expanded cursor in Python.
        initial_cursor = self.connection.execute(
            "SELECT state FROM rhx_bulk_cursor WHERE scope=?",(self.scope,)).fetchone()[0]
        self.assertLess(len(initial_cursor),128 * 1024)

        def counters():
            return self.connection.execute(
                "SELECT stream,next_ordinal,total_records,read_ordinal,read_offset,read_records,"
                "consumed_records,closed,length(last_key),length(batch_binding) "
                "FROM rhx_bulk_packed_state WHERE scope=? ORDER BY stream",(self.scope,)).fetchall()

        initial_counters = counters()
        self.connection.execute("CREATE TEMP TRIGGER reject_wide_cursor BEFORE UPDATE ON main.rhx_bulk_cursor "
                                "BEGIN SELECT RAISE(ABORT,'guard wide cursor persistence failure'); END")
        self.connection.execute("BEGIN")
        # Native diagnostics deliberately exclude arbitrary SQLite prose. Bind
        # this failure to the trigger code and exact cursor UPDATE instead of
        # accepting any DatabaseError (which could hide an admission rejection).
        cursor_query = hashlib.sha256(
            b"UPDATE main.rhx_bulk_cursor SET state=? WHERE scope=? AND binding=?"
        ).hexdigest()
        with self.assertRaises(sqlite3.DatabaseError) as rejected:
            self.step()
        self.assertEqual(str(rejected.exception),
            "native operation=bulk_construct reason=unknown; native SQLite step: "
            f"code={sqlite3.SQLITE_CONSTRAINT} extended={sqlite3.SQLITE_CONSTRAINT_TRIGGER} "
            f"query={cursor_query}")
        self.rollback()
        self.assertEqual(self.connection.execute(
            "SELECT state FROM rhx_bulk_cursor WHERE scope=?",(self.scope,)).fetchone()[0],initial_cursor)
        self.assertEqual(counters(),initial_counters)
        self.assertEqual(self.connection.execute(
            "SELECT count(*) FROM rhx_bulk_packed_input WHERE scope=?",(self.scope,)).fetchone()[0],fan_in)
        self.assertEqual(self.connection.execute(
            "SELECT count(*) FROM rhx_bulk_packed_output WHERE scope=?",(self.scope,)).fetchone()[0],0)
        self.connection.execute("DROP TRIGGER reject_wide_cursor")
        ordinals, observed_hashes = [], {}

        def drain_wide():
            for (body,) in self.connection.execute(
                    "SELECT body FROM rhx_bulk_packed_output WHERE scope=? ORDER BY seq",(self.scope,)):
                offset = 0
                while offset < len(body):
                    length,value_length = struct.unpack_from("<QQ",body,offset)
                    start = offset + 16
                    end = start + length
                    self.assertEqual((length,value_length),(key_bytes,2))
                    self.assertLessEqual(end + value_length,len(body))
                    ordinal = int.from_bytes(body[start:start + 2],"big")
                    self.assertNotIn(ordinal,observed_hashes)
                    self.assertEqual(body.count(b"\xff",start + 2,end),key_bytes - 2)
                    self.assertEqual(body[end:end + value_length],ordinal.to_bytes(2,"big"))
                    digest = hashlib.sha256(memoryview(body)[start:end]).digest()
                    self.assertEqual(digest,expected_hashes[ordinal])
                    ordinals.append(ordinal)
                    observed_hashes[ordinal] = digest
                    offset = end + value_length
                self.assertEqual(offset,len(body))
            self.connection.execute("DELETE FROM rhx_bulk_packed_output WHERE scope=?",(self.scope,))

        for _ in range(fan_in):
            self.connection.execute("BEGIN")
            result = self.step()
            drain_wide()
            self.connection.commit()
            self.assertFalse(result["state"]["complete"])
        self.assertEqual(ordinals,list(range(fan_in)))
        self.assertEqual(result["state"]["input_consumed"],[1] * fan_in)
        self.assertEqual(result["state"]["rows_written"],fan_in)
        self.assertEqual(result["state"]["duplicates_collapsed"],0)
        self.assertEqual(self.connection.execute(
            "SELECT read_records FROM rhx_bulk_packed_state WHERE scope=? ORDER BY stream",
            (self.scope,)).fetchall(),[(1,)] * fan_in)
        frame_length,header = self.connection.execute(
            "SELECT length(state),substr(state,1,24) FROM rhx_bulk_cursor WHERE scope=?",
            (self.scope,)).fetchone()
        magic,kind,reserved = struct.unpack("<8sQQ",header)
        self.assertEqual((magic,kind),(b"RHXCUR03",1))
        self.assertGreater(frame_length - 24,64 * 1024 * 1024)
        self.assertLessEqual(frame_length - 24,reserved)

        # Cold native state, same database, and exactly the original execution
        # profile: increasing the memory allowance is not the positive case.
        self.open(assembly=configuration)
        self.assertEqual(self.assembly_configuration,configuration)
        cold = self.call("rhx_bulk_control",{"action":"assembly_status"})["assembly"]
        self.assertEqual((cold["resident_bytes"],cold["authenticated_bytes"]),(0,0))
        self.assertEqual(cold["memory_bytes"],configuration["memory_bytes"])
        self.assertEqual(cold["cache_limit_bytes"],configuration["cache_bytes"])
        self.assertEqual(cold["callback_limit_bytes"],configuration["memory_bytes"] - configuration["cache_bytes"])
        self.assertEqual(cold["max_batch_bytes"],configuration["max_batch_bytes"])
        self.assertEqual(cold["packed_target_bytes"],configuration["packed_target_bytes"])
        inspected = self.construct("inspect")
        self.assertEqual(inspected["input_consumed"],[1] * fan_in)
        self.assertEqual(inspected["rows_written"],fan_in)
        self.assertEqual(self.connection.execute(
            "SELECT length(state),substr(state,1,24) FROM rhx_bulk_cursor WHERE scope=?",
            (self.scope,)).fetchone(),(frame_length,header))
        for _ in range(fan_in + 1):
            self.connection.execute("BEGIN")
            result = self.step()
            drain_wide()
            self.connection.commit()
            if result["step"]["completed"]:
                break
        else:
            self.fail("wide loaded merge did not finish within its remaining rows and EOF")
        self.assertEqual(ordinals,list(range(2 * fan_in)))
        self.assertEqual(observed_hashes,expected_hashes)
        self.assertEqual(result["state"]["input_consumed"],[2] * fan_in)
        self.assertEqual((result["state"]["rows_written"],result["state"]["duplicates_collapsed"]),(2 * fan_in,0))
        self.assertEqual(self.connection.execute(
            "SELECT count(*) FROM rhx_bulk_packed_input WHERE scope=?",(self.scope,)).fetchone()[0],0)
        self.assertEqual(self.connection.execute(
            "SELECT count(*) FROM rhx_bulk_packed_state WHERE scope=? AND "
            "closed=1 AND batch_binding IS NULL AND consumed_records=total_records",
            (self.scope,)).fetchone()[0],fan_in)
        self.assertEqual(self.connection.execute(
            "SELECT output_closed FROM rhx_bulk_streams WHERE scope=? AND stream=?",
            (self.scope,b"O/")).fetchone()[0],1)
        assembly = self.call("rhx_bulk_control",{"action":"assembly_status"})["assembly"]
        self.assertEqual(assembly["authenticated_bytes"],expected_run_bytes)
        # Linux staging reports KiB. This is the process lifetime peak, including
        # Python, SQLite and native allocations, not a native-only attribution.
        peak_bytes = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
        self.assertGreater(peak_bytes,0)
        self.assertLess(peak_bytes,memory_bytes,"loaded process peak exceeded the admitted 6 GiB profile")

    def test_packed_binding_cold_body_and_closed_request_reject_tampering(self):
        self.seed_merge()
        before = self.snapshot()
        saved = self.connection.execute("SELECT state FROM rhx_bulk_cursor").fetchone()[0]
        magic,kind,reserved = struct.unpack("<8sQQ",saved[:24])
        self.assertEqual((magic,kind),(b"RHXCUR03",1))
        for malformed in (struct.pack("<8sQQ",magic,kind,reserved + 1) + saved[24:],saved[24:]):
            self.connection.execute("BEGIN")
            self.connection.execute("UPDATE rhx_bulk_cursor SET state=?",(malformed,))
            with self.assertRaises(sqlite3.DatabaseError):
                self.construct("inspect")
            self.rollback()
            self.assertEqual(self.snapshot(),before)
        self.connection.execute("BEGIN")
        self.connection.execute("UPDATE rhx_bulk_packed_input SET max_key_bytes=max_key_bytes+1 WHERE stream=?",(b"a/",))
        with self.assertRaises(sqlite3.DatabaseError):
            self.step()
        self.rollback()
        self.assertEqual(self.snapshot(),before)
        self.connection.execute("BEGIN")
        self.connection.execute("UPDATE rhx_bulk_packed_input SET first_key=? WHERE stream=?",(b"x",b"a/"))
        with self.assertRaises(sqlite3.DatabaseError):
            self.step()
        self.rollback()
        self.assertEqual(self.snapshot(),before)
        self.open()
        self.connection.execute("BEGIN")
        body = self.connection.execute("SELECT body FROM rhx_bulk_packed_input WHERE stream=?",(b"a/",)).fetchone()[0]
        self.connection.execute("UPDATE rhx_bulk_packed_input SET body=? WHERE stream=?",(body[:-1] + b"X",b"a/"))
        with self.assertRaises(sqlite3.DatabaseError):
            self.step()
        self.rollback()
        self.assertEqual(self.snapshot(),before)
        self.connection.execute("BEGIN")
        with self.assertRaises(sqlite3.DatabaseError):
            self.admit(b"a/",[(b"z",b"Z")])
        self.rollback()
        self.connection.execute("BEGIN")
        for malformed in ('{"action":"close","action":"close","scope":[1],"stream":[2],"ordinal":0,"records":0}',
                          '{"action":"close","scope":[1],"stream":[2],"ordinal":0.0,"records":0}',
                          '{"action":"close","scope":[1],"stream":[2],"ordinal":0,"records":0,"extra":1}'):
            with self.subTest(request=malformed),self.assertRaises(sqlite3.DatabaseError):
                self.connection.execute("SELECT rhx_bulk_packed(?,?)",(malformed,b"")).fetchone()
        self.rollback()
        self.assertEqual(self.snapshot(),before)

    def test_exact_cursor_envelope_rejects_unreopenable_checkpoint(self):
        self.open(memory=128 * 1024 * 1024)
        self.connection.execute("BEGIN")
        with self.assertRaises(sqlite3.DatabaseError):
            self.initialize("ordinary",input_prefix=[97] * 100000,output_prefix=list(b"out/"))
        self.rollback()
        self.assertIsNone(self.connection.execute("SELECT 1 FROM rhx_bulk_cursor").fetchone())
        self.connection.execute("BEGIN")
        self.initialize("ordinary",input_prefix=list(b"in/"),output_prefix=list(b"out/"))
        self.step()  # Native ordinary initialization consumes no input row.
        value = json.dumps([[97],[255] * 66000],separators=(",",":")).encode()
        self.connection.execute("INSERT INTO rhx_bulk_work VALUES(?,?,?)",(self.scope,b"in/a",value))
        self.connection.commit()
        before = self.snapshot()
        self.connection.execute("BEGIN")
        with self.assertRaises(sqlite3.DatabaseError):
            self.step()  # Legal singleton row, but this profile cannot reopen its JSON cursor.
        self.rollback()
        self.assertEqual(self.snapshot(),before)
        saved = self.connection.execute("SELECT state FROM rhx_bulk_cursor").fetchone()[0]
        self.assertEqual(struct.unpack("<8sQQ",saved[:24]),(b"RHXCUR03",0,0))
        bound = (64 * 1024 * 1024 - 3 * self.batch_bytes) // 64
        self.assertLess(len(saved) - 24,bound)
        self.connection.execute("UPDATE rhx_bulk_cursor SET state=?",(saved + b" " * (24 + bound - len(saved)),))
        self.construct("inspect")
        self.connection.execute("UPDATE rhx_bulk_cursor SET state=?",(saved + b" " * (24 + bound + 1 - len(saved)),))
        with self.assertRaises(sqlite3.DatabaseError):
            self.construct("inspect")
        self.connection.execute("UPDATE rhx_bulk_cursor SET state=?",(saved,))
        self.open()  # Larger declared execution profile resumes the same legal scientific row.
        self.connection.execute("BEGIN")
        self.step()
        self.connection.commit()
        self.open()
        self.assertEqual(self.construct("inspect")["rows"],1)
