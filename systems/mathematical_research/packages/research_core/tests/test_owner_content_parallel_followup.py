"""Separate staging-only pool-startup and admitted-edge reuse counterfactuals.

No runtime selector changes. The original refined parallel prototype remains
the control, and the ordinary serial engine supplies exact physical oracles.
"""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
from queue import Empty
import statistics
import sys
import time
import unittest
from unittest import mock

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for location in (PACKAGE_ROOT, TEST_ROOT):
    if str(location) not in sys.path:
        sys.path.insert(0, str(location))

import test_owner_content_parallel_prototype as prototype
from research_core import owner_content_access, owner_content_pages
from research_core.operation_timing import capture_operation_timing
from research_core.owner_content_storage import encode_page_bytes, frame_page_lifetime

layout_fixture = prototype.layout_fixture


def _announce_ready(queue, gate):
    """Spawn initializer: announce import/process readiness, then await peers."""
    queue.put((os.getpid(), prototype._resources()))
    gate.wait()


def _ready_ping():
    return os.getpid()


class _ReadyPool(prototype._LeafPool):
    """All workers cross a data-free readiness barrier before returning."""

    def __init__(self, workers=4):
        if workers not in (1, 2, 4):
            raise ValueError("unselected worker count")
        context = multiprocessing.get_context("spawn")
        self.workers, self.counts, self.by_pid, self.closed = workers, Counter(), {}, False
        self._ready_queue, self._ready_gate = context.Queue(), context.Event()
        self.ready_pids = set()
        self.executor = ProcessPoolExecutor(max_workers=workers, mp_context=context,
            initializer=_announce_ready, initargs=(self._ready_queue, self._ready_gate))
        try:
            futures = [self.executor.submit(_ready_ping) for _ in range(workers)]
            deadline = time.monotonic() + 60
            while len(self.ready_pids) < workers:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AssertionError("fixture pool did not reach its bounded readiness barrier")
                try:
                    pid, resources = self._ready_queue.get(timeout=min(1, remaining))
                    self.ready_pids.add(pid)
                    self.by_pid[pid] = resources
                except Empty:
                    for future in futures:
                        if future.done():
                            future.result()  # Surface a failed initializer immediately.
            self._ready_gate.set()
            for future in futures:
                future.result(timeout=max(1, deadline - time.monotonic()))
            # Initializer PIDs, not ping PIDs, prove all workers exist: one
            # worker is allowed to execute several trivial ping tasks.
            if len(self.ready_pids) != workers:
                raise AssertionError("pool readiness coverage differs")
        except BaseException:
            self.close()
            raise

    def close(self):
        if not self.closed:
            self._ready_gate.set()  # Never strand successful peers on failure.
            try:
                super().close()
            finally:
                self._ready_queue.close()
                self._ready_queue.join_thread()


class _AdmissionReuseIndex(prototype._ParallelLeafIndex):
    """Test-local single-fact alternative to repeating admitted edge decoding.

The control calls the unchanged prepare routine. The candidate differs only in
using an admission-earned immutable fact when the original persisted/basic/raw
conditions still hold. Facts live inside the same bounded object cache record.
"""

    def __init__(self, packed, pool, *, reuse):
        super().__init__(packed, pool)
        self.reuse, self.phase, self.detail = reuse, "other", Counter()

    @contextmanager
    def _measuring(self, label):
        previous, self.phase = self.phase, label
        wall, cpu = time.perf_counter(), time.process_time()
        try:
            yield
        finally:
            self.detail[label + "_calls"] += 1
            self.detail[label + "_wall_seconds"] += time.perf_counter() - wall
            self.detail[label + "_cpu_seconds"] += time.process_time() - cpu
            self.phase = previous

    def _object_references(self, digest, kind):
        label = {"admission": "admission_edges", "prepare": "prepare_edges",
                 "retirement": "retirement_edges"}.get(self.phase, "other_edges")
        with self._measuring(label):
            return super()._object_references(digest, kind)

    def _node(self, root, scope, *, children=True):
        # Root/sibling-summary validation at the end of admission is separate
        # from the node validation included inside admission edge derivation.
        if self.phase == "admission":
            with self._measuring("admission_root_nodes"):
                return super()._node(root, scope, children=children)
        return super()._node(root, scope, children=children)

    def _lifetime_references(self, digest, kind, stored):
        with self._measuring("lifetime_lookup"):
            # _object_references must still attribute a cold fallback to the
            # retirement phase, not to the inclusive lookup wrapper.
            with self._phase_only("retirement"):
                return super()._lifetime_references(digest, kind, stored)

    @contextmanager
    def _phase_only(self, label):
        previous, self.phase = self.phase, label
        try:
            yield
        finally:
            self.phase = previous

    def _admit(self, scope, result, expected_job, events):
        with self._measuring("admission"):
            pages = super()._admit(scope, result, expected_job, events)
            if self.reuse and result[1] is not None:
                with self._measuring("fact_attachment"):
                    for digest, raw in result[2]:
                        pending = self._pending.get(digest)
                        if pending is None or pending[1] != raw:
                            raise self.integrity_error("admitted fact pending bytes differ")
                        kind = pending[0]["kind"]
                        resident = self._cache.get(("object", digest, kind))
                        # Do not redo validation merely to seed facts, and do
                        # not charge before compact logical expansion: its
                        # arithmetic relies on the original physical extent.
                        if resident is None:
                            self.detail["fact_not_resident"] += 1
                            continue
                        record = resident[0]
                        if not record.basic or record.logical_body is None:
                            self.detail["fact_not_validated"] += 1
                            continue
                        if getattr(record, "admission_fact", None) is not None:
                            continue
                        references = tuple(pending[2])
                        record.admission_fact = raw, references
                        charge = len(raw) + len(owner_content_pages.canonical_json_bytes(references))
                        record.cache_size += charge
                        self._remember(("object", digest, kind), record, record.cache_size)
                        self.detail["facts_attached"] += 1
                        self.detail["fact_encoded_bytes_charged"] += charge
            return pages

    def prepare_lifetime_reuse(self):
        with self._measuring("prepare"):
            if not self.reuse:
                return super().prepare_lifetime_reuse()
            # Exact current PageTree.prepare_lifetime_reuse, with only the
            # byte-bound admitted-fact choice below replacing edge rederivation.
            # This is a closed experimental copy, not a second runtime owner.
            if not self.packed.current_root_storage:
                return
            for key in tuple(self._cache):
                if key[0] != "object":
                    continue
                record = self._cached(key)
                if record is None or not record.basic or not record.newly_persisted:
                    continue
                _, digest, kind = key
                self.detail["prepare_eligible_objects"] += 1
                raw = (owner_content_pages._native_json_bytes if record.native_json
                       else owner_content_pages.canonical_json_bytes)(record.body)
                if hashlib.sha256(raw).hexdigest() != digest:
                    raise self.integrity_error("owner content pages: lifetime reuse body changed")
                fact, pending = getattr(record, "admission_fact", None), self._pending.get(digest)
                if (type(fact) is tuple and len(fact) == 2 and type(fact[0]) is bytes
                        and type(fact[1]) is tuple and fact[0] == raw
                        and pending is not None and pending[1] == raw and pending[2] == fact[1]):
                    references = fact[1]
                    self.detail["prepare_fact_hits"] += 1
                else:
                    self.detail["prepare_fact_fallbacks"] += 1
                    references = self._object_references(digest, kind)
                previous = self._cache.pop(key, None)
                if previous is not None:
                    self._cache_bytes -= previous[1]
                self._remember(("lifetime", digest, kind), (raw, references),
                    len(raw) + len(owner_content_pages.canonical_json_bytes(references)))
            for key in tuple(self._cache):
                if key[0] != "lifetime":
                    self._cache_bytes -= self._cache.pop(key)[1]
            self._pending.clear()

    def replace_live_root(self, old_root, new_root):
        with self._measuring("retirement"):
            return super().replace_live_root(old_root, new_root)


class ParallelFollowupTests(unittest.TestCase):
    @staticmethod
    def _seed(owners=64):
        fixture = layout_fixture.OwnerContentLayoutPrototypeTests()
        inventory = fixture._inventory(owners)
        connection = fixture._connection()
        try:
            connection.execute("BEGIN")
            original = fixture._index(connection).bootstrap(inventory)
            connection.commit()
            return fixture, inventory, original, fixture._rows(connection)
        finally:
            connection.close()

    @staticmethod
    def _cases(fixture, inventory):
        previous = inventory[0][1]
        addition = fixture._source(512, 9,
            layout_fixture.cost_fixture.OrdinarySaveCostDiagnosticsTests._workload_text(512, 1842))
        revision = fixture._source(0, 9,
            previous.fields["root"]["content"].replace("assumptions", "assumptioΩs", 1))
        return tuple((name, owner_content_access.OwnerContentDelta(
            removed_current=(previous,) if replacing else (), added_current=(source,), added_retained=(source,)),
            tuple((selection, old) for selection, old in inventory
                if not (replacing and selection == "current_at_cut" and old is previous))
                + (("retained_history", source), ("current_at_cut", source)))
            for name, source, replacing in (("new_owner", addition, False), ("small_revision", revision, True)))

    @staticmethod
    def _reset(fixture, rows):
        connection = fixture._connection()
        connection.executemany("INSERT INTO owner_content_index_node VALUES (?,?,?)", rows)
        connection.commit()
        if fixture._rows(connection) != rows:
            raise AssertionError("starting rows differ")
        return connection

    def _oracles(self, fixture, connection, descriptor, expected_inventory):
        fixture._assert_oracles(connection, descriptor, expected_inventory)
        fixture._query_readback(connection, descriptor, expected_inventory)
        fixture._query_readback(connection, descriptor, expected_inventory, cut=8064)
        fixture._assert_historical_current(connection, descriptor, expected_inventory, 8064)

    def _controls(self, fixture, original, rows, cases):
        controls = {}
        for name, delta, expected in cases:
            connection = self._reset(fixture, rows)
            try:
                connection.execute("BEGIN")
                index = fixture._index(connection, original)
                after = index.apply_delta(delta)
                final_rows = fixture._rows(connection)
                self._oracles(fixture, connection, after, expected)
                self.assertNotIn(original["root"]["digest"], {row[0] for row in final_rows})
                connection.rollback()
                self.assertEqual(fixture._rows(connection), rows)
                controls[name] = after, final_rows
            finally:
                connection.close()
        return controls

    @staticmethod
    def _index(fixture, connection, original, pool, reuse=None):
        index = fixture._index(connection, original)
        if reuse is not None:
            index._engine = _AdmissionReuseIndex(index._engine.packed, pool, reuse=reuse)
        elif pool is not None:
            index._engine = prototype._ParallelLeafIndex(index._engine.packed, pool)
        return index

    def _sample(self, fixture, original, rows, delta, expected, *, pool_mode, reuse=None):
        connection, pool = self._reset(fixture, rows), None
        child_before = prototype._resources(children=True)
        try:
            started, cpu = time.perf_counter(), time.process_time()
            if pool_mode == "cold":
                pool = prototype._LeafPool(4)
            elif pool_mode == "ready":
                pool = _ReadyPool(4)
            elif pool_mode != "serial":
                raise ValueError("unselected pool mode")
            setup_wall, setup_cpu = time.perf_counter() - started, time.process_time() - cpu
            ready_count = len(pool.ready_pids) if isinstance(pool, _ReadyPool) else 0
            started, cpu = time.perf_counter(), time.process_time()
            with capture_operation_timing() as timing:
                connection.execute("BEGIN")
                index = self._index(fixture, connection, original, pool, reuse)
                after = index.apply_delta(delta)
                connection.commit()
            write_wall, write_cpu = time.perf_counter() - started, time.process_time() - cpu
            started, cpu = time.perf_counter(), time.process_time()
            if pool is not None:
                pool.close()
            shutdown_wall, shutdown_cpu = time.perf_counter() - started, time.process_time() - cpu
            child_after = prototype._resources(children=True)
            self.assertEqual((after, fixture._rows(connection)), expected)
            self.assertFalse(index._engine._pending)
            self.assertFalse(index._engine._cache)
            self.assertEqual(index._engine._cache_bytes, 0)
            report = {
                "setup_ready_wall_seconds": setup_wall, "setup_parent_cpu_seconds": setup_cpu,
                "transaction_wall_seconds": write_wall, "transaction_parent_cpu_seconds": write_cpu,
                "shutdown_wall_seconds": shutdown_wall, "shutdown_parent_cpu_seconds": shutdown_cpu,
                "full_total_wall_seconds": setup_wall + write_wall + shutdown_wall,
                "full_parent_cpu_seconds": setup_cpu + write_cpu + shutdown_cpu,
                "reaped_child_cpu_seconds": child_after["cpu_seconds"] - child_before["cpu_seconds"],
                "child_resource_supported": child_after["supported"], "ready_processes": ready_count,
                "same_root_rows_bytes_counts": 1, "operation_cache_cleared": 1,
                "page_loads_parent": index.node_reads, "pages_written_parent": index.nodes_written,
                "peak_cache_items": index._engine.peak_cache_items,
                "peak_cache_encoded_bytes": index._engine.peak_cache_bytes,
                "owner_stages_parent_only": timing.snapshot(),
            }
            report["full_aggregate_cpu_seconds"] = report["full_parent_cpu_seconds"] + report["reaped_child_cpu_seconds"]
            if pool:
                report["pool"] = pool.summary()
                report["coordinator"] = dict(index._engine.measurements)
            if reuse is not None:
                report["admission_lifetime_detail"] = dict(index._engine.detail)
            return report
        finally:
            if pool:
                pool.close()
            connection.close()

    @staticmethod
    def _case_report(samples):
        return {"samples": samples, "repetitions": len(samples),
            "means": {key: statistics.mean(sample[key] for sample in samples) for key in (
                "setup_ready_wall_seconds", "transaction_wall_seconds", "shutdown_wall_seconds",
                "full_total_wall_seconds", "full_parent_cpu_seconds", "reaped_child_cpu_seconds",
                "full_aggregate_cpu_seconds")}}

    @staticmethod
    def _environment():
        return {"owner_count": 64, "logical_cpus": os.cpu_count() or 0,
            "affinity_cpus": len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else 0,
            "source_query_held_cut_and_lifetime_oracles": 1, "ordinary_control_rollback_exact": 1,
            "cache_items_limit": 1024, "cache_encoded_bytes_limit": 8 * 1024 * 1024}

    def test_matched_pool_startup(self):
        """Serial, cold4 and data-free prestarted4; three reordered samples."""
        fixture, inventory, original, rows = self._seed()
        cases = self._cases(fixture, inventory)
        controls = self._controls(fixture, original, rows, cases)
        samples = {mode: {name: [] for name, _delta, _inventory in cases}
                   for mode in ("serial", "cold", "ready")}
        for order in (("serial", "cold", "ready"), ("ready", "serial", "cold"), ("cold", "ready", "serial")):
            for name, delta, _expected in cases:
                for mode in order:
                    samples[mode][name].append(self._sample(fixture, original, rows, delta, controls[name], pool_mode=mode))
        reports = [{**self._environment(), "variant": number, "workers_requested": 0 if mode == "serial" else 4,
            **{name: self._case_report(values) for name, values in samples[mode].items()}}
            for number, mode in enumerate(("serial", "cold", "ready"))]
        print("RH_INDEX_POOL_STARTUP=" + json.dumps({"measurements": reports, "limits": [
            "Variants0/1/2 are ordinary serial, lazy cold4, and data-free prestarted4. Each case starts at identical64-owner rows.",
            "Three reordered samples per variant/case; the seed and independent ordinary source/query/held-cut/count oracles are outside timers.",
            "Transaction includes BEGIN, index open, complete apply_delta, retirement and COMMIT. It is not entire Store/Host or Python-bridge startup.",
            "Prestart barrier proves four distinct initialized worker processes, not warmed research data or a warmed index.",
            "Full total is setup/readiness plus transaction plus shutdown. Cold worker spawn falls inside transaction; prestarted spawn is charged to readiness.",
            "Fresh pool per sample; new-owner and small-revision cases are independent, not a claimed warm burst.",
            "Full aggregate CPU adds parent CPU to reaped child CPU including startup/shutdown. Worker job CPU alone excludes startup.",
            "Worker RSS values are process peaks, not simultaneous memory; encoded-cache limits are not RSS limits.",
            "All measured outcomes require exact ordinary-control roots, stored rows/bytes and reference counts. Detailed oracles run on those exact control rows.",
            "Inclusive parent stages and child wall totals overlap; do not sum them into transaction time. Timing variation is reported, not a pass threshold.",
            "No production process-lifecycle change. Normal close joins workers; hard coordinator death/cancellation remains unqualified.",
        ]}, sort_keys=True), flush=True)

    def test_coordinator_admission_reuse(self):
        """Same prestarted4 path, with only already-admitted edge reuse varied."""
        fixture, inventory, original, rows = self._seed()
        cases = self._cases(fixture, inventory)
        controls = self._controls(fixture, original, rows, cases)
        samples = {reuse: {name: [] for name, _delta, _inventory in cases} for reuse in (False, True)}
        for order in ((False, True), (True, False), (False, True)):
            for name, delta, _expected in cases:
                for reuse in order:
                    samples[reuse][name].append(self._sample(fixture, original, rows, delta, controls[name],
                                                           pool_mode="ready", reuse=reuse))
        reports = [{**self._environment(), "reuse_enabled": int(reuse), "workers_requested": 4,
            **{name: self._case_report(values) for name, values in samples[reuse].items()}} for reuse in (False, True)]
        print("RH_INDEX_COORDINATOR_REUSE=" + json.dumps({"measurements": reports, "limits": [
            "Both arms use identical prestarted4 pools and instrumentation; only reuse of exact already-admitted edge facts differs.",
            "Three reordered samples per arm/case. Each starts from identical64-owner rows, independent of every other sample.",
            "Transaction includes BEGIN, complete index delta, prepare, retirement and COMMIT. Setup/readiness and shutdown are separate and included in full total.",
            "Admission total includes original strict decode/hash/shape/scope/closure validation and candidate fact-attachment work.",
            "Facts are charged inside the existing bounded LRU only after compact expansion/basic validation. No registry, larger cache or cross-request trust.",
            "Prepare retains newly-persisted/basic/raw hash checks and checks the immutable fact against exact pending raw/edges; any mismatch rederives normally.",
            "Lifetime still reads actual stored bytes and fresh mutable counts. Reused edges preserve tuple multiplicity and activation-before-release order.",
            "Admission, prepare, retirement and their edge/lookup children are inclusive overlapping intervals. Hits/fallbacks expose whether this fixture actually reuses work.",
            "Exact ordinary-control roots, stored bytes/rows and reference counts required; independent current/held-cut/source/count oracles run on those same rows.",
            "Null or negative gains remain valid findings; no desired-speedup assertion. Instrumented synthetic result is not production latency.",
            "Parent stages exclude worker spans; child CPU includes reaped startup work. Worker RSS is per-process peak, not simultaneous total.",
            "No runtime or representation change. Pool shutdown is joined on ordinary exceptions; hard coordinator death remains unqualified.",
        ]}, sort_keys=True), flush=True)

    def test_coordinator_reuse_guards(self):
        """Reuse path preserves exact bytes, rollback, bounds and fault checks."""
        fixture, inventory, original, rows = self._seed(4)
        cases = self._cases(fixture, inventory)[:1]
        _name, delta, expected_inventory = cases[0]
        control = self._controls(fixture, original, rows, cases)["new_owner"]
        pool = prototype._LeafPool(2)
        try:
            for fault in ("none", "mutated_fact", "mutated_edges", "evicted", "body", "stored_bytes"):
                with self.subTest(fault=fault):
                    connection = self._reset(fixture, rows)
                    engine = None
                    try:
                        connection.execute("BEGIN")
                        index = self._index(fixture, connection, original, pool, reuse=True)
                        engine = index._engine
                        prepare = engine.prepare_lifetime_reuse
                        lifetime_row = engine.packed._lifetime_row
                        changed = []

                        def read_with_stored_fault(digest):
                            kind, stored = lifetime_row(digest)
                            resident = engine._cache.get(("lifetime", digest, kind))
                            if fault == "stored_bytes" and not changed and resident is not None:
                                fact_raw, _edges = resident[0]
                                # Fault the exact next resident reuse, not an
                                # arbitrary fact that may be evicted beforehand.
                                # Keep valid framing and let the real row reader
                                # deliver the changed immutable bytes.
                                stored = frame_page_lifetime(encode_page_bytes(fact_raw + b" ", compressed=True), 0)
                                connection.execute("UPDATE owner_content_index_node SET node_json=? WHERE node_digest=?", (stored, digest))
                                changed.append(1)
                                return lifetime_row(digest)
                            return kind, stored

                        def prepare_with_fault():
                            self.assertEqual(engine._cache_bytes, sum(size for _record, size in engine._cache.values()))
                            self.assertLessEqual(engine._cache_bytes, engine.cache_bytes_limit)
                            self.assertLessEqual(len(engine._cache), engine.cache_items_limit)
                            candidates = [(key, record) for key, (record, _size) in engine._cache.items()
                                if key[0] == "object" and record.basic and record.newly_persisted
                                and getattr(record, "admission_fact", None) is not None]
                            if fault in ("mutated_fact", "mutated_edges", "body"):
                                self.assertTrue(candidates, "fixture did not retain an admitted fact")
                                _key, record = candidates[0]
                                if fault == "mutated_fact":
                                    raw, references = record.admission_fact
                                    record.admission_fact = raw + b" ", references
                                elif fault == "mutated_edges":
                                    raw, references = record.admission_fact
                                    record.admission_fact = raw, references + ("0" * 64,)
                                else:
                                    record.body["count"] += 1
                                changed.append(1)
                            elif fault == "evicted":
                                engine._cache.clear()
                                engine._cache_bytes = 0
                                changed.append(1)
                            prepare()
                            if fault == "stored_bytes":
                                self.assertTrue(engine._cache)

                        with mock.patch.object(engine, "prepare_lifetime_reuse", new=prepare_with_fault), \
                                mock.patch.object(engine.packed, "_lifetime_row", new=read_with_stored_fault):
                            if fault in ("body", "stored_bytes"):
                                with self.assertRaisesRegex(ValueError, "lifetime reuse (body|persisted bytes) changed"):
                                    index.apply_delta(delta)
                            else:
                                after = index.apply_delta(delta)
                                self.assertEqual((after, fixture._rows(connection)), control)
                                if fault == "none":
                                    self.assertGreater(engine.detail["facts_attached"], 0)
                                    self.assertGreater(engine.detail["prepare_fact_hits"], 0)
                                    self._oracles(fixture, connection, after, expected_inventory)
                                if fault in ("mutated_fact", "mutated_edges"):
                                    self.assertGreater(engine.detail["prepare_fact_fallbacks"], 0)
                        if fault != "none":
                            self.assertTrue(changed)
                        connection.rollback()
                        self.assertEqual(fixture._rows(connection), rows)
                        self.assertFalse(engine._cache)
                        self.assertFalse(engine._pending)
                        self.assertEqual(engine._cache_bytes, 0)
                    finally:
                        connection.rollback()
                        connection.close()
            # Cache-pressure fallback cannot grow the retained fact budget.
            connection = self._reset(fixture, rows)
            try:
                connection.execute("BEGIN")
                index = self._index(fixture, connection, original, pool, reuse=True)
                index._engine.cache_bytes_limit = 1
                after = index.apply_delta(delta)
                self.assertEqual((after, fixture._rows(connection)), control)
                self.assertLessEqual(index._engine.peak_cache_bytes, 1)
                connection.rollback()
                self.assertEqual(fixture._rows(connection), rows)
            finally:
                connection.close()
        finally:
            pool.close()
        self.assertFalse(any(child.is_alive() for child in multiprocessing.active_children()))
