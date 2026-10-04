"""Staging-only compiled packing comparison; no runtime selection or migration.

The single-threaded C++ kernel receives validated typed keys and Python-owned
canonical value widths. Python still normalizes final pages, checks exact bytes,
seals/authenticates objects and owns the unchanged transaction and retirement.
"""
from __future__ import annotations

from collections import Counter
import ctypes
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from types import MappingProxyType, SimpleNamespace
import unittest
from unittest import mock

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for location in (PACKAGE_ROOT, TEST_ROOT):
    if str(location) not in sys.path:
        sys.path.insert(0, str(location))

import test_owner_content_layout_prototype as layout_fixture
from research_core import owner_content_access, owner_content_pages
from research_core.operation_timing import capture_operation_timing

_MAGIC = 0x31504B4E
_MAX_BYTES = 64 * 1024 * 1024
_MAX_ROWS = 100000
_U64 = struct.Struct("<Q")


class _NativePacking:
    """One ctypes call per finite packing pass, never per key or row."""

    def __init__(self, path):
        self.library = ctypes.CDLL(str(path))
        self.call = self.library.rh_pack
        self.call.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p,
                              ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t))
        self.call.restype = ctypes.c_int

    @staticmethod
    def _encode(engine, rows, kind):
        leaf = kind == "range-cell"
        if kind not in ("range-cell", "range-branch"):
            raise ValueError("native packing fixture has an unselected kind")
        if len(rows) > _MAX_ROWS:
            raise ValueError("native packing fixture exceeds its bounded row envelope")
        components, component_ids, encoded_rows, membership_lengths = [], {}, [], {}
        for item in rows:
            if not isinstance(item, dict) or set(item) != ({"key", "value"} if leaf else engine._SUMMARY):
                raise engine.integrity_error("owner content pages: compact input shape differs")
            keys = [engine._page_key(item["key"])] if leaf else [engine._page_key(item[name]) for name in ("first", "last")]
            static = (3 + engine._compact_value_size(item["value"], membership_lengths) if leaf else
                      8 + sum(len(owner_content_pages.canonical_json_bytes(item[name]))
                              for name in engine._CHILD_FIELDS if name not in {"first", "last"}))
            row = [static, len(keys)]
            for key in keys:
                row.append(len(key))
                for part in key:
                    token = (type(part), part)
                    identifier = component_ids.get(token)
                    if identifier is None:
                        identifier = len(components)
                        component_ids[token] = identifier
                        # Strict encoding retains the ordinary lone-surrogate
                        # error; arbitrary-size validated ints remain decimal.
                        raw = part.encode("utf-8") if type(part) is str else str(part).encode("ascii")
                        components.append(struct.pack("<QQ", int(type(part) is int), len(raw)) + raw)
                    row.append(identifier)
            encoded_rows.append(struct.pack("<" + "Q" * len(row), *row))
        raw = b"".join((struct.pack("<QQQQQ", _MAGIC, int(leaf), engine.page_bytes,
                                  len(components), len(rows)), *components, *encoded_rows))
        if len(raw) > _MAX_BYTES:
            raise ValueError("native packing fixture exceeds its bounded byte envelope")
        return raw

    def _invoke(self, raw, rows, metrics=None):
        # ctypes retains the byte object's lifetime for this call. No buffer
        # pointer or Python-owned value is retained by the library afterward.
        output = ctypes.create_string_buffer(8 + 32 * rows)
        used = ctypes.c_size_t()
        entered = time.perf_counter() if metrics is not None else None
        code = self.call(raw, len(raw), output, len(output), ctypes.byref(used))
        if metrics is not None:
            metrics["native_call_wall_seconds"] += time.perf_counter() - entered
        if code == 2:
            raise ValueError("owner content pages: routing key exceeds page capacity")
        if code != 0 or used.value < 8 or used.value > len(output):
            raise ValueError("native packing fixture rejected its binary envelope")
        return output.raw[:used.value]

    @staticmethod
    def _decode(engine, rows, kind, raw):
        count = _U64.unpack_from(raw)[0]
        if len(raw) != 8 + 32 * count or count > len(rows):
            raise engine.integrity_error("native packing fixture result coverage differs")
        groups, expected_start = [], 0
        for ordinal in range(count):
            start, length, width, size = struct.unpack_from("<QQQQ", raw, 8 + 32 * ordinal)
            if start != expected_start or not length or start + length > len(rows) or size > engine.page_bytes:
                raise engine.integrity_error("native packing fixture group bounds differ")
            group = rows[start:start + length]
            key = group[0]["key"] if kind == "range-cell" else group[0]["first"]
            if width > len(key):
                raise engine.integrity_error("native packing fixture prefix bounds differ")
            # _compact_payload owns the final actual-byte == predicted-size
            # check; all unmodified sealing, reference and hash checks follow.
            groups.append((group, SimpleNamespace(prefix=tuple(key[:width]), size=size)))
            expected_start += length
        if expected_start != len(rows):
            raise engine.integrity_error("native packing fixture omitted rows")
        return groups

    def groups(self, engine, items, kind, metrics=None):
        started = time.perf_counter() if metrics is not None else None
        rows = list(items)
        raw = self._encode(engine, rows, kind)
        entered = time.perf_counter() if metrics is not None else None
        result = self._invoke(raw, len(rows), metrics)
        returned = time.perf_counter() if metrics is not None else None
        groups = self._decode(engine, rows, kind, result)
        if metrics is not None:
            finished = time.perf_counter()
            metrics["packing_passes"] += 1
            metrics["input_rows"] += len(rows)
            metrics["input_transport_bytes"] += len(raw)
            metrics["output_transport_bytes"] += len(result)
            metrics["largest_pass_rows"] = max(metrics["largest_pass_rows"], len(rows))
            metrics["largest_input_transport_bytes"] = max(metrics["largest_input_transport_bytes"], len(raw))
            metrics["largest_output_transport_bytes"] = max(metrics["largest_output_transport_bytes"], len(result))
            metrics["wrapper_inclusive_wall_seconds"] += finished - started
            metrics["validation_encoding_wall_seconds"] += entered - started
            metrics["native_call_and_buffer_wall_seconds"] += returned - entered
            metrics["group_reconstruction_wall_seconds"] += finished - returned
        return groups


class _NativePackingIndex(owner_content_pages.OccurrenceIndex):
    def __init__(self, packed, native, metrics=None):
        super().__init__(packed, page_bytes=4096, compact_page_keys=True,
                         cache_items_limit=1024, cache_bytes_limit=8 * 1024 * 1024)
        self.native, self.native_metrics = native, metrics

    def _compact_groups(self, items, kind):
        # Bootstrap's streaming/memory contract is unchanged. The measured
        # finite incremental passes are explicitly bounded test inputs.
        if self._bootstrap_scratch is not None:
            yield from super()._compact_groups(items, kind)
        else:
            yield from self.native.groups(self, items, kind, self.native_metrics)


class NativePackingPrototypeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if sys.platform != "linux":
            raise RuntimeError("native packing prototype builds and executes only on Linux staging")
        compiler = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
        if compiler is None:
            raise RuntimeError("staging native packing fixture requires an existing C++ compiler")
        cls.scratch = tempfile.TemporaryDirectory(prefix="rh-native-packing-")
        cls.addClassCleanup(cls.scratch.cleanup)
        library = Path(cls.scratch.name) / "native-packing.so"
        started = time.perf_counter()
        compiled = subprocess.run([compiler, "-std=c++17", "-O3", "-DNDEBUG", "-shared", "-fPIC",
            str(TEST_ROOT / "native_packing_prototype.cpp"), "-o", str(library)],
            capture_output=True, text=True, timeout=90, check=False)
        cls.compile_wall_seconds = time.perf_counter() - started
        if compiled.returncode:
            raise RuntimeError("native packing fixture compilation failed: " + compiled.stderr[-4000:])
        started = time.perf_counter()
        cls.native = _NativePacking(library)
        cls.load_wall_seconds = time.perf_counter() - started

    def _index(self, connection, descriptor=None, *, native=False, metrics=None):
        index = layout_fixture.OwnerContentLayoutPrototypeTests._index(connection, descriptor)
        if native:
            index._engine = _NativePackingIndex(index._engine.packed, self.native, metrics)
        return index

    def test_native_packing_guards(self):
        fixture = layout_fixture.OwnerContentLayoutPrototypeTests()
        connection = fixture._connection()
        try:
            original = self._index(connection)._engine
            candidate = self._index(connection, native=True)._engine

            def compare(items, kind="range-cell", capacity=4096):
                original.page_bytes = candidate.page_bytes = capacity
                expected = list(original._compact_groups(items, kind))
                observed = list(candidate._compact_groups(items, kind))
                self.assertEqual([(g, tuple(s.prefix), s.size) for g, s in observed],
                                 [(g, tuple(s.prefix), s.size) for g, s in expected])
                for group, state in observed:
                    self.assertEqual(candidate._compact_payload(kind, group, prepared=state),
                                     original._compact_payload(kind, group))
                return observed

            def item(key, value=None):
                return {"key": key, "value": {"inline": {"present": True}} if value is None else value}

            # Component strings include every short/control escape, non-ASCII,
            # astral Unicode, combining sequences, valid empty strings and NUL.
            parts = ("", "1", 1, 0, 9, 10, 99, 100, 2 ** 200 + 7,
                     'Straße İ Σ 😀 e\u0301 " \\ \x00\b\t\n\f\r' + "".join(chr(i) for i in range(32)))
            compare([])
            compare([item([])])
            compare([item([part]) for part in parts])
            compare([item(["a"]), item(["a", ""]), item(["a", "", 0]), item(["b"])])
            domain = MappingProxyType({True: MappingProxyType({"sequence": ("Σ", 2 ** 80)})})
            compare([item(["domain", i], {"inline": {"chunk": value}}) for i, value in enumerate(
                (domain, {True: ("Σ", -0.0, -(2 ** 80))}, ("a", 1.25, 1e-100), {"nested": []}))])
            many = [item(["shared" * 15, ordinal // 50, ordinal], {"inline": {"present": bool(ordinal % 2)}})
                    for ordinal in range(180)] + [item(["collapsed", ordinal]) for ordinal in range(30)]
            for capacity in (256, 511, 1024, 4096):
                compare(many, capacity=capacity)
            branches = [{"digest": f"{ordinal:064x}", "kind": "range-cell", "count": ordinal + 1,
                "first": ["a", ordinal, "😀"], "last": ["a", ordinal + 1], "height": 0, "used_bytes": 4096}
                for ordinal in range(30)]
            compare(branches, "range-branch", 512)
            compare(branches, "range-branch", 4096)
            # Odd equal-sized tail has two equal-distance choices: earliest wins.
            equal = [item([]) for _ in range(11)]
            capacity = original._compact_payload("range-cell", equal[:3])[1]
            groups = compare(equal, capacity=capacity)
            self.assertEqual([len(group) for group, _state in groups][-2:], [2, 3])
            one = [item(["exact", 2 ** 200])]
            capacity = original._compact_payload("range-cell", one)[1]
            compare(one, capacity=capacity)
            for engine in (original, candidate):
                engine.page_bytes = capacity - 1
                with self.assertRaisesRegex(ValueError, "routing key exceeds page capacity"):
                    list(engine._compact_groups(one, "range-cell"))
            class IntegerSubclass(int):
                pass
            class StringSubclass(str):
                pass
            for bad in (True, -1, 1.0, IntegerSubclass(1), StringSubclass("a")):
                for engine in (original, candidate):
                    with self.assertRaisesRegex(ValueError, "page key has invalid components"):
                        list(engine._compact_groups([item([bad])], "range-cell"))
            for malformed in ({"key": []}, {"key": [], "value": {}, "extra": 1}):
                for engine in (original, candidate):
                    with self.assertRaisesRegex(ValueError, "compact input shape differs"):
                        list(engine._compact_groups([malformed], "range-cell"))
            for invalid in (float("nan"), float("inf"), "\ud800"):
                for engine in (original, candidate):
                    with self.assertRaises((ValueError, UnicodeEncodeError)):
                        list(engine._compact_groups([item(["invalid"], {"inline": {"chunk": invalid}})], "range-cell"))
            for engine in (original, candidate):
                with self.assertRaises(UnicodeEncodeError):
                    list(engine._compact_groups([item(["\ud800"])], "range-cell"))
            original.page_bytes = candidate.page_bytes = 4096
            raw = self.native._encode(original, [item(["valid", 2 ** 100])], "range-cell")
            for malformed in (b"", raw[:-1], raw + b"x", b"\x00" * 40,
                              struct.pack("<QQQQQ", _MAGIC, 1, 4096, 0, _MAX_ROWS + 1)):
                with self.assertRaisesRegex(ValueError, "binary envelope"):
                    self.native._invoke(malformed, 1)
            with self.assertRaisesRegex(ValueError, "binary envelope"):
                self.native._invoke(raw, 0)  # Correct result cannot fit this output buffer.
            groups = self.native.groups(candidate, [item(["checked"])], "range-cell")
            group, state = groups[0]
            with self.assertRaisesRegex(ValueError, "compact size accounting differs"):
                candidate._compact_payload("range-cell", group,
                    prepared=SimpleNamespace(prefix=state.prefix, size=state.size + 1))

            # Full engine parity covers normal commit/retirement, old-cut
            # current queries and rollback; source audit is ordinary Python.
            inventory = fixture._inventory(4)
            connection.execute("BEGIN")
            descriptor = self._index(connection).bootstrap(inventory)
            connection.commit()
            before = fixture._rows(connection)
            addition = fixture._source(512, 9,
                layout_fixture.cost_fixture.OrdinarySaveCostDiagnosticsTests._workload_text(512, 1842))
            delta = owner_content_access.OwnerContentDelta(added_current=(addition,), added_retained=(addition,))
            expected_inventory = inventory + (("retained_history", addition), ("current_at_cut", addition))
            baseline = None
            for native in (False, True):
                connection.execute("BEGIN")
                after = self._index(connection, descriptor, native=native).apply_delta(delta)
                actual = after, fixture._rows(connection)
                if baseline is None:
                    baseline = actual
                else:
                    self.assertEqual(actual, baseline)
                fixture._assert_oracles(connection, after, expected_inventory)
                fixture._query_readback(connection, after, expected_inventory)
                fixture._assert_historical_current(connection, after, expected_inventory, 8004)
                connection.rollback()
                self.assertEqual(fixture._rows(connection), before)
            # A late wrapper failure cannot publish a partially packed root.
            connection.execute("BEGIN")
            index = self._index(connection, descriptor, native=True)
            owner, completed = self.native.groups, []
            def fail_later(*args, **kwargs):
                if completed:
                    raise ValueError("injected native packing failure")
                result = owner(*args, **kwargs)
                completed.append(True)
                return result
            with mock.patch.object(self.native, "groups", side_effect=fail_later), self.assertRaisesRegex(ValueError, "injected native"):
                index.apply_delta(delta)
            self.assertEqual(len(completed), 1)
            connection.rollback()
            self.assertEqual(fixture._rows(connection), before)
            self.assertEqual(index._engine._pending, {})
            self.assertEqual(len(index._engine._cache), 0)
        finally:
            connection.close()

    def test_native_packing_cost(self):
        """Serial A/B/B/A on identical complete index transactions, no pooling."""
        fixture = layout_fixture.OwnerContentLayoutPrototypeTests()
        inventory = fixture._inventory(64)
        seed = fixture._connection()
        try:
            seed.execute("BEGIN")
            original = self._index(seed).bootstrap(inventory)
            seed.commit()
            rows = fixture._rows(seed)
        finally:
            seed.close()
        addition = fixture._source(512, 9,
            layout_fixture.cost_fixture.OrdinarySaveCostDiagnosticsTests._workload_text(512, 1842))
        revision = fixture._source(512, 10, addition.fields["root"]["content"].replace("assumptions", "assumptioΩs", 1))
        first_inventory = inventory + (("retained_history", addition), ("current_at_cut", addition))
        second_inventory = tuple((selected, source) for selected, source in first_inventory
            if not (selected == "current_at_cut" and source is addition)) + (
                ("retained_history", revision), ("current_at_cut", revision))
        cases = (("new_owner", owner_content_access.OwnerContentDelta(
                    added_current=(addition,), added_retained=(addition,)), first_inventory),
                 ("small_revision", owner_content_access.OwnerContentDelta(removed_current=(addition,),
                    added_current=(revision,), added_retained=(revision,)), second_inventory))
        reports, expected = [], {}

        def connection_from_seed():
            connection = fixture._connection()
            connection.executemany("INSERT INTO owner_content_index_node VALUES (?,?,?)", rows)
            connection.commit()
            self.assertEqual(fixture._rows(connection), rows)
            return connection

        for ordinal, native in enumerate((False, True, True, False)):
            connection = connection_from_seed()
            try:
                descriptor = original
                report = {"arm_ordinal": ordinal, "native_packing": int(native), "owner_count": 64,
                    "same_starting_rows": 1, "incoming_utf8_bytes": len(addition.fields["root"]["content"].encode("utf-8"))}
                for name, delta, expected_inventory in cases:
                    started, cpu = time.perf_counter(), time.process_time()
                    connection.execute("BEGIN")
                    index = self._index(connection, descriptor, native=native)
                    descriptor = index.apply_delta(delta)
                    connection.commit()
                    wall, process_cpu = time.perf_counter() - started, time.process_time() - cpu
                    final_rows = fixture._rows(connection)
                    if ordinal == 0:
                        expected[name] = descriptor, final_rows
                    else:
                        self.assertEqual((descriptor, final_rows), expected[name])
                    fixture._assert_oracles(connection, descriptor, expected_inventory)
                    fixture._query_readback(connection, descriptor, expected_inventory)
                    fixture._assert_historical_current(connection, descriptor, expected_inventory, 8064)
                    report[name] = {"wall_seconds_including_begin_commit": wall,
                        "process_cpu_seconds": process_cpu, "same_root_rows_storage_and_counts": 1,
                        "independent_source_query_graph_oracles": 1, "held_cut_current_equal": 1,
                        "page_loads": index.node_reads, "pages_written": index.nodes_written,
                        "storage": fixture._storage(final_rows)}
                import resource
                report["process_high_water_rss_bytes_after_arm_oracles"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
                reports.append(report)
            finally:
                connection.close()

        # Attribution is a separate replay. Per-pass clocks and owner timing
        # scopes never perturb the main four transaction-time comparisons.
        attribution = {}
        for native in (False, True):
            connection = connection_from_seed()
            try:
                descriptor, selected = original, {}
                for name, delta, _expected_inventory in cases:
                    metrics = Counter()
                    started, cpu = time.perf_counter(), time.process_time()
                    connection.execute("BEGIN")
                    index = self._index(connection, descriptor, native=native, metrics=metrics)
                    with capture_operation_timing() as timing:
                        descriptor = index.apply_delta(delta)
                    connection.commit()
                    selected[name] = {"instrumented_wall_seconds": time.perf_counter() - started,
                        "instrumented_process_cpu_seconds": time.process_time() - cpu,
                        "owner_stage_timings": timing.snapshot()}
                    if native:
                        selected[name]["packing_attribution"] = dict(metrics)
                        self.assertGreater(metrics["packing_passes"], 0)
                    self.assertEqual((descriptor, fixture._rows(connection)), expected[name])
                attribution["native" if native else "original"] = selected
            finally:
                connection.close()
        reports[-1]["separate_attribution_replay"] = attribution
        reports[-1]["compile_wall_seconds_outside_saves"] = self.compile_wall_seconds
        reports[-1]["library_load_wall_seconds_outside_saves"] = self.load_wall_seconds
        print("RH_INDEX_NATIVE_PACKING_COST=" + json.dumps({"measurements": reports, "limits": [
            "Test-only single-threaded C++ kernel; no production runtime, storage profile, page size or database schema changes.",
            "Original/native/native/original arms start from identical64-owner synthetic roots and stored rows; same incoming bytes and exact outputs required.",
            "Main timers include BEGIN, index open, complete apply_delta, native marshalling/call/reconstruction when selected, retirement and COMMIT.",
            "No worker pool, persistent bridge or parallel coordinator improvement is combined with this comparison.",
            "This compares native packing plus its batch representation: typed components are interned across a pass instead of previous-key width reuse. It does not isolate language alone.",
            "Python retains input shape/key validation, domain value normalization, final canonical encoding and exact-size verification, sealing and authentication.",
            "Kernel computes typed prefix/canonical key widths, row profiles, greedy groups and identical last-two-group balancing in one call per finite pass.",
            "Main four arms contain no new per-pass instrumentation; separate replay reports inclusive owner stages and wrapper/call attribution.",
            "Native-call-only timing includes FFI, not buffer allocation/copy. Separate call-and-buffer timing is inclusive; wrapper total also includes Python validation/encoding/reconstruction.",
            "Do not add inclusive stage parents and children. Exact roots, compressed rows, lifetime counts and query/history/source oracles are mandatory.",
            "The shared library is compiled and loaded once outside save timings; both costs are separately reported. No fresh bridge startup is simulated.",
            "Finite incremental packing passes are materialized;64MiB input/100000-row fixture bounds are not aggregate Python/native RSS bounds. Streaming bootstrap stays Python.",
            "Linux process high-water RSS after each arm includes compilation setup, earlier arms and oracles; it is not incremental arm peak. Largest-pass transport metrics are separate replay only.",
            "This is full index transaction cost on in-memory SQLite, not full Store/Host dispatch, disk latency or measured production speedup.",
            "ABBA gives two samples per mode/case, not a confidence interval or broad hardware claim; slower results still pass if semantics match.",
            "Native in-process crash containment and production packaging/lifecycle are not qualified; artifacts are temporary staging fixture products only.",
        ]}, sort_keys=True), flush=True)
