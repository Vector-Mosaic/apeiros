"""Staging-only counterfactual for inverse-tree leaf granularity.

No production policy/codec is changed. The actual engine supplies packing,
search, authentication and lifetime ownership; a soft grouping target changes
only current/events leaves. Different layouts must have equal logical results,
not equal physical roots. Importing the existing fixture does not run its suite.
"""
from __future__ import annotations

from collections import Counter
from contextlib import ExitStack, contextmanager
import json
from pathlib import Path
import sqlite3
import sys
import time
import unittest
from unittest import mock

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for location in (PACKAGE_ROOT, TEST_ROOT):
    if str(location) not in sys.path:
        sys.path.insert(0, str(location))

import test_ordinary_save_cost_diagnostics as cost_fixture
from research_core import owner_content_access, owner_content_index, owner_content_pages
from research_core.json_support import canonical_json_bytes
from research_core.operation_timing import capture_operation_timing
from research_core.owner_content_projection import PROFILE_SHA256
from research_core.owner_content_storage import decode_page_bytes
from research_core.workspace_schema import APPLICATION_VERSION


class _PackingBudget:
    """Run the unchanged grouping algorithm with a soft, not admissibility, bound.

    The real engine always retains page_bytes=4096. In particular this proxy
    cannot lower overflow thresholds while consuming lazy bootstrap input.
    A single valid routing entry can raise this group's target up to the same
    hard bound. The control uses this identical adapter at target 4096.
    """

    def __init__(self, engine, target):
        self.engine, self.target, self.page_bytes = engine, target, target

    def __getattr__(self, name):
        return getattr(self.engine, name)

    def _compact_profile(self, kind, item, **kwargs):
        result = self.engine._compact_profile(kind, item, **kwargs)
        alone = self.engine._compact_state(kind, None, result).size
        self.page_bytes = max(self.target, min(self.engine.page_bytes, alone))
        return result


class _RebalanceBudget:
    def __init__(self, engine, target):
        self.engine, self.page_bytes = engine, target

    def __getattr__(self, name):
        return getattr(self.engine, name)


class _LeafTargetIndex(owner_content_pages.OccurrenceIndex):
    """Test-local grouping policy; stored page kinds and maximum remain unchanged."""

    def __init__(self, packed, *, leaf_target_bytes):
        super().__init__(packed, page_bytes=4096, compact_page_keys=True,
                         cache_items_limit=1024, cache_bytes_limit=8 * 1024 * 1024)
        if leaf_target_bytes not in (4096, 2048, 1024, 512):
            raise ValueError("unselected prototype target")
        self.leaf_target_bytes, self._layout_scope = leaf_target_bytes, None

    def _target(self, scope, kind):
        return (self.leaf_target_bytes if kind == "range-cell" and scope in
                (self._scope("current"), self._scope("events")) else self.page_bytes)

    @contextmanager
    def _group_scope(self, scope):
        previous, self._layout_scope = self._layout_scope, scope
        try:
            yield
        finally:
            self._layout_scope = previous

    def _page_groups(self, items, kind=None, *, prepared=False):
        target = self._target(self._layout_scope, kind)
        if kind != "range-cell" or self._layout_scope not in (self._scope("current"), self._scope("events")):
            yield from super()._page_groups(items, kind, prepared=prepared)
            return
        budget = _PackingBudget(self, target)
        for group, state in owner_content_pages.PageTree._compact_groups(budget, items, kind):
            yield (group, state) if prepared else group

    def _pack(self, scope, kind, items):
        with self._group_scope(scope):
            return super()._pack(scope, kind, items)

    def _bootstrap_tree(self, scope, items):
        with self._group_scope(scope):
            return super()._bootstrap_tree(scope, items)

    def _rebalance(self, scope, pages):
        target = self._target(scope, pages[0]["kind"]) if pages else self.page_bytes
        return owner_content_pages.PageTree._rebalance(_RebalanceBudget(self, target), scope, pages)


class _CopiedWork:
    """Counters on a separate replay, outside the uninstrumented timed arm.

    Input rows/bytes count packing work, including repeated work, not distinct
    persisted pages. 'Unchanged' means the same qualified key/value existed in
    the starting role tree; branch rows mean references to preexisting pages.
    """

    def __init__(self, index, baseline_rows):
        self.engine = index._engine
        self.old_digests = {digest for digest, _kind, _stored in baseline_rows}
        self.old_entries, self.counts = {}, {}
        with index.operation():
            roots = self.engine._roots(index.descriptor["root"])
            for role in ("current", "events"):
                self.old_entries[role] = {
                    key: (value, len(canonical_json_bytes({"key": list(key), "value": self.engine._encode(value)})))
                    for key, value in self.engine._items(roots[role], self.engine._scope(role))
                }
        self.loads, self.persisted = Counter(), set()

    def _row(self, name):
        return self.counts.setdefault(name, Counter())

    def _role(self, scope):
        for role in ("current", "events", "heads", "occurrences"):
            if scope == self.engine._scope(role):
                return role
        return "other"

    @contextmanager
    def installed(self):
        engine, packed = self.engine, self.engine.packed
        pack, load = engine._pack, packed._load_record
        lifetime, references, persist = packed._lifetime_row, engine._object_references, packed._persist

        def packing(scope, kind, items):
            items = list(items)
            role = self._role(scope)
            row = self._row(role + ("_leaf" if kind == "range-cell" else "_branch"))
            row["pack_calls"] += 1
            row["input_rows"] += len(items)
            if kind == "range-cell" and role in self.old_entries:
                old = self.old_entries[role]
                for item in items:
                    prior = old.get(tuple(item["key"]))
                    if prior is not None and item["value"] == {"inline": prior[0]}:
                        row["unchanged_input_rows"] += 1
                        row["unchanged_logical_row_bytes"] += prior[1]
            elif kind == "range-branch":
                row["preexisting_child_rows"] += sum(item["digest"] in self.old_digests for item in items)
            result = pack(scope, kind, items)
            row["output_summaries"] += len(result)
            row["output_payload_bytes"] += sum(item["used_bytes"] for item in result)
            return result

        def loaded(digest, kind):
            result = load(digest, kind)
            self.loads[digest] += 1
            self._row("authentication")["loaded_payload_bytes"] += result[1]
            return result

        def lifetime_row(digest):
            self._row("lifetime")["row_acquisitions"] += 1
            return lifetime(digest)

        def edges(digest, kind):
            result = references(digest, kind)
            self._row("lifetime")["edge_derivation_calls"] += 1
            self._row("lifetime")["derived_edges"] += len(result)
            return result

        def persisted(digest, kind, raw):
            result = persist(digest, kind, raw)
            self._row("persistence")["calls"] += 1
            self._row("persistence")["inserted_objects"] += int(result)
            if result:
                self.persisted.add(digest)
            return result

        with ExitStack() as patches:
            for owner, name, replacement in ((engine, "_pack", packing), (packed, "_load_record", loaded),
                    (packed, "_lifetime_row", lifetime_row), (engine, "_object_references", edges),
                    (packed, "_persist", persisted)):
                patches.enter_context(mock.patch.object(owner, name, new=replacement))
            yield

    def summary(self):
        return {"roles": {name: dict(values) for name, values in self.counts.items()},
                "authenticated_loads": sum(self.loads.values()), "unique_loaded_objects": len(self.loads),
                "unique_inserted_objects": len(self.persisted)}


class OwnerContentLayoutPrototypeTests(unittest.TestCase):
    @staticmethod
    def _connection():
        connection = sqlite3.connect(":memory:")
        connection.execute("CREATE TABLE owner_content_index_node (node_digest TEXT PRIMARY KEY,node_kind TEXT,node_json TEXT)")
        connection.execute("CREATE TABLE workspace_metadata (singleton INTEGER PRIMARY KEY,application_version TEXT)")
        connection.execute("INSERT INTO workspace_metadata VALUES (1,?)", (APPLICATION_VERSION,))
        connection.commit()
        return connection

    @staticmethod
    def _rows(connection):
        return connection.execute("SELECT node_digest,node_kind,node_json FROM owner_content_index_node ORDER BY node_digest").fetchall()

    @staticmethod
    def _index(connection, descriptor=None, target=None):
        index = owner_content_index.OwnerContentIndex(connection, PROFILE_SHA256, descriptor,
            compressed_storage=True, current_root_storage=True)
        if target is not None:
            index._engine = _LeafTargetIndex(index._engine.packed, leaf_target_bytes=target)
        return index

    @staticmethod
    def _source(ordinal, revision, text):
        return cost_fixture.OrdinarySaveCostDiagnosticsTests._workload_source(ordinal, revision, text)

    @classmethod
    def _inventory(cls, owners):
        sources = [cls._source(ordinal, 8, cost_fixture.OrdinarySaveCostDiagnosticsTests._workload_text(
            ordinal, 1842 if ordinal == 0 else 192)) for ordinal in range(owners)]
        return tuple((selected, source) for source in sources for selected in ("retained_history", "current_at_cut"))

    @staticmethod
    def _storage(rows):
        return {"objects": len(rows), "stored_bytes": sum(len(raw.encode("utf-8")) if isinstance(raw, str) else len(raw)
                                                         for _digest, _kind, raw in rows),
                "canonical_bytes": sum(len(decode_page_bytes(raw)) for _digest, _kind, raw in rows)}

    def _assert_oracles(self, connection, descriptor, inventory):
        # Use the ordinary, unchanged reader, including its full source audit.
        index = self._index(connection, descriptor)
        count = index.audit_sources(inventory)
        self.assertGreater(count, 0)
        cost_fixture.OrdinarySaveCostDiagnosticsTests._assert_workload_graph(self, index, self._rows(connection))
        cost_fixture.OrdinarySaveCostDiagnosticsTests._assert_workload_queries(self, index, inventory)
        return count

    def _query_readback(self, connection, descriptor, inventory, *, cut=None):
        index = self._index(connection, descriptor)
        reads = index.node_reads
        result = []
        wall, cpu = time.perf_counter(), time.process_time()
        for selected in ("current_at_cut", "retained_history"):
            for variant in ("root", "delegated"):
                for query in ("a", "ss", "Straße", "finite branch 0:", "not-in-this-synthetic-source"):
                    values = tuple(index.search_field(directory_prefix=("lexical", "project.rh", "mission.save-matrix",
                        selected, variant, "context", "content"), query=query, origin_commit_at_most=cut))
                    expected = sorted((source.kind, source.identity, source.revision)
                        for selection, source in inventory if selection == selected
                        and (cut is None or source.origin_commit <= cut)
                        and query.casefold() in source.fields[variant]["content"].casefold())
                    self.assertEqual([posting.key for posting in values], expected)
                    result.append(tuple(canonical_json_bytes(posting.to_mapping()) for posting in values))
        return result, {"wall_seconds": time.perf_counter() - wall, "cpu_seconds": time.process_time() - cpu,
                        "page_loads": index.node_reads - reads, "query_count": len(result)}

    def _assert_historical_current(self, connection, descriptor, inventory, cut):
        sources = {(source.kind, source.identity, source.revision): source
                   for selected, source in inventory if selected == "retained_history"}
        heads = {}
        for key, source in sources.items():
            if source.origin_commit <= cut:
                owner = key[:2]
                if owner not in heads or source.origin_commit > heads[owner].origin_commit:
                    heads[owner] = source

        def authenticated(item):
            reference = item["reference"]
            source = sources[(reference["kind"], reference["identity"], reference["revision"])]
            self.assertEqual(source.reference, reference)
            return source

        def head_at_cut(reference, requested_cut):
            self.assertEqual(requested_cut, cut)
            source = heads.get((reference["kind"], reference["identity"]))
            return source is not None and source.revision == reference["revision"]

        results = []
        for variant in ("root", "delegated"):
            page = owner_content_access.query_index_candidates(connection, project_id="project.rh",
                mission_id="mission.save-matrix", descriptor=descriptor, projection_variant=variant,
                kinds=("context",), fields=("content",), query="Straße", source_project_commit=cut,
                revision_scope="current_at_cut", historical_current=True, head_at_cut=head_at_cut,
                authenticated_source=authenticated, page_size=1000)
            expected = sorted((source.kind, source.identity, source.revision) for source in heads.values()
                              if "strasse" in source.fields[variant]["content"].casefold())
            self.assertEqual([(item["reference"]["kind"], item["reference"]["identity"],
                               item["reference"]["revision"]) for item in page["items"]], expected)
            self.assertFalse(page["has_more"])
            results.append(canonical_json_bytes(page))
        return results

    def _measure_delta(self, connection, original, inventory, delta, expected_inventory, target, *, retain=False):
        baseline_rows = self._rows(connection)
        connection.execute("BEGIN")
        index = self._index(connection, original, target)
        reads = index.node_reads
        with capture_operation_timing() as timing:
            wall, cpu = time.perf_counter(), time.process_time()
            after = index.apply_delta(delta)
            elapsed, cpu_elapsed = time.perf_counter() - wall, time.process_time() - cpu
        observed_rows = self._rows(connection)
        self.assertNotEqual(after, original)
        self.assertNotIn(original["root"]["digest"], {row[0] for row in observed_rows})
        audited = self._assert_oracles(connection, after, expected_inventory)
        results, queries = self._query_readback(connection, after, expected_inventory)
        cut_results, cut_queries = self._query_readback(connection, after, expected_inventory, cut=8064)
        held_current = self._assert_historical_current(connection, after, expected_inventory, 8064)
        storage = self._storage(observed_rows)
        connection.rollback()
        self.assertEqual(self._rows(connection), baseline_rows)
        # Separate replay carries attribution overhead and must reproduce this
        # arm's exact bytes/root. It is not the timed performance comparison.
        connection.execute("BEGIN")
        replay = self._index(connection, original, target)
        probe = _CopiedWork(replay, baseline_rows)
        with probe.installed():
            replay_after = replay.apply_delta(delta)
        self.assertEqual(replay_after, after)
        self.assertEqual(self._rows(connection), observed_rows)
        if retain:
            # The separately checked replay becomes the starting graph of the
            # next measured operation. The timed write already proved rollback.
            connection.commit()
        else:
            connection.rollback()
            self.assertEqual(self._rows(connection), baseline_rows)
        self.assertTrue(all(item["failed_calls"] == 0 for item in timing.snapshot().values()))
        return {"wall_seconds": elapsed, "cpu_seconds": cpu_elapsed, "page_loads": index.node_reads - reads,
                "pages_written": index.nodes_written, "owner_stage_timings": timing.snapshot(),
                "work_replay": probe.summary(), "storage": storage, "query_readback": queries,
                "held_cut_readback": cut_queries, "audited_memberships": audited,
                "same_arm_replay_root_and_rows_equal": 1, "rollback_preserved": 1,
                "reachable_graph_counts_exact": 1, "old_root_reclaimed": 1,
                "held_current_cut_after_retirement_equal": 1}, (results, cut_results, held_current), after

    def _measure_existing_layout(self, starting_descriptor, starting_rows, inventory, addition, target):
        """Two writes through the same original 4096 graph, with no rebuild."""
        connection = self._connection()
        try:
            connection.executemany("INSERT INTO owner_content_index_node VALUES (?,?,?)", starting_rows)
            connection.commit()
            self.assertEqual(self._rows(connection), starting_rows)
            report = {"starting_leaf_target_bytes": 4096, "writer_leaf_target_bytes": target,
                      "same_starting_page_rows": 1, "initial_storage": self._storage(starting_rows)}
            first_delta = owner_content_access.OwnerContentDelta(added_current=(addition,), added_retained=(addition,))
            first_inventory = inventory + (("retained_history", addition), ("current_at_cut", addition))
            report["first_new_owner"], first_result, first_descriptor = self._measure_delta(
                connection, starting_descriptor, inventory, first_delta, first_inventory, target, retain=True)
            first_rows = self._rows(connection)
            self.assertNotEqual(first_rows, starting_rows)
            revised = self._source(512, 10, addition.fields["root"]["content"].replace("assumptions", "assumptioΩs", 1))
            second_delta = owner_content_access.OwnerContentDelta(removed_current=(addition,),
                added_current=(revised,), added_retained=(revised,))
            second_inventory = tuple((selected, source) for selected, source in first_inventory
                if not (selected == "current_at_cut" and source is addition)) + (
                    ("retained_history", revised), ("current_at_cut", revised))
            report["subsequent_revision"], second_result, _second_descriptor = self._measure_delta(
                connection, first_descriptor, first_inventory, second_delta, second_inventory, target)
            self.assertEqual(self._rows(connection), first_rows)
            report["first_write_retained_for_second"] = 1
            return report, (first_result, second_result)
        finally:
            connection.close()

    def test_paired_leaf_target_cost(self):
        """Focused 4096/2048 comparison plus the actual old-layout transition."""
        inventory = self._inventory(64)
        previous = inventory[0][1]
        addition = self._source(512, 9, cost_fixture.OrdinarySaveCostDiagnosticsTests._workload_text(512, 1842))
        revision = self._source(0, 9, previous.fields["root"]["content"].replace("assumptions", "assumptioΩs", 1))
        cases = (("new_owner", addition, False), ("small_revision", revision, True))
        reports, reference, transition_reference = [], None, None
        starting_descriptor, starting_rows = None, None
        # Earlier 1024/512 measurements remain retained evidence. Do not repeat
        # that sweep to answer the newly authorized intermediate-size question.
        for target in (4096, 2048):
            connection = self._connection()
            try:
                connection.execute("BEGIN")
                index = self._index(connection, target=target)
                with capture_operation_timing() as timing:
                    wall, cpu = time.perf_counter(), time.process_time()
                    original = index.bootstrap(inventory)
                    elapsed, cpu_elapsed = time.perf_counter() - wall, time.process_time() - cpu
                connection.commit()
                self._assert_oracles(connection, original, inventory)
                if target == 4096:
                    starting_descriptor, starting_rows = original, self._rows(connection)
                report = {"leaf_target_bytes": target, "maximum_page_bytes": 4096,
                    "branch_target_bytes": 4096, "owner_count": 64, "incoming_content_utf8_bytes":
                    len(addition.fields["root"]["content"].encode("utf-8")),
                    "build": {"wall_seconds": elapsed, "cpu_seconds": cpu_elapsed,
                        "page_loads": index.node_reads, "pages_written": index.nodes_written,
                        "storage": self._storage(self._rows(connection)), "owner_stage_timings": timing.snapshot()}}
                results = []
                for name, source, replacement in cases:
                    delta = owner_content_access.OwnerContentDelta(removed_current=(previous,) if replacement else (),
                        added_current=(source,), added_retained=(source,))
                    expected = tuple((selected, old) for selected, old in inventory
                        if not (replacement and selected == "current_at_cut" and old is previous)) + (
                            ("retained_history", source), ("current_at_cut", source))
                    report[name], result, _after = self._measure_delta(connection, original, inventory, delta, expected, target)
                    results.append(result)
                if reference is None:
                    reference = results
                else:
                    self.assertEqual(results, reference)
                report["cross_layout_qualified_queries_equal"] = 1
                report["existing_layout_transition"], transition_results = self._measure_existing_layout(
                    starting_descriptor, starting_rows, inventory, addition, target)
                if transition_reference is None:
                    transition_reference = transition_results
                else:
                    self.assertEqual(transition_results, transition_reference)
                report["cross_transition_qualified_queries_equal"] = 1
                reports.append(report)
            finally:
                connection.close()
        print("RH_INDEX_LAYOUT_COST=" + json.dumps({"measurements": reports, "limits": [
            "Synthetic fixed 64-owner sources and identical new-owner/small-revision inputs; not a production speedup.",
            "One timed write per case/layout; no repeats or confidence interval. Build/readback costs are separate.",
            "Write/build timers exclude BEGIN and COMMIT; apply_delta includes synchronous lifetime retirement, not complete Store dispatch.",
            "Packing-only proxy changes current/events leaf targets; branch, maximum-entry, overflow, decoder and cache bounds remain4096/default.",
            "Detailed work counts come from a separate exact-root/byte replay; their instrumentation is excluded from timed writes.",
            "Nested owner stages overlap; do not sum them. Full apply_delta includes synchronous retirement.",
            "Unchanged row bytes are canonical expanded logical row sizes, not compact disk bytes; repeated packing counts repeated work.",
            "Logical result parity across layouts is required; physical roots legitimately differ. Each arm checks exact replay and rollback bytes.",
            "Current and retained-history searches include one/two/long Unicode queries and retained source-origin cut filtering.",
            "Historical-current adapter parity after retirement uses independently selected fixture heads; it is outside timed query readback.",
            "Query readback times include expected-source scans, assertions and result serialization; these are validation batches, not isolated query latency.",
            "Existing-layout arms copy identical4096 page rows; first new-owner write is retained before revising that owner. No rebuild occurs between these writes.",
            "Independently built2048 layout and first/subsequent4096-to2048 writes are separate scenarios, not interchangeable speedup estimates.",
            "In-memory SQLite excludes Host queue, provider, process startup and production filesystem latency.",
            "No runtime policy, public schema, migration, cache enlargement or retained overlay/backlog is installed.",
        ]}, sort_keys=True), flush=True)

    def test_leaf_target_compatibility_and_guards(self):
        """Ordinary readers, mixed layouts, held roots, size/overflow and corruption."""
        connection = self._connection()
        try:
            inventory = self._inventory(8)
            connection.execute("BEGIN")
            original = self._index(connection).bootstrap(inventory)
            connection.commit()
            original_rows = self._rows(connection)
            previous = inventory[0][1]
            connection.execute("BEGIN")
            for target, number in ((512, 9), (1024, 10), (2048, 11), (4096, 12)):
                current = self._source(0, number, previous.fields["root"]["content"] + f" correction{number}")
                delta = owner_content_access.OwnerContentDelta(removed_current=(previous,),
                    added_current=(current,), added_retained=(current,))
                index = self._index(connection, original, target)
                held = original
                with index.operation():
                    original = index.apply_delta(delta, update_lifetime=False)
                    self.assertIn(held["root"]["digest"], {row[0] for row in self._rows(connection)})
                    self._query_readback(connection, held, inventory)
                    index.retire_previous_root(held)
                inventory = tuple((selected, source) for selected, source in inventory
                    if not (selected == "current_at_cut" and source is previous)) + (
                        ("retained_history", current), ("current_at_cut", current))
                self._assert_oracles(connection, original, inventory)
                self._query_readback(connection, original, inventory, cut=8008)
                self._assert_historical_current(connection, original, inventory, 8008)
                previous = current
            # Probe the mixed-layout current graph, not merely the untouched
            # control. Missing authenticated pages must not become empty hits.
            connection.execute("SAVEPOINT corrupt_layout")
            mixed = self._index(connection, original)
            with mixed.operation():
                current_root = mixed._engine._roots(original["root"])["current"]
            connection.execute("DELETE FROM owner_content_index_node WHERE node_digest=?", (current_root["digest"],))
            with self.assertRaises(ValueError):
                tuple(self._index(connection, original).search_field(directory_prefix=("lexical", "project.rh",
                    "mission.save-matrix", "current_at_cut", "root", "context", "content"), query="absent"))
            connection.execute("ROLLBACK TO corrupt_layout")
            connection.execute("RELEASE corrupt_layout")
            connection.rollback()
            self.assertEqual(self._rows(connection), original_rows)
            # Existing maximum-size routing entries remain valid, and a truly
            # oversized entry still fails. Raw tree probes are rolled back.
            for target in (4096, 2048, 1024, 512):
                connection.execute("BEGIN")
                engine = self._index(connection, target=target)._engine
                scope = engine._scope("current")
                with engine.operation():
                    key = ("project.rh", "mission.save-matrix", "root", "context", "content", "a", "x" * 2600)
                    page = engine._tree(scope, ((key, {"present": True}),))
                    self.assertGreater(page["used_bytes"], 2048)
                    self.assertLessEqual(page["used_bytes"], 4096)
                    self.assertEqual(engine._get(page, scope, key), {"present": True})
                    self.assertIn("overflow", engine._encode("x" * 2000))
                    with self.assertRaises(ValueError):
                        engine._tree(scope, ((("x" * 6000,), {"present": True}),))
                    self.assertEqual(engine.page_bytes, 4096)
                connection.rollback()
            self.assertEqual(self._rows(connection), original_rows)
        finally:
            connection.close()
