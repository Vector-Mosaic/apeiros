from __future__ import annotations

from collections import Counter
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for path in (PACKAGE_ROOT, TEST_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from research_core.owner_content_access import OwnerContentDelta, SourceProjection
from research_core.owner_content_index import OwnerContentIndex
from research_core.owner_content_projection import PROFILE_SHA256, PROJECTION_FIELDS
from research_core.owner_content_storage import (
    decode_page_bytes, encode_page_bytes, frame_page_lifetime, page_reference_count,
)
from research_core.workspace_schema import (
    APPLICATION_VERSION, PREVIOUS_MISSION_RUNTIME_APPLICATION_VERSION,
    owner_content_compressed_storage, owner_content_current_root_storage,
)


class OwnerContentLifetimeTests(unittest.TestCase):
    def setUp(self):
        self.connection = sqlite3.connect(":memory:")
        self.addCleanup(self.connection.close)
        self.connection.execute("CREATE TABLE owner_content_index_node (node_digest TEXT PRIMARY KEY,node_kind TEXT,node_json TEXT)")

    def _source(self, revision=1, content="lemma alpha", identity="context.lifetime"):
        fields = {name: {field: content if field == "content" else identity if field == "id" else ""
                        for field in PROJECTION_FIELDS[name]["context"]}
                  for name in ("root", "delegated")}
        digest = hashlib.sha256(f"{identity}/{revision}/{content}".encode()).hexdigest()
        return SourceProjection("project.rh", "mission.lifetime", "context", identity,
                                revision, digest, revision, {}, fields, selected_at_commit=revision)

    def _index(self, descriptor=None, *, live=False):
        return OwnerContentIndex(self.connection, PROFILE_SHA256, descriptor,
                                 compressed_storage=True, current_root_storage=live)

    def _bootstrap(self, source, *, live=False):
        self.connection.execute("BEGIN")
        descriptor = self._index(live=live).bootstrap((("retained_history", source), ("current_at_cut", source)))
        self.connection.commit()
        return descriptor

    def _advance(self, descriptor, previous, current, *, live=False, update_lifetime=True):
        return self._index(descriptor, live=live).apply_delta(
            OwnerContentDelta(removed_current=(previous,), added_retained=(current,), added_current=(current,)),
            update_lifetime=update_lifetime,
        )

    def _rows(self):
        return dict((digest, (kind, stored)) for digest, kind, stored in self.connection.execute(
            "SELECT node_digest,node_kind,node_json FROM owner_content_index_node"))

    def _assert_counts(self, descriptor):
        index = self._index(descriptor, live=True)
        expected, visited, pending = Counter({descriptor["root"]["digest"]: 1}), set(), [descriptor["root"]["digest"]]
        with index.operation():
            while pending:
                digest = pending.pop()
                if digest in visited:
                    continue
                visited.add(digest)
                kind, stored = index._engine.packed._lifetime_row(digest)
                references = index._engine._object_references(digest, kind)
                expected.update(references)
                pending.extend(references)
        rows = self._rows()
        self.assertEqual(set(rows), visited)
        self.assertEqual({digest: page_reference_count(stored) for digest, (_kind, stored) in rows.items()}, dict(expected))
        return expected

    def _convert(self, descriptor):
        self.connection.execute("BEGIN")
        report = self._index(descriptor).initialize_current_root_storage()
        self.connection.commit()
        return report

    def test_lifetime_frame_preserves_bytes_and_rejects_invalid_frames(self):
        for raw in (b'{"a":1}', json.dumps({"text": "qualified " * 1000}).encode()):
            for compressed in (False, True):
                stored = encode_page_bytes(raw, compressed=compressed)
                framed = frame_page_lifetime(stored, 3)
                self.assertEqual(decode_page_bytes(framed), raw)
                self.assertEqual(page_reference_count(framed), 3)
                changed = frame_page_lifetime(framed, 7)
                self.assertEqual(changed[16:], framed[16:])
                self.assertEqual(decode_page_bytes(changed), raw)
                self.assertEqual(page_reference_count(changed), 7)
        for invalid in (b"VMRHOCI\x02", b"VMRHOCI\x02" + b"\0" * 8 + b"\x07garbage"):
            with self.assertRaises(ValueError):
                decode_page_bytes(invalid)
        self.assertTrue(owner_content_compressed_storage(PREVIOUS_MISSION_RUNTIME_APPLICATION_VERSION))
        self.assertFalse(owner_content_current_root_storage(PREVIOUS_MISSION_RUNTIME_APPLICATION_VERSION))
        self.assertTrue(owner_content_current_root_storage(APPLICATION_VERSION))

    def test_initial_prune_preserves_logical_history_and_shared_objects(self):
        first, second = self._source(), self._source(2, "lemma alpha beta")
        old = self._bootstrap(first)
        self.connection.execute("BEGIN")
        latest = self._advance(old, first, second)
        self.connection.commit()
        self.assertIn(old["root"]["digest"], self._rows())
        before = tuple(self._index(latest).iter_entries())
        before_count = len(self._rows())
        report = self._convert(latest)
        self.assertGreater(report["deleted_nodes"], 0)
        self.assertEqual(report["retained_nodes"] + report["deleted_nodes"], before_count)
        self.assertNotIn(old["root"]["digest"], self._rows())
        self.assertEqual(tuple(self._index(latest, live=True).iter_entries()), before)
        self.assertGreater(max(self._assert_counts(latest).values()), 1)

    def test_updates_reclaim_shared_map_source_and_overflow_graph(self):
        first = self._source(identity="context." + "k" * 550, content="lemma alpha " * 40)
        descriptor = self._bootstrap(first, live=True)
        self.assertTrue(any(json.loads(decode_page_bytes(stored)).get("scope") == ["overflow"]
                            for _kind, stored in self._rows().values()))
        self._assert_counts(descriptor)
        for revision in (2, 3):
            following = self._source(revision, first.fields["root"]["content"] + f" result {revision}", first.identity)
            self.connection.execute("BEGIN")
            previous_root = descriptor["root"]["digest"]
            descriptor = self._advance(descriptor, first, following, live=True)
            self.connection.commit()
            self.assertNotIn(previous_root, self._rows())
            self._assert_counts(descriptor)
            matches = tuple(self._index(descriptor, live=True).search_field(
                directory_prefix=("lexical", "project.rh", "mission.lifetime", "retained_history", "root", "context", "content"),
                query="lemma alpha"))
            self.assertEqual(len(matches), revision)
            first = following

    def test_deferred_retirement_preserves_previous_root_until_finalization(self):
        first, second = self._source(), self._source(2, "lemma beta")
        old = self._bootstrap(first, live=True)
        before, outcomes, derivations = self._rows(), [], []
        for reuse in (False, True):
            self.connection.execute("BEGIN")
            index = self._index(old, live=True)
            engine = index._engine
            with index.operation():
                with patch.object(engine, "_object_references", wraps=engine._object_references) as prepared:
                    latest = index.apply_delta(OwnerContentDelta(removed_current=(first,),
                        added_retained=(second,), added_current=(second,)), update_lifetime=False)
                # Unchanged warmed siblings need not have their values read.
                # Admission cannot turn their residency into an edge-validation duty.
                self.assertTrue(prepared.call_args_list)
                self.assertTrue(all(call.args[0] not in before for call in prepared.call_args_list))
                self.assertEqual(self._index(old, live=True).descriptor, old)
                self.assertFalse(engine._pending)
                self.assertTrue(engine._cache)
                self.assertTrue(all(key[0] == "lifetime" for key in engine._cache))
                self.assertLessEqual(len(engine._cache), engine.cache_items_limit)
                self.assertLessEqual(engine._cache_bytes, engine.cache_bytes_limit)
                for (raw, edges), _size in engine._cache.values():
                    self.assertIs(type(raw), bytes)
                    self.assertIs(type(edges), tuple)
                if not reuse:
                    # Unchanged cold finalization is the independent control.
                    engine._cache.clear()
                    engine._cache_bytes = 0
                with patch.object(engine, "_object_references", wraps=engine._object_references) as calls:
                    index.retire_previous_root(old)
                    derivations.append(calls.call_count)
                outcomes.append((latest, self._rows()))
            self.assertFalse(engine._cache)
            self.assertFalse(engine._pending)
            self.assertEqual(engine._cache_bytes, 0)
            self.assertNotIn(old["root"]["digest"], self._rows())
            self._assert_counts(latest)
            self.connection.rollback()
            self.assertEqual(self._rows(), before)
        self.assertEqual(outcomes[0], outcomes[1])
        self.assertLess(derivations[1], derivations[0])
        self._lifetime_reuse_fault_guards(old, first, second, before)
        self._lifetime_reuse_mutable_body_guard(old, first, second, before)

    def _lifetime_reuse_mutable_body_guard(self, old, first, second, before):
        self.connection.execute("BEGIN")
        index = self._index(old, live=True)
        engine = index._engine
        prepare = engine.prepare_lifetime_reuse
        def mutate_before_admission():
            candidate = next(record for key, (record, _size) in engine._cache.items()
                if key[0] == "object" and record.basic and record.newly_persisted)
            # A stale validation flag must not admit a changed pending alias.
            candidate.body["count"] += 1
            prepare()
        try:
            with patch.object(engine, "prepare_lifetime_reuse", new=mutate_before_admission):
                with self.assertRaisesRegex(ValueError, "lifetime reuse body changed"):
                    index.apply_delta(OwnerContentDelta(removed_current=(first,),
                        added_retained=(second,), added_current=(second,)))
        finally:
            self.connection.rollback()
        self.assertFalse(engine._cache)
        self.assertFalse(engine._pending)
        self.assertEqual(self._rows(), before)

    def _lifetime_reuse_fault_guards(self, old, first, second, before):
        for fault in ("payload", "kind", "count", "evicted"):
            with self.subTest(lifetime_reuse=fault):
                self.connection.execute("BEGIN")
                index = self._index(old, live=True)
                engine = index._engine
                try:
                    with index.operation():
                        latest = index.apply_delta(OwnerContentDelta(removed_current=(first,),
                            added_retained=(second,), added_current=(second,)), update_lifetime=False)
                        self.assertTrue(engine._cache)
                        _tag, digest, _kind = next(iter(engine._cache))
                        kind, stored = engine.packed._lifetime_row(digest)
                        self.assertIn(("lifetime", digest, kind), engine._cache)
                        self.assertNotIn(digest, before)
                        if fault == "payload":
                            changed = json.loads(decode_page_bytes(stored))
                            changed["count"] += 1
                            stored = frame_page_lifetime(encode_page_bytes(
                                json.dumps(changed, sort_keys=True, separators=(",", ":")).encode(), compressed=True), 0)
                            self.connection.execute("UPDATE owner_content_index_node SET node_json=? WHERE node_digest=?",
                                                    (stored, digest))
                        elif fault == "kind":
                            self.connection.execute("UPDATE owner_content_index_node SET node_kind='range-source' WHERE node_digest=?",
                                                    (digest,))
                        elif fault == "count":
                            digest = old["root"]["digest"]
                            _kind, stored = engine.packed._lifetime_row(digest)
                            self.connection.execute("UPDATE owner_content_index_node SET node_json=? WHERE node_digest=?",
                                                    (frame_page_lifetime(stored, 0), digest))
                        else:
                            # Eviction is a cold, fully checked path, not an error.
                            engine._cache.clear()
                            engine._cache_bytes = 0
                        if fault == "evicted":
                            index.retire_previous_root(old)
                            self._assert_counts(latest)
                        else:
                            with self.assertRaises(ValueError):
                                index.retire_previous_root(old)
                finally:
                    self.connection.rollback()
                self.assertFalse(engine._cache)
                self.assertFalse(engine._pending)
                self.assertEqual(self._rows(), before)

    def test_rollback_restores_retired_pages_and_reference_counts(self):
        first, second = self._source(), self._source(2, "lemma beta")
        old = self._bootstrap(first, live=True)
        before = self._rows()
        self.connection.execute("BEGIN")
        self._advance(old, first, second, live=True)
        self.connection.rollback()
        self.assertEqual(self._rows(), before)
        self._assert_counts(old)

    def test_noop_keeps_root_and_physical_counts_unchanged(self):
        source = self._source()
        descriptor = self._bootstrap(source, live=True)
        before = self._rows()
        for delta in (OwnerContentDelta(), OwnerContentDelta(removed_current=(source,),
                      added_retained=(source,), added_current=(source,))):
            self.connection.execute("BEGIN")
            index = self._index(descriptor, live=True)
            with index.operation():
                after = index.apply_delta(delta, update_lifetime=False)
                self.assertFalse(index._engine._pending)
                index.retire_previous_root(descriptor)
            self.connection.commit()
            self.assertEqual(after, descriptor)
            self.assertEqual(self._rows(), before)
            self._assert_counts(after)

    def test_failed_initialization_rolls_back_without_partial_deletion(self):
        first, second = self._source(), self._source(2, "lemma beta")
        old = self._bootstrap(first)
        self.connection.execute("BEGIN")
        latest = self._advance(old, first, second)
        self.connection.commit()
        before = self._rows()
        index = self._index(latest)
        self.connection.execute("BEGIN")
        original = index._engine.packed._lifetime_row
        seen = 0
        def fail(digest):
            nonlocal seen
            seen += 1
            if seen == 3:
                raise RuntimeError("injected lifetime failure")
            return original(digest)
        with patch.object(index._engine.packed, "_lifetime_row", side_effect=fail):
            with self.assertRaisesRegex(RuntimeError, "injected"):
                index.initialize_current_root_storage()
        self.connection.rollback()
        self.assertEqual(self._rows(), before)


class OwnerContentStoreLifetimeTests(unittest.TestCase):
    def test_stopped_conversion_and_following_write_preserve_research_and_writer(self):
        from research_core import workspace_store as store_module
        from research_core.workspace_schema import _connect_workspace
        from test_workspace_store_successor_writes import SuccessorWorkspaceWriterTests
        fixture = SuccessorWorkspaceWriterTests(methodName="runTest")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture._commit_context(context_id="context.lifetime", payload={"purpose": "retained lifetime phrase"},
            command_id="lifetime.first", expected_revision=None, expected_digest=None)
        head = fixture.store.read_context_revision("context.lifetime")
        metadata = fixture.store.read_metadata()
        epoch = fixture.store.read_active_executive_epoch(fixture.mission_id)
        with closing(_connect_workspace(fixture.store.paths.database)) as connection:
            # Construct an authentic older physical generation without changing
            # its canonical page bytes, journal, current root or research rows.
            rows = connection.execute("SELECT node_digest,node_json FROM owner_content_index_node").fetchall()
            connection.execute("BEGIN IMMEDIATE")
            for digest, stored in rows:
                connection.execute("UPDATE owner_content_index_node SET node_json=? WHERE node_digest=?",
                    (encode_page_bytes(decode_page_bytes(stored), compressed=True), digest))
            connection.execute("UPDATE workspace_metadata SET application_version=? WHERE singleton=1",
                               (PREVIOUS_MISSION_RUNTIME_APPLICATION_VERSION,))
            connection.execute("INSERT INTO owner_content_index_node VALUES (?, 'range-source', '{}')", ("f" * 64,))
            connection.commit()
        with self.assertRaises(store_module.OwnerContentIndexUnavailableError):
            fixture._commit_context(context_id="context.refused", payload={"purpose": "must convert"},
                command_id="lifetime.refused", expected_revision=None, expected_digest=None)
        request = dict(expected_project_commit=int(metadata["current_project_commit"]),
                       expected_root_digest=str(metadata["current_root_digest"]),
                       expected_canonical_authority_digest=str(metadata["canonical_authority_digest"]))
        with self.assertRaises(store_module.OwnerContentStorageMaintenanceError):
            fixture.store.maintain_owner_content_storage(**request, compact=False)
        report = fixture.store.maintain_owner_content_storage(**request, compact=True,
                                                               retained_writer_lease=fixture.lease)
        self.assertTrue(report.lifetime_initialized)
        self.assertEqual(report.deleted_nodes, 1)
        self.assertEqual(report.compaction_status, "complete")
        self.assertEqual(fixture.store.read_metadata(), metadata)
        self.assertEqual(fixture.store.read_context_revision("context.lifetime"), head)
        self.assertEqual(fixture.store.read_active_executive_epoch(fixture.mission_id), epoch)
        with fixture.store.snapshot_connection() as connection:
            old_descriptor = json.loads(connection.execute(
                "SELECT owner_content_index_json FROM transition_journal ORDER BY project_commit_no DESC LIMIT 1").fetchone()[0])
        from research_core.owner_content_pages import PageTree
        reused, engines = [], []
        original = PageTree._lifetime_references
        def lifetime_references(engine, digest, kind, stored):
            if engine._cached(("lifetime", digest, kind)) is not None:
                reused.append(digest)
            if engine not in engines:
                engines.append(engine)
            return original(engine, digest, kind, stored)
        with patch.object(PageTree, "_lifetime_references", new=lifetime_references):
            fixture._commit_context(context_id="context.lifetime", payload={"purpose": "successor lifetime phrase"},
                command_id="lifetime.next", expected_revision=int(head["revision"]), expected_digest=str(head["payload_digest"]))
        self.assertTrue(reused, "real Store finalization did not reuse its transaction-local page facts")
        self.assertTrue(engines)
        for engine in engines:
            self.assertFalse(engine._cache)
            self.assertFalse(engine._pending)
            self.assertEqual(engine._depth, 0)
        with fixture.store.snapshot_connection() as connection:
            self.assertIsNone(connection.execute("SELECT 1 FROM owner_content_index_node WHERE node_digest=?",
                                                (old_descriptor["root"]["digest"],)).fetchone())
        with fixture.store.direct_recovery_read_scope():
            historical = fixture.store.read_owner_content_search_page(mission_id=fixture.mission_id,
                projection_variant="root", kinds=("context",), fields=("content",), query="retained lifetime phrase",
                source_project_commit=int(metadata["current_project_commit"]), revision_scope="current_at_cut")
        self.assertEqual(len(historical["items"]), 1)
        self.assertEqual(fixture.store.read_metadata()["current_writer_epoch"], fixture.lease.epoch)


if __name__ == "__main__":
    unittest.main()
