"""Bounded staging-only codec experiment; no live data or runtime migration."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import time
import unittest

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for location in (PACKAGE_ROOT, TEST_ROOT):
    if str(location) not in sys.path:
        sys.path.insert(0, str(location))

from owner_content_presence_prototype import (
    EXPERIMENTAL_PROFILE_SHA256, PrototypeIndex, ShortGramPresencePosting,
)
from research_core.json_support import canonical_json_bytes
from research_core.owner_content_access import OwnerContentDelta, SourceProjection
from research_core.owner_content_index import OwnerContentIndex, lexical_directory_key
from research_core.owner_content_pages import PageTree
from research_core.owner_content_projection import PROFILE_SHA256, PROJECTION_FIELDS
from research_core.owner_content_storage import page_reference_count
from research_core.operation_timing import capture_operation_timing

PROJECT, MISSION = "project.rh", "mission.presence-prototype"


class OwnerContentPresencePrototypeTests(unittest.TestCase):
    def _connection(self):
        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        connection.execute("CREATE TABLE owner_content_index_node ("
                           "node_digest TEXT PRIMARY KEY,node_kind TEXT,node_json TEXT)")
        return connection

    @staticmethod
    def _source(identity, text, revision=1, origin=1):
        fields = {variant: {field: text if field == "content" else identity if field == "id" else ""
                            for field in PROJECTION_FIELDS[variant]["context"]}
                  for variant in ("root", "delegated")}
        return SourceProjection(PROJECT, MISSION, "context", identity, revision,
            hashlib.sha256(f"{identity}/{revision}/{text}".encode()).hexdigest(),
            origin, {}, fields, selected_at_commit=origin)

    @staticmethod
    def _inventory(current, retained):
        return tuple((selection, source) for selection, sources in (
            ("retained_history", retained), ("current_at_cut", current)) for source in sources)

    def _bootstrap(self, connection, sources, *, experimental=False, live=True):
        connection.execute("BEGIN")
        descriptor = PrototypeIndex(connection, experimental=experimental, live=live).bootstrap(
            self._inventory(sources, sources))
        connection.commit()
        return descriptor

    @staticmethod
    def _query(index, query, *, scope="current_at_cut", variant="root", after=None, cut=None):
        with closing(index.search_field(directory_prefix=("lexical", PROJECT, MISSION,
                scope, variant, "context", "content"), query=query, after=after,
                origin_commit_at_most=cut)) as postings:
            return tuple(posting.key for posting in postings)

    def _literal_queries(self, index, sources, *, scope="current_at_cut", cut=None):
        queries = ("ζ", "RH", "L2", "ß", "SS", "İ", "\u0307", "aaaa", "aaaaa",
                   "abc", "strasse", "literalneedle", "never-present-term")
        result = {}
        for variant in ("root", "delegated"):
            for query in queries:
                expected = tuple(sorted((source.kind, source.identity, source.revision)
                    for source in sources if (cut is None or source.origin_commit <= cut)
                    and query.casefold() in source.fields[variant]["content"].casefold()))
                actual = self._query(index, query, scope=scope, variant=variant, cut=cut)
                self.assertEqual(actual, expected, (variant, query, scope))
                # Numeric owner/revision cursor resumes, with no duplicate.
                if actual:
                    self.assertEqual(self._query(index, query, scope=scope, variant=variant,
                                                after=actual[0], cut=cut), actual[1:])
                result[(variant, query)] = actual
        return result

    @staticmethod
    def _storage(connection):
        count, size = connection.execute(
            "SELECT COUNT(*),COALESCE(SUM(length(node_json)),0) FROM owner_content_index_node"
        ).fetchone()
        return {"pages": count, "stored_bytes": size}

    def _assert_lifetime(self, index):
        root = index.descriptor["root"]["digest"]
        counts, visited, pending = Counter({root: 1}), set(), [root]
        with index.operation():
            while pending:
                digest = pending.pop()
                if digest in visited:
                    continue
                visited.add(digest)
                kind, _stored = index._engine.packed._lifetime_row(digest)
                children = index._engine._object_references(digest, kind)
                counts.update(children)
                pending.extend(children)
        actual = {digest: page_reference_count(stored) for digest, stored in
            index.connection.execute("SELECT node_digest,node_json FROM owner_content_index_node")}
        self.assertEqual(actual, dict(counts))

    def test_presence_queries_edits_history_and_profile_isolation(self):
        initial = (
            self._source("context.one", "x Straße ζ RH L2 İ aaaaa abXbc", origin=1),
            self._source("context.two", "abc ζ aaaa literalneedle", origin=2),
        )
        replacement = self._source("context.one", "RH ζ L2 new literalneedle", revision=10, origin=10)
        seen = []
        runtime_profile = PROFILE_SHA256
        for experimental in (False, True):
            connection = self._connection()
            descriptor = self._bootstrap(connection, initial, experimental=experimental)
            view = lambda selected=descriptor: PrototypeIndex(connection, selected, experimental=experimental)
            first = self._literal_queries(view(), initial)
            audit_initial = view().audit_sources(self._inventory(initial, initial))
            self.assertGreater(audit_initial, 0)
            directory = lexical_directory_key(PROJECT, MISSION, "current_at_cut", "root",
                                              "context", "content", "ss")
            posting = view().posting(directory, ("context", "context.one", 1))
            if experimental:
                self.assertIsInstance(posting, ShortGramPresencePosting)
                self.assertIs(posting.present, True)
                self.assertFalse(hasattr(posting, "positions"))
                self.assertNotEqual(EXPERIMENTAL_PROFILE_SHA256, PROFILE_SHA256)
                with self.assertRaisesRegex(ValueError, "descriptor/profile"):
                    OwnerContentIndex(connection, PROFILE_SHA256, descriptor,
                                      compressed_storage=True, current_root_storage=True)
            else:
                self.assertEqual(posting.positions, (6,))
            connection.execute("BEGIN")
            index = view()
            updated = index.apply_delta(OwnerContentDelta(removed_current=(initial[0],),
                added_current=(replacement,), added_retained=(replacement,)), update_lifetime=False)
            # The predecessor remains available until ordinary finalization.
            self.assertEqual(self._literal_queries(view(), initial), first)
            index.retire_previous_root(descriptor)
            connection.commit()
            current, retained = (replacement, initial[1]), initial + (replacement,)
            current_reads = self._literal_queries(view(updated), current)
            history_reads = self._literal_queries(view(updated), retained, scope="retained_history")
            held_reads = self._literal_queries(view(updated), initial, scope="retained_history", cut=2)
            self.assertGreater(view(updated).audit_sources(self._inventory(current, retained)), 0)
            self._assert_lifetime(view(updated))
            rows_before = connection.execute("SELECT * FROM owner_content_index_node ORDER BY node_digest").fetchall()
            connection.execute("BEGIN")
            removed = view(updated).apply_delta(OwnerContentDelta(removed_current=(initial[1],)))
            self._literal_queries(view(removed), (replacement,))
            self._literal_queries(view(removed), retained, scope="retained_history")
            self.assertGreater(view(removed).audit_sources(self._inventory((replacement,), retained)), 0)
            self._assert_lifetime(view(removed))
            connection.rollback()
            self.assertEqual(connection.execute("SELECT * FROM owner_content_index_node ORDER BY node_digest").fetchall(),
                             rows_before)
            seen.append((first, current_reads, history_reads, held_reads, audit_initial))
        self.assertEqual(seen[0], seen[1])
        self.assertEqual(PROFILE_SHA256, runtime_profile)

    def test_presence_source_audit_rejects_malformed_or_missing_facts(self):
        source = self._source("context.fault", "xRH aaaaa ζ", origin=1)
        connection = self._connection()
        descriptor = self._bootstrap(connection, (source,), experimental=True, live=False)
        inventory = self._inventory((source,), (source,))
        for field_key, malformed in (
            (("content", "rh"), {"present": 1}),
            (("content", "rh"), {"present": False}),
            (("content", "rh"), {"present": True, "extra": True}),
            (("content", "aaa"), {"present": True}),
            (("content", "aaa"), {"positions": [0]}),
        ):
            connection.execute("BEGIN")
            index = PrototypeIndex(connection, descriptor, experimental=True, live=False)
            engine = index._engine
            with index.operation():
                roots = engine._roots(index._root)
                identity = (PROJECT, MISSION, "root", "context", source.identity, source.revision)
                owner = identity[:-1]
                binding = engine._get(roots["occurrences"], engine._scope("occurrences"), identity)
                map_scope = engine._map_scope(owner)
                prior = engine._get(binding["map"], map_scope, field_key)
                self.assertIsNotNone(prior)
                # Corruption must actually reach authenticated bytes. The
                # ordinary update's equality/no-op check can coalesce 1 with
                # True; the prototype bootstrap also normalizes short facts.
                # Rebuild this tiny map through the base physical writer,
                # bypassing both authoring paths, then prove exact injection.
                with closing(engine._items(binding["map"], map_scope)) as actual:
                    changed_map = PageTree._tree(engine, map_scope,
                        ((key, malformed if key == field_key else value) for key, value in actual))
                observed = engine._get(changed_map, map_scope, field_key)
                self.assertEqual(canonical_json_bytes(observed), canonical_json_bytes(malformed))
                replacement = {**binding, "map": changed_map}
                changed_occurrences = engine._edit(roots["occurrences"], engine._scope("occurrences"),
                                                   {identity: (binding, replacement)})
                broken = engine._commit(engine._edit(index._root, engine._ROOT,
                    {("occurrences",): (roots["occurrences"], changed_occurrences)}))
            index._root = broken
            with self.assertRaisesRegex(ValueError, "presence|position"):
                index.audit_sources(inventory)
            connection.rollback()
        # Missing source coverage must fail even when the physical graph is valid.
        index = PrototypeIndex(connection, descriptor, experimental=True, live=False)
        with self.assertRaisesRegex(ValueError, "extra|omitted|coverage"):
            index.audit_sources(())
        directory = ("lexical", PROJECT, MISSION, "current_at_cut", "root", "context", "content", "rh")
        for length in (True, 1, -1, None):
            with self.assertRaisesRegex(ValueError, "field bound"):
                index._engine._check_short_presence({"present": True}, directory, length)

    def _cost_arm(self, source_count, *, experimental):
        connection = self._connection()
        unit = "Finite branch preserves assumptions, ζ RH L2, Straße, İ, aaaaa and exact qualifications. "
        initial = tuple(self._source(f"context.population.{number}", (f"Branch {number}: " + unit * 3)[:192],
                                     origin=number + 1) for number in range(source_count))
        created = self._source("context.target", (unit * 30)[:1842], origin=1000)
        revised = self._source("context.target", "literalneedle " + created.fields["root"]["content"],
                               revision=2, origin=1001)
        descriptor = self._bootstrap(connection, initial, experimental=experimental)
        records, results = {}, []
        current, retained = initial, initial
        for name, addition, delta in (
            ("create", created, OwnerContentDelta(added_current=(created,), added_retained=(created,))),
            ("revise", revised, OwnerContentDelta(removed_current=(created,),
                                                  added_current=(revised,), added_retained=(revised,))),
        ):
            before = self._storage(connection)
            index = PrototypeIndex(connection, descriptor, experimental=experimental)
            reads_before, written_before = index.node_reads, index.nodes_written
            with capture_operation_timing() as timings:
                wall, cpu = time.perf_counter(), time.process_time()
                connection.execute("BEGIN")
                descriptor = index.apply_delta(delta)
                connection.commit()
                elapsed_wall, elapsed_cpu = time.perf_counter() - wall, time.process_time() - cpu
            stages = timings.snapshot()
            self.assertTrue(all(stage["failed_calls"] == 0 for stage in stages.values()))
            self.assertIn("index_update", stages)
            self.assertIn("page_retirement", stages)
            records[name] = {
                "wall_seconds": elapsed_wall, "cpu_seconds": elapsed_cpu,
                "page_loads": index.node_reads - reads_before,
                "pages_written": index.nodes_written - written_before,
                "stages": stages, "storage_before": before, "storage_after": self._storage(connection),
                "cache_items_limit": index._engine.cache_items_limit,
                "cache_bytes_limit": index._engine.cache_bytes_limit,
                "peak_cache_items": index._engine.peak_cache_items,
                "peak_cache_bytes": index._engine.peak_cache_bytes,
            }
            current = tuple(source for source in current if source.identity != addition.identity) + (addition,)
            retained += (addition,)
            fresh = PrototypeIndex(connection, descriptor, experimental=experimental)
            query_reads = fresh.node_reads
            query_wall, query_cpu = time.perf_counter(), time.process_time()
            queries = self._literal_queries(fresh, current)
            records[name]["query_validation_batch_wall_seconds"] = time.perf_counter() - query_wall
            records[name]["query_validation_batch_cpu_seconds"] = time.process_time() - query_cpu
            records[name]["query_validation_batch_page_loads"] = fresh.node_reads - query_reads
            # Full relation/source and exact reachability checks stay OUTSIDE
            # the measured save, with the same checks in both arms.
            audited = fresh.audit_sources(self._inventory(current, retained))
            self.assertGreater(audited, 0)
            self._assert_lifetime(fresh)
            results.append((queries, audited))
            records[name]["audited_memberships"] = audited
            records[name]["literal_queries_equal"] = 1
            records[name]["reachable_pages_and_counts_exact"] = 1
        records["fixture"] = {"source_count": source_count,
            "create_content_utf8_bytes": len(created.fields["root"]["content"].encode()),
            "revise_content_utf8_bytes": len(revised.fields["root"]["content"].encode()),
            "full_short_offset_derivation_retained": 1}
        return records, results

    def test_paired_presence_cost(self):
        measurements = []
        for source_count in (12, 64):
            control, control_results = self._cost_arm(source_count, experimental=False)
            experiment, experiment_results = self._cost_arm(source_count, experimental=True)
            self.assertEqual(control_results, experiment_results)
            measurements.extend(({f"control_{source_count}": control},
                                 {f"presence_{source_count}": experiment}))
        print("RH_INDEX_PRESENCE_COST=" + json.dumps({"measurements": measurements, "limits": [
            "Test-only experimental profile; no runtime profile, Store migration or production deployment change.",
            "Fixed paired 12/64-source synthetic populations with identical source bytes within each pair; no production latency claim.",
            "Measured writer includes BEGIN, actual index update, retirement and COMMIT, but excludes Host, provider and process startup.",
            "Full short-gram offset derivation remains in both arms; this conservative experiment measures representation and downstream costs only.",
            "Experimental maps store exact short-gram presence, not fake positions; positional trigrams and literal query results remain checked.",
            "Actual existing page packing, current/history inverse, lifetime and cache limits are reused; descriptor/page bytes necessarily differ by profile.",
            "Source audit, query parity and exact reachability assertions occur outside the measured save; query timings are reported separately.",
            "Query validation batch timings include literal-source oracle scans, assertions and continuation requests; they are not pure single-query latency.",
            "Held-cut coverage checks retained-history origin filtering and predecessor availability before finalization, not public current-at-old-cut head selection.",
            "Stage timings are inclusive and overlap; never sum parent and child stages.",
            "In-memory SQLite excludes production filesystem and fsync costs; one pair per fixed population is not a statistical speed guarantee.",
            "The runtime old-profile reader remains unchanged; this does not establish any production format migration or mixed-profile compatibility.",
        ]}, sort_keys=True), flush=True)


if __name__ == "__main__":
    unittest.main()
