"""First semantic/atomic guards, not a complete Store/performance qualification."""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import sqlite3
import tempfile
from pathlib import Path
import unittest

from research_core.owner_content_access import OwnerContentDelta, SourceProjection, source_descriptor_entries
from rust_index_engine_adapter import RustIndexConnection, validate_descriptor


def _source(identity, revision, text, *, origin=None, selected=None, omissions=()):
    origin = revision if origin is None else origin
    fields = {"id": identity, "title": f"Context {identity}", "content": text, "relationships": ""}
    return SourceProjection("project", "mission", "context", identity, revision,
        hashlib.sha256(f"{identity}\0{revision}\0{text}".encode()).hexdigest(), origin,
        {"id": identity, "known_omissions": list(omissions)},
        {"root": fields, "delegated": fields}, selected_at_commit=origin if selected is None else selected)


def _directory(scope="current_at_cut", variant="root", kind="context"):
    return ("owner_inventory", "project", "mission", scope, variant, kind)


def _capture(origin, pending):
    descriptor = {"id": "capture:answer", "origin_epoch_id": None, "capture_kind": "output",
        "pending_state": pending, "opaque": {"$serde_json::private::Number": "123"}}
    fields = {"id": "capture:answer", "title": "Captured answer", "content": json.dumps(descriptor, ensure_ascii=False), "relationships": "null"}
    return SourceProjection("project", "mission", "capture", "answer", origin, "c" * 64,
        origin, {"executive_epoch_id": None, "capture_kind": "output"}, {"root": fields},
        source_origin_commit=5, inventory_metadata={"capture_descriptor": descriptor})


def _keys(index, scope="current_at_cut", variant="root"):
    return [posting.key for posting in index.postings(_directory(scope, variant))]


class RustIndexEnginePrototypeTests(unittest.TestCase):
    def _connection(self, path):
        connection = sqlite3.connect(path, isolation_level=None)
        self.addCleanup(connection.close)
        return connection, RustIndexConnection(connection)

    def _import(self, connection, bridge, retained, current):
        connection.execute("BEGIN IMMEDIATE")
        bridge.begin_import()
        # Different bounded batches exercise the native overlay before publish.
        for source in retained:
            descriptor = bridge.import_batch(retained=[source])
        descriptor = bridge.import_batch(current=current)
        bridge.finalize(None, descriptor)
        connection.execute("COMMIT")
        return descriptor

    def _assert_source_oracle(self, bridge, descriptor, retained, current):
        index = bridge.index(descriptor)
        for scope, sources in (("current_at_cut", current), ("retained_history", retained)):
            for variant in ("root", "delegated"):
                self.assertEqual(_keys(index, scope, variant),
                    sorted((source.kind, source.identity, source.revision) for source in sources))
                for query in ("shared", "phase-zero", "phase-one", "phase-two", "abcd", "never-present"):
                    expected = sorted((source.kind, source.identity, source.revision) for source in sources
                        if query.casefold() in source.fields[variant]["content"].casefold())
                    actual = [posting.key for posting in index.search_field(
                        directory_prefix=("lexical", "project", "mission", scope, variant, "context", "content"),
                        query=query, origin_commit_at_most=10000)]
                    self.assertEqual(actual, expected, (scope, variant, query))

    def _multilevel_revision_deletion(self):
        """Actual extension pages, not Rust unit tests or a timing fixture."""
        with tempfile.TemporaryDirectory(prefix="rhx-tree-") as directory:
            connection, bridge = self._connection(Path(directory) / "fixture.sqlite3")
            # Long valid logical owners put useful pressure on actual page
            # fences. The finite fixture must prove it reached height >= 2.
            original = [_source(f"owner-{n:03d}-" + hashlib.sha256(str(n).encode()).hexdigest() * 3,
                1, f"shared phase-zero abcd owner {n:03d}") for n in range(64)]
            connection.execute("BEGIN IMMEDIATE")
            bridge.begin_import()
            for begin in range(0, len(original), 16):
                batch = original[begin:begin + 16]
                descriptor = bridge.import_batch(retained=batch, current=batch)
            bridge.finalize(None, descriptor)
            connection.execute("COMMIT")
            manifest = json.loads(connection.execute("SELECT manifest FROM rhx_index_meta").fetchone()[0])
            initial_height = max(root["height"] for root in manifest["roots"].values() if root)
            self.assertGreaterEqual(initial_height, 2, "fixture failed to exercise a multilevel tree")
            initial_pages = connection.execute("SELECT count(*) FROM rhx_index_pages").fetchone()[0]
            retained, current = list(original), list(original)
            self._assert_source_oracle(bridge, descriptor, retained, current)
            for revision, phase in ((2, "one"), (3, "two"), (10, "one")):
                old = current[:8]
                added = [_source(source.identity, revision,
                    f"shared phase-{phase} abc -- bcd owner {n:03d}", origin=200 + revision)
                    for n, source in enumerate(old)]
                delta = OwnerContentDelta(removed_current=tuple(old),
                    added_current=tuple(added), added_retained=tuple(added))
                connection.execute("BEGIN IMMEDIATE")
                successor = bridge.index(descriptor)
                successor.apply_delta(delta, update_lifetime=False)
                self._assert_source_oracle(bridge, descriptor, retained, current)
                expected_retained, expected_current = retained + added, added + current[8:]
                self._assert_source_oracle(bridge, successor.descriptor, expected_retained, expected_current)
                successor.retire_previous_root(descriptor)
                connection.execute("COMMIT")
                descriptor, retained, current = successor.descriptor, expected_retained, expected_current
                self._assert_source_oracle(bridge, descriptor, retained, current)
            # Remove almost every owner and all of its retained revisions.
            # This exercises local underflow/merge and the retained event-run
            # successor repairs, without asking a separate compactor to help.
            survivor = current[-1]
            removed_current = [source for source in current if source.identity != survivor.identity]
            removed_retained = [source for source in retained if source.identity != survivor.identity]
            kept_retained = [source for source in retained if source.identity == survivor.identity]
            connection.execute("BEGIN IMMEDIATE")
            successor = bridge.index(descriptor)
            successor.apply_delta(OwnerContentDelta(removed_current=tuple(removed_current),
                removed_retained=tuple(removed_retained)), update_lifetime=False)
            self._assert_source_oracle(bridge, descriptor, retained, current)
            self._assert_source_oracle(bridge, successor.descriptor, kept_retained, [survivor])
            successor.retire_previous_root(descriptor)
            connection.execute("COMMIT")
            descriptor = successor.descriptor
            self._assert_source_oracle(bridge, descriptor, kept_retained, [survivor])
            self.assertLess(connection.execute("SELECT count(*) FROM rhx_index_pages").fetchone()[0], initial_pages)
            manifest = json.loads(connection.execute("SELECT manifest FROM rhx_index_meta").fetchone()[0])
            self.assertLess(max(root["height"] for root in manifest["roots"].values() if root), initial_height)
            rows = {table: connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                for table in ("rhx_index_meta", "rhx_index_pages", "rhx_index_blobs")}
            final_delta = OwnerContentDelta(removed_current=(survivor,), removed_retained=tuple(kept_retained))
            for commit in (False, True):
                connection.execute("BEGIN IMMEDIATE")
                empty = bridge.index(descriptor)
                empty.apply_delta(final_delta, update_lifetime=False)
                self._assert_source_oracle(bridge, empty.descriptor, [], [])
                empty.retire_previous_root(descriptor)
                connection.execute("COMMIT" if commit else "ROLLBACK")
                bridge.abort()
                if not commit:
                    self.assertEqual(rows, {table: connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                        for table in rows})
                    self._assert_source_oracle(bridge, descriptor, kept_retained, [survivor])
                else:
                    self._assert_source_oracle(bridge, empty.descriptor, [], [])
                    manifest = json.loads(connection.execute("SELECT manifest FROM rhx_index_meta").fetchone()[0])
                    self.assertTrue(all(root is None for root in manifest["roots"].values()))
                    self.assertEqual(connection.execute("SELECT count(*) FROM rhx_index_pages").fetchone()[0], 0)
                    self.assertEqual(connection.execute("SELECT count(*) FROM rhx_index_blobs").fetchone()[0], 0)

    def test_same_transaction_bridge(self):
        with tempfile.TemporaryDirectory(prefix="rhx-bridge-") as directory:
            connection, bridge = self._connection(Path(directory) / "fixture.sqlite3")
            connection.execute("CREATE TABLE scientific_records(revision INTEGER PRIMARY KEY)")
            old = _source("stable", 1, "old exact value")
            descriptor = self._import(connection, bridge, [old], [old])
            initial_rows = {table: connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                for table in ("rhx_index_meta", "rhx_index_pages", "rhx_index_blobs")}
            connection.execute("INSERT INTO scientific_records VALUES(1)")
            new = _source("stable", 2, "new exact value")
            delta = OwnerContentDelta(removed_current=(old,), added_current=(new,), added_retained=(new,))
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT INTO scientific_records VALUES(2)")
            successor = bridge.index(descriptor)
            successor.apply_delta(delta, update_lifetime=False)
            self.assertEqual(_keys(bridge.index(descriptor)), [("context", "stable", 1)])
            self.assertEqual(initial_rows, {table: connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                for table in initial_rows})
            self.assertEqual(_keys(successor), [("context", "stable", 2)])
            successor.retire_previous_root(descriptor)
            # Simulate a later Store validator rejecting after native finalization.
            connection.execute("ROLLBACK")
            bridge.abort()
            self.assertEqual(connection.execute("SELECT * FROM scientific_records").fetchall(), [(1,)])
            self.assertEqual(_keys(bridge.index(descriptor)), [("context", "stable", 1)])
            self.assertEqual(initial_rows, {table: connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                for table in initial_rows})
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT INTO scientific_records VALUES(2)")
            successor = bridge.index(descriptor)
            successor.apply_delta(delta, update_lifetime=False)
            new_descriptor = successor.descriptor
            successor.retire_previous_root(descriptor)
            connection.execute("COMMIT")
            self.assertEqual(connection.execute("SELECT * FROM scientific_records").fetchall(), [(1,), (2,)])
            self.assertEqual(_keys(bridge.index(new_descriptor)), [("context", "stable", 2)])
            self.assertEqual(_keys(bridge.index(new_descriptor), "retained_history"),
                [("context", "stable", 1), ("context", "stable", 2)])
            with self.assertRaises(sqlite3.DatabaseError):
                connection.execute("SELECT load_extension(?)", ("ignored.so",)).fetchone()
            connection.execute("CREATE VIEW unsafe_native_view AS SELECT rhx_stats()")
            with self.assertRaises(sqlite3.DatabaseError):
                connection.execute("SELECT * FROM unsafe_native_view").fetchone()
            with self.assertRaises(sqlite3.DatabaseError):
                connection.execute("SELECT rhx_read(?,?)", (json.dumps(new_descriptor), '{"op":"postings","op":"posting"}')).fetchone()
            with self.assertRaises(sqlite3.DatabaseError):
                bridge._call("rhx_read", new_descriptor, {"op": "seek_at_cut"})
            # A stale pending descriptor is rejected after rollback even before
            # the adapter performs its explicit state cleanup.
            connection.execute("BEGIN IMMEDIATE")
            pending = bridge.index(new_descriptor)
            latest = _source("stable", 3, "third value")
            pending.apply_delta(OwnerContentDelta(removed_current=(new,), added_current=(latest,), added_retained=(latest,)), update_lifetime=False)
            connection.execute("ROLLBACK")
            with self.assertRaises(sqlite3.DatabaseError):
                _keys(pending)
            bridge.abort()
            self.assertEqual(_keys(bridge.index(new_descriptor)), [("context", "stable", 2)])

            # The outer operation cleanup cannot abort a live nested read, but
            # must clear failed native state after Store has rolled back.
            failed = bridge.index(new_descriptor)
            with failed.operation():
                connection.execute("BEGIN IMMEDIATE")
                wrong = replace(new, payload_digest="0" * 64)
                with self.assertRaises(sqlite3.DatabaseError):
                    failed.apply_delta(OwnerContentDelta(removed_current=(wrong,)), update_lifetime=False)
                connection.execute("ROLLBACK")
            self.assertFalse(bridge.stats()["staged"])
            self.assertEqual(validate_descriptor(new_descriptor,
                projection_profile_digest=bridge.profile_digest), new_descriptor)
            with self.assertRaises(ValueError):
                validate_descriptor({**new_descriptor, "root_digest": int("1" * 64)},
                    projection_profile_digest=bridge.profile_digest)

            # Physical corruption is an error; hash failure is not an empty page.
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("UPDATE rhx_index_pages SET body=x'000102'")
            with self.assertRaises(sqlite3.DatabaseError):
                _keys(bridge.index(new_descriptor))
            connection.execute("ROLLBACK")

    def test_native_index_semantics(self):
        with tempfile.TemporaryDirectory(prefix="rhx-semantics-") as directory:
            connection, bridge = self._connection(Path(directory) / "fixture.sqlite3")
            retained = [
                _source("ordered", 1, "Straße ﬃ İ ζ 𐐀 abab abcd", origin=1),
                _source("ordered", 2, "Straße abcd abab", origin=2),
                _source("ordered", 10, "same grammar but abc --- bcd", origin=10),
                _source("ordered", 100, "STRASSE ζ correction", origin=100, omissions=("unproved",)),
                _source("other\0𐐀", 2**100, "abc separated bcd ss", origin=101),
            ]
            current = retained[-2:]
            descriptor = self._import(connection, bridge, retained, current)
            index = bridge.index(descriptor)
            for scope, sources in (("current_at_cut", current), ("retained_history", retained)):
                for variant in ("root", "delegated"):
                    expected = sorted((s.kind, s.identity, s.revision) for s in sources)
                    self.assertEqual(_keys(index, scope, variant), expected)
                    for query in ("s", "ss", "Straße", "ffi", "i\u0307", "ζ", "𐐨", "abab", "abcd", "missing"):
                        actual = [p.key for p in index.search_field(
                            directory_prefix=("lexical", "project", "mission", scope, variant, "context", "content"),
                            query=query, origin_commit_at_most=101)]
                        literal = sorted((s.kind, s.identity, s.revision) for s in sources
                            if query.casefold() in s.fields[variant]["content"].casefold())
                        self.assertEqual(actual, literal, (scope, variant, query))
                    # Different page sizes/continuations retain numeric revisions.
                    after = None
                    seen = []
                    for limit in (1, 2, 3, 2, 1, 4):
                        page = bridge._call("rhx_read", descriptor, {"op": "postings",
                            "directory": list(_directory(scope, variant)), "after": after, "limit": limit})
                        seen.extend(tuple(row["key"]) for row in page["items"])
                        if not page["has_more"]:
                            break
                        after = page["next_after"]
                    self.assertEqual(seen, expected)
            expected_entries = {}
            for scope, sources in (("retained_history", retained), ("current_at_cut", current)):
                for source in sources:
                    for key, posting in source_descriptor_entries(source, scope):
                        expected_entries[(key, posting.key)] = posting.to_mapping()
            for (key, posting_key), expected in expected_entries.items():
                self.assertEqual(index.posting(key, posting_key).to_mapping(), expected)
            # Long-query negatives with every trigram but wrong relative offsets
            # must not become matches; this is distinct from short-gram presence.
            source = current[0]
            changed = _source(source.identity, 101, "abc --- bcd and STRASSE", origin=102)
            connection.execute("BEGIN IMMEDIATE")
            successor = bridge.index(descriptor)
            successor.apply_delta(OwnerContentDelta(removed_current=(source,), added_current=(changed,), added_retained=(changed,)), update_lifetime=False)
            self.assertEqual(_keys(index), sorted((s.kind, s.identity, s.revision) for s in current))
            successor.retire_previous_root(descriptor)
            connection.execute("COMMIT")
            descriptor = successor.descriptor
            self.assertEqual([p.key for p in successor.search_field(directory_prefix=("lexical", "project", "mission", "current_at_cut", "root", "context", "content"), query="abcd", origin_commit_at_most=102)], [])
            self.assertEqual(list(successor.postings(("current_field_presence", "project", "mission", "context", "known_omissions"))), [])
            # Preimage failure is a transaction failure, not a partial mutation.
            connection.execute("BEGIN IMMEDIATE")
            bad = replace(changed, payload_digest="0" * 64)
            with self.assertRaises(sqlite3.DatabaseError):
                bridge.index(descriptor).apply_delta(OwnerContentDelta(removed_current=(bad,)), update_lifetime=False)
            connection.execute("ROLLBACK")
            bridge.abort()

            # Root Capture descriptors are genuine distinct historical
            # projection occurrences of one immutable custody reference.
            old_capture, new_capture = _capture(5, "pending"), _capture(15, "preserved")
            connection.execute("BEGIN IMMEDIATE")
            capture_index = bridge.index(descriptor)
            capture_index.apply_delta(OwnerContentDelta(added_retained=(old_capture, new_capture), added_current=(new_capture,)), update_lifetime=False)
            capture_index.retire_previous_root(descriptor)
            connection.execute("COMMIT")
            descriptor = capture_index.descriptor
            for scope, values in (("current_at_cut", [new_capture]), ("retained_history", [old_capture, new_capture])):
                postings = list(capture_index.postings(_directory(scope, "root", "capture")))
                self.assertEqual([p.key[2] for p in postings], [s.revision for s in values])
                for posting, source in zip(postings, values):
                    self.assertEqual(posting.metadata["capture_descriptor"], dict(source.inventory_metadata["capture_descriptor"]))
                    self.assertEqual(posting.metadata["reference"]["revision"], 0)
                    self.assertEqual(posting.source_origin_commit, 5)
            selector = ("capture_epoch_kind", "project", "mission", "current_at_cut", "root", "capture", "none", "", "output")
            self.assertEqual([p.key for p in capture_index.postings(selector)], [("capture", "answer", 15)])
            self.assertEqual(_keys(bridge.index(descriptor)), sorted([("context", changed.identity, changed.revision), ("context", current[1].identity, current[1].revision)]))
            # Removing an authenticated page cannot be interpreted as no matches.
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("DELETE FROM rhx_index_pages")
            with self.assertRaises(sqlite3.DatabaseError):
                _keys(bridge.index(descriptor))
            connection.execute("ROLLBACK")
        self._multilevel_revision_deletion()
