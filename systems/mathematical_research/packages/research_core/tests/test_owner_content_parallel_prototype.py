"""Staging-only spawned-process inverse-leaf experiment; no runtime policy change.

The coordinator retains ordinary branch/sibling authentication, recursive
rebalance, ancestors, immutable persistence, root publication and retirement.
Workers have immutable height-one subtree bytes, not a database connection or writer.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter, deque
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import pickle
import sys
import time
from types import SimpleNamespace
import unittest
from unittest import mock

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for location in (PACKAGE_ROOT, TEST_ROOT):
    if str(location) not in sys.path:
        sys.path.insert(0, str(location))

import test_owner_content_layout_prototype as layout_fixture
from research_core import owner_content_access, owner_content_index, owner_content_pages
from research_core.operation_timing import capture_operation_timing

_BATCH_SUBTREES = 4
_MAX_BATCH_BYTES = 1024 * 1024


def _resources(children=False):
    # The selected execution owner is Linux staging. Zero is explicitly marked
    # unsupported on platforms without resource; never invent child CPU/RSS.
    try:
        import resource
    except ImportError:
        return {"supported": 0, "cpu_seconds": 0.0, "peak_rss_bytes": 0}
    usage = resource.getrusage(resource.RUSAGE_CHILDREN if children else resource.RUSAGE_SELF)
    return {"supported": 1, "cpu_seconds": usage.ru_utime + usage.ru_stime,
            "peak_rss_bytes": usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024)}


class _MissingInput(Exception):
    """Request the unchanged serial owner for an unexported dependency."""


class _LeafInputConnection:
    """Only the original immutable SELECT; no SQLite handle exists in a worker."""

    def __init__(self, rows):
        self.rows, self.selected = rows, None

    def execute(self, sql, parameters):
        if sql != "SELECT node_kind,node_json FROM owner_content_index_node WHERE node_digest=?":
            raise AssertionError("worker attempted a non-read operation")
        if len(parameters) != 1:
            raise AssertionError("worker read shape differs")
        if parameters[0] not in self.rows:
            raise _MissingInput("subtree needs an external authenticated object")
        self.selected = self.rows[parameters[0]]
        return self

    def fetchone(self):
        return self.selected


def _leaf_engine(profile, domain, rows):
    packed = owner_content_pages.PageObjectStore(_LeafInputConnection(rows),
        profile_sha256=profile, integrity_error=ValueError, table="owner_content_index_node",
        digest_column="node_digest", kind_column="node_kind", body_column="node_json", domain=domain)
    return owner_content_pages.OccurrenceIndex(packed, page_bytes=4096,
        compact_page_keys=True, cache_items_limit=1024, cache_bytes_limit=8 * 1024 * 1024)


def _leaf_batch(blob):
    """Importable spawn entrypoint: unchanged height-one subtree algorithms."""
    wall, cpu = time.perf_counter(), time.process_time()
    profile, domain, scope, events, jobs = pickle.loads(blob)
    scope = tuple(scope)
    if scope not in (("occurrence-experiment", "current"), ("occurrence-experiment", "events")):
        raise ValueError("unselected worker scope")
    if type(events) is not bool or events != (scope[-1] == "events"):
        raise ValueError("worker operation and scope differ")
    results, raw_bytes, leaf_count, serial_fallbacks = [], 0, 0, 0
    for ordinal, root, input_rows, delta in jobs:
        rows = {digest: (kind, raw.decode("utf-8")) for digest, kind, raw in input_rows}
        engine = _leaf_engine(profile, domain, rows)
        if root["height"] > 1:
            raise ValueError("worker input exceeds height-one frontier")
        with engine.operation():
            try:
                # Includes every immediate sibling, exact target preimages,
                # local rebalance and packing, using the unchanged owner.
                pages = (engine._update_event_targets(root, scope, delta) if events else
                         owner_content_pages.PageTree._update(engine, root, scope, delta))
                reachable = {}
                def collect(digest):
                    if digest in reachable or digest not in engine._pending:
                        return
                    body, raw, references = engine._pending[digest]
                    if body["kind"] not in ("range-cell", "range-branch") or body["scope"] != list(scope):
                        raise _MissingInput("result acquired an external closure")
                    reachable[digest] = raw
                    for reference in references:
                        collect(reference)
                for page in pages:
                    collect(page["digest"])
                objects = list(reachable.items())
                raw_bytes += sum(len(raw) for _digest, raw in objects)
                results.append((ordinal, pages, objects))
            except _MissingInput:
                # No child effects exist. The coordinator re-runs precisely
                # this subtree through its normal dependency-aware owner.
                results.append((ordinal, None, []))
                serial_fallbacks += 1
        leaf_count += sum(kind == "range-cell" for _digest, kind, _raw in input_rows)
    metrics = {"pid": os.getpid(), "job_cpu_seconds": time.process_time() - cpu,
        "job_wall_seconds": time.perf_counter() - wall, "subtree_count": len(jobs),
        "leaf_count": leaf_count, "serial_fallbacks": serial_fallbacks,
        "input_raw_bytes": sum(len(raw) for _ordinal, _root, rows, _delta in jobs for _digest, _kind, raw in rows),
        "output_raw_bytes": raw_bytes, "resources": _resources()}
    return pickle.dumps((results, metrics), protocol=pickle.HIGHEST_PROTOCOL)


class _LeafPool:
    """At most two bounded leaf batches outstanding per selected worker."""

    def __init__(self, workers):
        if workers not in (1, 2, 4):
            raise ValueError("unselected worker count")
        self.workers = workers
        self.executor = ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn"))
        self.counts, self.by_pid = Counter(), {}
        self.closed = False

    def collect(self, requests):
        pending, outstanding = deque(), 0
        try:
            for request in requests:
                blob = pickle.dumps(request, protocol=pickle.HIGHEST_PROTOCOL)
                if len(blob) > _MAX_BATCH_BYTES:
                    raise ValueError("bounded fixture batch exceeds its transport envelope")
                pending.append((self.executor.submit(_leaf_batch, blob), len(blob)))
                outstanding += len(blob)
                self.counts["submitted_batches"] += 1
                self.counts["input_transport_bytes"] += len(blob)
                self.counts["peak_outstanding_batches"] = max(self.counts["peak_outstanding_batches"], len(pending))
                self.counts["peak_outstanding_input_bytes"] = max(self.counts["peak_outstanding_input_bytes"], outstanding)
                if len(pending) >= 2 * self.workers:
                    future, size = pending.popleft()
                    outstanding -= size
                    yield self._result(future)
            while pending:
                future, size = pending.popleft()
                outstanding -= size
                yield self._result(future)
        finally:
            for future, _size in pending:
                future.cancel()

    def _result(self, future):
        blob = future.result()
        self.counts["output_transport_bytes"] += len(blob)
        results, metrics = pickle.loads(blob)
        for name in ("job_cpu_seconds", "job_wall_seconds", "subtree_count", "leaf_count", "serial_fallbacks", "input_raw_bytes", "output_raw_bytes"):
            self.counts[name] += metrics[name]
        self.by_pid[metrics["pid"]] = metrics["resources"]
        return results

    def close(self):
        if not self.closed:
            self.executor.shutdown(wait=True, cancel_futures=True)
            self.closed = True

    def summary(self):
        return {"counts": dict(self.counts), "observed_processes": len(self.by_pid),
            "workers": [{"pid": pid, **values} for pid, values in sorted(self.by_pid.items())],
            "sum_worker_peak_rss_bytes": sum(value["peak_rss_bytes"] for value in self.by_pid.values())}


class _ParallelLeafIndex(owner_content_pages.OccurrenceIndex):
    """Only test-local selection of independent current/events leaf computation."""

    def __init__(self, packed, pool):
        super().__init__(packed, page_bytes=4096, compact_page_keys=True,
                         cache_items_limit=1024, cache_bytes_limit=8 * 1024 * 1024)
        self.pool, self.measurements = pool, Counter()

    def _edit(self, root, scope, changes):
        if scope != self._scope("current") or not changes:
            return super()._edit(root, scope, changes)
        return self._parallel_edit(root, scope, changes, events=False)

    def _replace_event_targets(self, root, targets):
        if not targets:
            return root
        return self._parallel_edit(root, self._scope("events"), targets, events=True)

    def _plan(self, root, scope, changes, events, jobs):
        if not changes:
            return ("unchanged", root, None)
        if root["height"] <= 1:
            # Only this frontier node is authenticated here. The unchanged
            # worker _node authenticates ALL its immediate leaf siblings,
            # including unrouted ones, before the subtree result is accepted.
            body = self._node(root, scope, children=False)
            inputs = [root] + (body["children"] if root["kind"] == "range-branch" else [])
            ordinal = len(jobs)
            jobs.append((ordinal, root, inputs, changes))
            return ("job", ordinal, None)
        # Higher nodes keep the ordinary complete immediate-child validation.
        body = self._node(root, scope)
        children = body["children"]
        fences = [tuple(child["first"]) for child in children]
        batches = [{} for _child in children]
        for key, change in changes.items():
            batches[max(0, bisect_right(fences, key) - 1)][key] = change
        return ("branch", root, [self._plan(child, scope, batch, events, jobs)
                                for child, batch in zip(children, batches)])

    def _raw(self, root):
        pending = self._pending.get(root["digest"])
        if pending is not None:
            return pending[1]
        row = self.packed.connection.execute(self.packed._select_sql, (root["digest"],)).fetchone()
        if row is None or row[0] != root["kind"]:
            raise self.integrity_error("prototype input disappeared or changed kind")
        # Use the existing storage-generation/frame/decompression owner. The
        # child's ordinary _load_record authenticates the exact raw again.
        return self.packed._stored_bytes(row[1])

    def _requests(self, jobs, scope, events):
        for offset in range(0, len(jobs), _BATCH_SUBTREES):
            started = time.perf_counter()
            batch = [(ordinal, root, [(page["digest"], page["kind"], self._raw(page)) for page in inputs], changes)
                     for ordinal, root, inputs, changes in jobs[offset:offset + _BATCH_SUBTREES]]
            self.measurements["exported_objects"] += sum(len(rows) for _ordinal, _root, rows, _changes in batch)
            self.measurements["input_export_wall_seconds"] += time.perf_counter() - started
            yield self.packed.profile_sha256, self.packed._DOMAIN, scope, events, batch

    def _admit(self, scope, result, expected_job, events):
        ordinal, pages, objects = result
        expected_ordinal, old_root, inputs, changes = expected_job
        if ordinal != expected_ordinal:
            raise self.integrity_error("prototype result identity differs")
        if pages is None:
            self.measurements["serial_closure_fallbacks"] += 1
            return (super()._update_event_targets(old_root, scope, changes) if events else
                    super()._update(old_root, scope, changes))
        if type(pages) is not list:
            raise self.integrity_error("prototype result pages differ")
        by_digest = {}
        for digest, raw in objects:
            body = owner_content_index.loads_strict_json_object(raw.decode("utf-8"))
            if (body.get("domain") != self.packed._DOMAIN or body.get("profile") != self.packed.profile_sha256
                    or body.get("kind") not in ("range-cell", "range-branch") or body.get("scope") != list(scope)
                    or owner_content_pages._native_json_bytes(body) != raw
                    or hashlib.sha256(raw).hexdigest() != digest or digest in by_digest):
                raise self.integrity_error("prototype result byte binding differs")
            by_digest[digest] = (body, raw, ())
        for digest, record in by_digest.items():
            previous = self._pending.get(digest)
            if previous is not None and previous[1] != record[1]:
                raise self.integrity_error("prototype staged object collision")
            self._pending[digest] = record
            # These exact bodies were just strict-decoded and bound to their
            # canonical bytes. Retain that earned provenance in the existing
            # bounded cache, without promoting any structural validation flag.
            # Eviction falls back to the conservative ordinary pending route.
            body, raw, _refs = record
            cached = SimpleNamespace(body=body, basic=False, children=False, native_json=True,
                newly_persisted=False, logical_body=None,
                cache_size=len(raw) + self._VALIDATION_FLAG_BYTES)
            self._remember(("object", digest, body["kind"]), cached, cached.cache_size)
        allowed_old = {page["digest"] for page in inputs}
        # Derive exact immutable edges from decoded raw bytes through the same
        # owner, not a second worker-supplied body or reference interpretation.
        for digest, (body, raw, _refs) in by_digest.items():
            references = self._object_references(digest, body["kind"])
            if any(reference not in by_digest and reference not in allowed_old for reference in references):
                raise self.integrity_error("prototype returned external subtree edges")
            self._pending[digest] = (body, raw, tuple(references))
        reachable = set()
        def visit(digest):
            if digest in reachable or digest not in by_digest:
                return
            reachable.add(digest)
            for reference in self._pending[digest][2]:
                visit(reference)
        for page in pages:
            if page["digest"] not in by_digest and page["digest"] not in allowed_old:
                raise self.integrity_error("prototype returned a root outside its input/output closure")
            self._node(page, scope)
            if page["height"] != old_root["height"]:
                raise self.integrity_error("prototype returned a different subtree level")
            visit(page["digest"])
        if reachable != by_digest.keys():
            raise self.integrity_error("prototype returned unreachable objects")
        return pages

    def _finish_plan(self, plan, scope, results, events):
        kind, value, children = plan
        if kind == "unchanged":
            return [value]
        if kind == "ready":
            return value
        if kind == "job":
            return results[value]
        original = self._node(value, scope)["children"]
        pages = [page for child in children for page in self._finish_plan(child, scope, results, events)]
        if events and pages == original:
            return [value]
        return self._pack(scope, "range-branch", self._rebalance(scope, pages))

    def _parallel_edit(self, root, scope, changes, *, events):
        jobs = []
        started = time.perf_counter()
        plan = self._plan(root, scope, changes, events, jobs)
        self.measurements["route_and_sibling_auth_wall_seconds"] += time.perf_counter() - started
        self.measurements["dispatched_subtrees"] += len(jobs)
        results, expected = {}, 0
        started = time.perf_counter()
        for batch in self.pool.collect(self._requests(jobs, scope, events)):
            validated = time.perf_counter()
            for result in batch:
                results[expected] = self._admit(scope, result, jobs[expected], events)
                expected += 1
            self.measurements["result_validation_wall_seconds"] += time.perf_counter() - validated
        self.measurements["dispatch_collect_inclusive_wall_seconds"] += time.perf_counter() - started
        if expected != len(jobs):
            raise self.integrity_error("prototype result coverage differs")
        started = time.perf_counter()
        pages = self._finish_plan(plan, scope, results, events)
        after = root if events and pages == [root] else self._finish(scope, pages)
        self.measurements["coordinator_rebalance_ancestors_wall_seconds"] += time.perf_counter() - started
        return after


class OwnerContentParallelPrototypeTests(unittest.TestCase):
    @staticmethod
    def _index(connection, descriptor, pool):
        index = layout_fixture.OwnerContentLayoutPrototypeTests._index(connection, descriptor)
        if pool is not None:
            index._engine = _ParallelLeafIndex(index._engine.packed, pool)
        return index

    def test_paired_parallel_leaf_cost(self):
        """Normal serial engine versus cold/burst one, two and four processes."""
        fixture = layout_fixture.OwnerContentLayoutPrototypeTests()
        inventory = fixture._inventory(64)
        seed = fixture._connection()
        try:
            seed.execute("BEGIN")
            original = fixture._index(seed).bootstrap(inventory)
            seed.commit()
            rows = fixture._rows(seed)
        finally:
            seed.close()
        addition = fixture._source(512, 9, layout_fixture.cost_fixture.OrdinarySaveCostDiagnosticsTests._workload_text(512, 1842))
        revision = fixture._source(512, 10, addition.fields["root"]["content"].replace("assumptions", "assumptioΩs", 1))
        first_inventory = inventory + (("retained_history", addition), ("current_at_cut", addition))
        second_inventory = tuple((selected, source) for selected, source in first_inventory
            if not (selected == "current_at_cut" and source is addition)) + (
                ("retained_history", revision), ("current_at_cut", revision))
        cases = (("cold_new_owner", owner_content_access.OwnerContentDelta(
                    added_current=(addition,), added_retained=(addition,)), first_inventory),
                 ("retained_pool_revision", owner_content_access.OwnerContentDelta(removed_current=(addition,),
                    added_current=(revision,), added_retained=(revision,)), second_inventory))
        reports, baseline = [], {}
        for workers in (0, 1, 2, 4):
            connection, pool = fixture._connection(), None
            try:
                connection.executemany("INSERT INTO owner_content_index_node VALUES (?,?,?)", rows)
                connection.commit()
                self.assertEqual(fixture._rows(connection), rows)
                descriptor, report = original, {"workers_requested": workers, "owner_count": 64, "logical_cpus": os.cpu_count() or 0,
                    "affinity_cpus": len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else 0,
                    "same_starting_rows": 1, "incoming_utf8_bytes": len(addition.fields["root"]["content"].encode("utf-8"))}
                child_before = _resources(children=True)
                for name, delta, expected_inventory in cases:
                    before_rows, old_descriptor = fixture._rows(connection), descriptor
                    old_counts = Counter() if pool is None else pool.counts.copy()
                    started, cpu = time.perf_counter(), time.process_time()
                    if workers and pool is None:
                        pool = _LeafPool(workers)
                    connection.execute("BEGIN")
                    index = self._index(connection, descriptor, pool)
                    with capture_operation_timing() as timing:
                        descriptor = index.apply_delta(delta)
                    connection.commit()
                    elapsed, parent_cpu = time.perf_counter() - started, time.process_time() - cpu
                    final_rows = fixture._rows(connection)
                    if workers == 0:
                        baseline[name] = (descriptor, final_rows)
                    else:
                        self.assertEqual((descriptor, final_rows), baseline[name])
                    fixture._assert_oracles(connection, descriptor, expected_inventory)
                    fixture._query_readback(connection, descriptor, expected_inventory)
                    fixture._assert_historical_current(connection, descriptor, expected_inventory, 8064)
                    self.assertNotIn(old_descriptor["root"]["digest"], {row[0] for row in final_rows})
                    # Exact caller rollback on a replay starting from each arm's
                    # prior bytes also guards physical counts and reclamation.
                    probe = fixture._connection()
                    try:
                        probe.executemany("INSERT INTO owner_content_index_node VALUES (?,?,?)", before_rows)
                        probe.commit()
                        probe.execute("BEGIN")
                        rollback_index = fixture._index(probe, old_descriptor)
                        self.assertEqual(rollback_index.apply_delta(delta), descriptor)
                        self.assertEqual(fixture._rows(probe), final_rows)
                        probe.rollback()
                        self.assertEqual(fixture._rows(probe), before_rows)
                    finally:
                        probe.close()
                    operation = {"wall_seconds_including_begin_commit": elapsed,
                        "parent_cpu_seconds": parent_cpu, "owner_stage_timings_parent_only": timing.snapshot(),
                        "page_loads_parent": index.node_reads, "pages_written_parent": index.nodes_written,
                        "same_root_rows_storage_and_counts": 1, "independent_source_query_graph_oracles": 1,
                        "held_cut_after_retirement_equal": 1, "serial_replay_rollback_exact": 1,
                        "storage": fixture._storage(final_rows)}
                    if pool:
                        operation["parallel_work"] = {name: value for name, value in (pool.counts - old_counts).items()
                            if not name.startswith("peak_")}
                        operation["coordinator"] = dict(index._engine.measurements)
                    report[name] = operation
                # A real warm-pool burst: three consecutive transactions, no
                # source scans, expected-result checks or oracle calls between.
                burst_inventory = second_inventory
                burst_sources = tuple(fixture._source(600 + ordinal, 11,
                    layout_fixture.cost_fixture.OrdinarySaveCostDiagnosticsTests._workload_text(600 + ordinal, 1842))
                    for ordinal in range(3))
                burst_counts = Counter() if pool is None else pool.counts.copy()
                started, cpu = time.perf_counter(), time.process_time()
                with capture_operation_timing() as burst_timing:
                    for source in burst_sources:
                        connection.execute("BEGIN")
                        index = self._index(connection, descriptor, pool)
                        descriptor = index.apply_delta(owner_content_access.OwnerContentDelta(
                            added_current=(source,), added_retained=(source,)))
                        connection.commit()
                burst_wall, burst_cpu = time.perf_counter() - started, time.process_time() - cpu
                burst_inventory += tuple((selected, source) for source in burst_sources
                    for selected in ("retained_history", "current_at_cut"))
                final_rows = fixture._rows(connection)
                if workers == 0:
                    baseline["burst"] = descriptor, final_rows
                else:
                    self.assertEqual((descriptor, final_rows), baseline["burst"])
                fixture._assert_oracles(connection, descriptor, burst_inventory)
                fixture._query_readback(connection, descriptor, burst_inventory)
                fixture._assert_historical_current(connection, descriptor, burst_inventory, 8064)
                report["retained_pool_burst"] = {"transactions": len(burst_sources),
                    "wall_seconds_including_begin_commit": burst_wall, "parent_cpu_seconds": burst_cpu,
                    "same_final_root_rows_counts": 1, "independent_final_oracles": 1,
                    "owner_stage_timings_parent_only": burst_timing.snapshot(), "storage": fixture._storage(final_rows)}
                if pool:
                    report["retained_pool_burst"]["parallel_work"] = {name: value for name, value in (pool.counts - burst_counts).items()
                        if not name.startswith("peak_")}
                shutdown = time.perf_counter()
                if pool:
                    pool.close()
                    report["pool"] = pool.summary()
                report["pool_shutdown_wall_seconds"] = time.perf_counter() - shutdown
                child_after = _resources(children=True)
                report["reaped_child_cpu_seconds"] = child_after["cpu_seconds"] - child_before["cpu_seconds"]
                report["child_resource_accounting_supported"] = child_after["supported"]
                report["parent_peak_rss_bytes"] = _resources()["peak_rss_bytes"]
                report["measured_writes_plus_shutdown_wall_seconds"] = sum(report[name]["wall_seconds_including_begin_commit"]
                    for name, _delta, _expected in cases) + burst_wall + report["pool_shutdown_wall_seconds"]
                reports.append(report)
            finally:
                if pool:
                    pool.close()
                connection.close()
        print("RH_INDEX_PARALLEL_COST=" + json.dumps({"measurements": reports, "limits": [
            "Fixed synthetic64-owner graph and identical incoming bytes; same exact roots, stored rows and lifetime counts required.",
            "Normal serial engine is workers0. One-process extraction measures boundary overhead before comparing2/4 processes.",
            "Cold new-owner timer includes pool creation/spawn, BEGIN, index open, full apply_delta, retirement and COMMIT.",
            "Second write reuses the pool after untimed checks. Separate3-write warm burst has no validation interleaved; final oracles run afterward.",
            "Not complete Store/Host dispatch or production latency. No production mechanism or representation is changed.",
            "Parent retains all normal sibling authentication, source/maps, shared ancestor rebalance, persistence and retirement.",
            "Workers use original height-one subtree sibling/preimage/packing/rebalance owners, with immutable bytes and no database handle.",
            "Bounded4-subtree batches, at most2 outstanding per worker and at most1MiB each; this is a fixture envelope, not a research limit.",
            "Output byte/scope/summary/reference validation is included; ancestor grouping/order is unchanged.",
            "Parent stage timings exclude child spans and overlap; do not sum nested timings or worker wall totals as elapsed save time.",
            "Worker job CPU excludes import/startup; reaped-child CPU after shutdown includes terminated pool-worker startup and computation.",
            "Worker RSS is process peak; sum of peaks is an upper bound on combined worker RSS, not simultaneous sampled RSS. Parent peak includes fixture setup.",
            "Transport byte counts are exact inner pickle bytes, excluding executor framing. In-memory SQLite excludes real filesystem latency.",
            "One sequential sample per arm/case, no confidence interval. Measured-writes total excludes oracle/replay work; qualification passes even if slower.",
            "Unexpected overflow/dependency closure uses the existing serial owner; no missing closure is silently treated as absence.",
            "Normal exceptions close/join pool workers. Coordinator hard-death cleanup and production cancellation remain unqualified.",
        ]}, sort_keys=True), flush=True)

    def test_parallel_leaf_guards(self):
        """Exact leaf/no-op/rebalance behavior and transactional worker failure."""
        fixture = layout_fixture.OwnerContentLayoutPrototypeTests()
        connection = fixture._connection()
        pool = _LeafPool(2)
        try:
            # Direct inverse-tree cases isolate empty/split/no-op/event semantics
            # without creating scientific records or changing production defaults.
            scope = ("occurrence-experiment", "current")
            connection.execute("BEGIN")
            normal = fixture._index(connection)._engine
            with normal.operation():
                initial = normal._tree(scope, (((f"key-{number:04d}",), {"present": True}) for number in range(240)))
                normal._commit(initial)
            connection.commit()
            rows = fixture._rows(connection)
            cases = (
                {("key-0001",): ({"present": True}, {"present": True})},
                {("key-0001",): ({"present": True}, None), ("key-0999",): (None, {"present": True})},
                {(f"key-{number:04d}",): ({"present": True}, None) for number in range(240)},
                {(f"added-{number:04d}",): (None, {"present": True}) for number in range(200)},
            )
            for changes in cases:
                expected = None
                for selected_pool in (None, pool):
                    connection.execute("BEGIN")
                    index = self._index(connection, None, selected_pool)
                    with index.operation():
                        result = index._engine._edit(initial, scope, changes)
                        index._engine._commit(result)
                    actual = result, fixture._rows(connection)
                    if expected is None:
                        expected = actual
                    else:
                        self.assertEqual(actual, expected)
                    connection.rollback()
                    self.assertEqual(fixture._rows(connection), rows)
            connection.execute("BEGIN")
            parallel = self._index(connection, None, pool)._engine
            with parallel.operation():
                with self.assertRaises(ValueError):
                    parallel._edit(initial, scope, {("key-0001",): (None, {"present": True})})
            connection.rollback()
            self.assertEqual(fixture._rows(connection), rows)
            # A corrupt unrouted sibling still fails coordinator authentication.
            connection.execute("BEGIN")
            normal = fixture._index(connection)._engine
            with normal.operation():
                body = normal._node(initial, scope)
                self.assertEqual(initial["kind"], "range-branch")
                victim = body["children"][-1]["digest"]
            connection.execute("DELETE FROM owner_content_index_node WHERE node_digest=?", (victim,))
            parallel = self._index(connection, None, pool)._engine
            with parallel.operation(), self.assertRaises(ValueError):
                parallel._edit(initial, scope, {("key-0001",): ({"present": True}, None)})
            connection.rollback()
            self.assertEqual(fixture._rows(connection), rows)
            # Returned transport bytes cannot be detached from their commitment.
            connection.execute("BEGIN")
            parallel = self._index(connection, None, pool)._engine
            admit = parallel._admit
            changed = False
            def corrupt(scope, result, expected_job, events):
                nonlocal changed
                number, pages, objects = result
                if objects and not changed:
                    changed = True
                    digest, raw = objects[0]
                    result = number, pages, [(digest, raw + b" "), *objects[1:]]
                return admit(scope, result, expected_job, events)
            with parallel.operation(), mock.patch.object(parallel, "_admit", side_effect=corrupt), self.assertRaises(ValueError):
                parallel._edit(initial, scope, {("key-0001",): ({"present": True}, None)})
            self.assertTrue(changed)
            connection.rollback()
            self.assertEqual(fixture._rows(connection), rows)
            # Native provenance saves only redundant encoding/counting. It
            # leaves structural flags cold and charges raw plus expanded bytes.
            changes = {("key-0001",): ({"present": True}, None)}
            connection.execute("BEGIN")
            parallel = self._index(connection, None, pool)._engine
            remember = parallel._remember
            admitted_kinds = set()
            def checked_remember(key, record, size):
                if key[0] == "object" and record.native_json and key[1] in parallel._pending:
                    raw = parallel._pending[key[1]][1]
                    expected_size = len(raw) + parallel._VALIDATION_FLAG_BYTES
                    if record.logical_body is None:
                        self.assertFalse(record.basic)
                        self.assertFalse(record.children)
                        self.assertFalse(record.newly_persisted)
                    else:
                        expected_size += len(owner_content_pages.canonical_json_bytes(record.logical_body))
                    self.assertEqual(size, expected_size)
                    admitted_kinds.add(key[2])
                return remember(key, record, size)
            with parallel.operation(), mock.patch.object(parallel, "_remember", side_effect=checked_remember):
                result = parallel._edit(initial, scope, changes)
                parallel._commit(result)
                expected = result, fixture._rows(connection)
                with self.assertRaises(ValueError):
                    parallel._node({**result, "count": result["count"] + 1}, scope)
                with self.assertRaises(ValueError):
                    parallel._node(result, ("wrong", "scope"))
            self.assertEqual(admitted_kinds, {"range-cell", "range-branch"})
            connection.rollback()
            self.assertEqual(fixture._rows(connection), rows)
            connection.execute("BEGIN")
            parallel = self._index(connection, None, pool)._engine
            parallel.cache_bytes_limit = 1
            with parallel.operation():
                result = parallel._edit(initial, scope, changes)
                parallel._commit(result)
                self.assertEqual((result, fixture._rows(connection)), expected)
                self.assertLessEqual(parallel.peak_cache_bytes, 1)
            connection.rollback()
            self.assertEqual(fixture._rows(connection), rows)
            # An authentic but unrelated same-scope root is not this job's result.
            connection.execute("BEGIN")
            normal = fixture._index(connection)._engine
            with normal.operation():
                unrelated = normal._tree(scope, (((f"other-{number:04d}",), {"present": True})
                                                  for number in range(240)))
                normal._commit(unrelated)
            self.assertEqual(unrelated["height"], initial["height"])
            parallel = self._index(connection, None, pool)._engine
            with parallel.operation(), self.assertRaisesRegex(ValueError, "outside its input/output closure"):
                parallel._admit(scope, (0, [unrelated], []), (0, initial, [initial], changes), False)
            connection.rollback()
            self.assertEqual(fixture._rows(connection), rows)
            # Event all-negative and partial no-op targets keep exact old roots.
            connection.execute("BEGIN")
            normal = fixture._index(connection)._engine
            event_scope = normal._scope("events")
            with normal.operation():
                event_root = normal._tree(event_scope, (((f"event-{number:04d}",), {"present": bool(number % 2)})
                                                        for number in range(240)))
                normal._commit(event_root)
            for targets in ({("absent",): None}, {("event-0001",): {"present": True}, ("absent",): None},
                            {("event-0001",): None, ("new",): {"present": False}}):
                connection.execute("SAVEPOINT event_control")
                with normal.operation():
                    control = normal._replace_event_targets(event_root, targets)
                    normal._commit(control)
                control_rows = fixture._rows(connection)
                connection.execute("ROLLBACK TO event_control")
                connection.execute("RELEASE event_control")
                parallel = self._index(connection, None, pool)._engine
                with parallel.operation():
                    result = parallel._replace_event_targets(event_root, targets)
                    parallel._commit(result)
                self.assertEqual(result, control)
                self.assertEqual(fixture._rows(connection), control_rows)
                if targets.get(("event-0001",)) is not None or targets == {("absent",): None}:
                    self.assertEqual(result, event_root)
            connection.rollback()
            self.assertEqual(fixture._rows(connection), rows)
            # Successful full parallel save rollback and a late coordinator
            # result fault after an earlier subtree has already been admitted.
            full = fixture._connection()
            try:
                inventory = fixture._inventory(4)
                full.execute("BEGIN")
                original = fixture._index(full).bootstrap(inventory)
                full.commit()
                full_rows = fixture._rows(full)
                added = fixture._source(512, 9,
                    layout_fixture.cost_fixture.OrdinarySaveCostDiagnosticsTests._workload_text(512, 1842))
                delta = owner_content_access.OwnerContentDelta(added_current=(added,), added_retained=(added,))
                full.execute("BEGIN")
                index = self._index(full, original, pool)
                after = index.apply_delta(delta)
                fixture._assert_oracles(full, after, inventory + (("retained_history", added), ("current_at_cut", added)))
                full.rollback()
                self.assertEqual(fixture._rows(full), full_rows)
                full.execute("BEGIN")
                index = self._index(full, original, pool)
                original_admit, accepted = index._engine._admit, []
                def fail_later(scope, result, expected_job, events):
                    if accepted:
                        raise ValueError("injected failure after one merged subtree")
                    value = original_admit(scope, result, expected_job, events)
                    accepted.append(result[0])
                    return value
                with mock.patch.object(index._engine, "_admit", side_effect=fail_later), self.assertRaises(ValueError):
                    index.apply_delta(delta)
                self.assertEqual(len(accepted), 1)
                full.rollback()
                self.assertEqual(fixture._rows(full), full_rows)
                self.assertEqual(index._engine._pending, {})
                self.assertEqual(len(index._engine._cache), 0)
            finally:
                full.close()
            self.assertGreater(pool.counts["submitted_batches"], 0)
            self.assertLessEqual(pool.counts["peak_outstanding_batches"], 4)
        finally:
            pool.close()
            self.assertFalse(any(child.is_alive() for child in multiprocessing.active_children()))
            connection.close()
