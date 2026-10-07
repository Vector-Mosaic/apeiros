"""First semantic/atomic guards, not a complete Store/performance qualification."""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import sqlite3
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from research_core.owner_content_access import OwnerContentDelta, SourceProjection, source_descriptor_entries
from rust_index_engine_adapter import RustIndexConnection, source_envelope, validate_descriptor
import rust_index_engine_adapter as adapter_module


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

    def _read_audit_blob(self, index, digest):
        output, offset = bytearray(), 0
        while True:
            page = index.audit_blob(digest, offset=offset, limit_bytes=31 if offset == 0 else 1048576)
            self.assertEqual((page["digest"], page["offset"]), (digest, offset))
            chunk = bytes.fromhex(page["body_hex"])
            output.extend(chunk)
            self.assertGreater(page["refs"], 0)
            if not page["has_more"]:
                self.assertEqual(len(output), page["total_bytes"])
                break
            self.assertEqual(page["next_offset"], offset + len(chunk))
            self.assertGreater(page["next_offset"], offset)
            offset = page["next_offset"]
        self.assertEqual(hashlib.sha256(output).hexdigest(), digest)
        return json.loads(output)

    def _read_audit_content(self, index, source, kind, *, field=None):
        # Deliberately tiny fixture-only assembly. Production verification uses
        # durable cursors and compares these bounded pages without reassembly.
        rows, after = [], None
        while True:
            page = index.audit_content(source, kind, field=field, after=after, limit_bytes=17)
            rows.extend(page["items"])
            if not page["has_more"]:
                self.assertIsNone(page["next_after"])
                return rows
            self.assertTrue(page["items"])
            self.assertNotEqual(page["next_after"], after)
            after = page["next_after"]

    def _audit_contract_and_corruption(self):
        with tempfile.TemporaryDirectory(prefix="rhx-audit-") as directory:
            connection, bridge = self._connection(Path(directory) / "fixture.sqlite3")
            old = _source("audit-a", 1, "Straße abc", omissions=("conditional",))
            new = _source("audit-a", 2, "STRASSE bcd")
            other = _source("audit-b", 3, "ζ abc")
            retained, current = [old, new, other], [new, other]
            descriptor = self._import(connection, bridge, retained, current)
            index = bridge.index(descriptor)
            snapshot = {table: connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                for table in ("rhx_index_meta", "rhx_index_pages", "rhx_index_blobs", "rhx_index_blob_refs")}
            report = index.audit_structure()
            self.assertTrue(report["complete_graph"])
            self.assertFalse(report["source_relation_checked"])
            exported = {}
            for role in ("current", "events", "heads", "occurrences", "ordinary"):
                rows, after = {}, None
                while True:
                    page = index.audit_rows(role, after=after, limit=1 if after is None else 7)
                    for row in page["items"]:
                        key = tuple(row["key"])
                        self.assertNotIn(key, rows)
                        if rows:
                            self.assertGreater(key, next(reversed(rows)))
                        rows[key] = row["value"]
                    if not page["has_more"]:
                        break
                    self.assertTrue(page["items"])
                    self.assertEqual(tuple(page["next_after"]), next(reversed(rows)))
                    after = page["next_after"]
                self.assertEqual(len(rows), report["roles"][role]["rows"])
                exported[role] = rows
            # Independent literal Python expectations cover every exported row,
            # including absence of extra memberships; native roots are not the
            # expected scientific relation.
            expected = {role: {} for role in ("current", "events", "heads", "ordinary")}
            occurrences, histories = {}, {}
            for scope, sources in (("retained_history", retained), ("current_at_cut", current)):
                for source in sources:
                    for directory_key, posting in source_descriptor_entries(source, scope):
                        expected["ordinary"][directory_key + posting.key] = posting.to_mapping()
                    for variant, fields in source.fields.items():
                        owner = (source.project_id, source.mission_id, variant, source.kind, source.identity)
                        key = owner + (source.revision,)
                        entry = occurrences.setdefault(key, {"source": source, "current": False, "retained": False})
                        entry["current" if scope == "current_at_cut" else "retained"] = True
                        facts = {(name, text.casefold()[offset:offset + width])
                            for name, text in fields.items() for width in (1, 2, 3)
                            for offset in range(len(text.casefold()) - width + 1)}
                        if scope == "current_at_cut":
                            expected["heads"][owner] = {"revision": source.revision}
                            for field, gram in facts:
                                expected["current"][owner[:4] + (field, gram, owner[4])] = True
                        else:
                            histories.setdefault(owner, []).append((source.revision, facts))
            for owner, history in histories.items():
                previous = set()
                for revision, facts in sorted(history):
                    for field, gram in facts ^ previous:
                        expected["events"][owner[:4] + (field, gram, owner[4], revision)] = (field, gram) in facts
                    previous = facts
            for role, rows in expected.items():
                self.assertEqual(exported[role], rows, role)
            self.assertEqual(set(exported["occurrences"]), set(occurrences))
            for key, binding in exported["occurrences"].items():
                expected_source = occurrences[key]
                self.assertEqual((binding["current"], binding["retained"]),
                    (expected_source["current"], expected_source["retained"]))
                source = expected_source["source"]
                block = self._read_audit_blob(index, binding["source"])
                metadata = source_envelope(source)
                metadata.pop("document"); metadata.pop("fields"); metadata["variant"] = key[2]
                metadata_rows = self._read_audit_content(index, binding["source"], "metadata")
                metadata_bytes = bytearray()
                for row in metadata_rows:
                    self.assertEqual(row["offset"], len(metadata_bytes))
                    metadata_bytes.extend(bytes.fromhex(row["body_hex"]))
                self.assertEqual(json.loads(metadata_bytes), metadata)
                for scope, block_name in (("retained_history", "ordinary_retained"), ("current_at_cut", "ordinary_current")):
                    ordinary = {}
                    for directory_key, posting in source_descriptor_entries(source, scope):
                        variant = directory_key[4] if directory_key[0] != "current_field_presence" else (
                            "root" if "root" in source.fields else sorted(source.fields)[0])
                        if variant == key[2]:
                            ordinary[(directory_key, posting.key)] = posting.to_mapping()
                    ordinary_bytes = {}
                    for row in self._read_audit_content(index, binding["source"], block_name):
                        key_parts = (tuple(row["directory"]), tuple(row["key"]))
                        body = ordinary_bytes.setdefault(key_parts, bytearray())
                        self.assertEqual(row["offset"], len(body))
                        body.extend(bytes.fromhex(row["body_hex"]))
                    self.assertEqual({k: json.loads(v) for k, v in ordinary_bytes.items()}, ordinary)
                self.assertEqual(set(block["fields"]), set(source.fields[key[2]]))
                for name, digest in block["fields"].items():
                    field = self._read_audit_blob(index, digest)
                    text = source.fields[key[2]][name].casefold()
                    self.assertEqual(field["type"], "field-v2")
                    actual_text = ""
                    for row in self._read_audit_content(index, binding["source"], "text", field=name):
                        self.assertEqual(row["offset"], len(actual_text.encode("utf-8")))
                        self.assertEqual(row["scalar_offset"], len(actual_text))
                        actual_text += bytes.fromhex(row["body_hex"]).decode("utf-8")
                    self.assertEqual(actual_text, text)
                    self.assertEqual([r["gram"] for r in self._read_audit_content(
                        index, binding["source"], "short_grams", field=name)], sorted({text[n:n + width]
                        for width in (1, 2) for n in range(len(text) - width + 1)}))
                    positions = {}
                    for offset in range(len(text) - 2):
                        positions.setdefault(text[offset:offset + 3], []).append(offset)
                    actual_positions = {}
                    for row in self._read_audit_content(index, binding["source"], "positions", field=name):
                        actual_positions.setdefault(row["gram"], []).append(row["position"])
                    self.assertEqual(actual_positions, positions)
            self.assertEqual(snapshot, {table: connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                for table in snapshot})
            # These are deliberate disposable corruption injections, not an
            # admitted Store schema or alterations to original science.
            corruptions = (
                "INSERT INTO rhx_index_pages SELECT 999999,body FROM rhx_index_pages LIMIT 1",
                "UPDATE rhx_index_blob_refs SET refs=refs+1",
                "DELETE FROM rhx_index_blobs WHERE digest=(SELECT min(digest) FROM rhx_index_blobs)",
                "DELETE FROM rhx_index_blob_refs WHERE digest=(SELECT min(digest) FROM rhx_index_blob_refs)",
                "UPDATE rhx_index_pages SET body=x'000102' WHERE id=(SELECT min(id) FROM rhx_index_pages)",
                "INSERT INTO rhx_index_blobs VALUES('" + hashlib.sha256(b'{}').hexdigest() + "',x'7b7d')",
                "INSERT INTO rhx_index_blob_refs VALUES('" + hashlib.sha256(b'{}').hexdigest() + "',1)",
            )
            for sql in corruptions:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(sql)
                with self.assertRaises(sqlite3.DatabaseError, msg=sql):
                    index.audit_structure()
                connection.execute("ROLLBACK")
            replacement = _source(new.identity, 4, "later exact value")
            delta = OwnerContentDelta(removed_current=(new,), added_current=(replacement,), added_retained=(replacement,))
            for table in ("temp.rhx_stage_pages", "rhx_index_meta"):
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(f"CREATE TEMP TRIGGER refuse_write BEFORE INSERT ON {table} BEGIN SELECT RAISE(IGNORE); END")
                successor = bridge.index(descriptor)
                with self.assertRaisesRegex(sqlite3.DatabaseError, "affected 0 rows"):
                    successor.apply_delta(delta)
                connection.execute("ROLLBACK")
                bridge.abort()
                self.assertEqual(snapshot, {name: connection.execute(f"SELECT * FROM {name} ORDER BY 1").fetchall()
                    for name in snapshot})

    def _immutable_blob_count_separation(self):
        with tempfile.TemporaryDirectory(prefix="rhx-blob-counts-") as directory:
            connection, bridge = self._connection(Path(directory) / "fixture.sqlite3")
            text = "Straße abc xyz " * 2048
            old, new = _source("unchanged-fields", 1, text), _source("unchanged-fields", 2, text)
            descriptor = self._import(connection, bridge, [old], [old])
            bodies = dict(connection.execute("SELECT digest,body FROM rhx_index_blobs"))
            fields = {digest: body for digest, body in bodies.items()
                if body.startswith(b"{") and json.loads(body)["type"] == "field-v2"}
            # field-v2 is a small manifest; its immutable RHXBLK02 text bodies
            # carry the large content whose reuse must not restage any bytes.
            text_roots = {manifest["text"]["digest"] for body in fields.values()
                if (manifest := json.loads(body))["text"] is not None}
            text_bodies = {digest: bodies[digest] for digest in text_roots}
            self.assertTrue(all(body.startswith(b"RHXBLK02") for body in text_bodies.values()))
            self.assertGreater(max(map(len, text_bodies.values())), 16384)
            before = bridge.stats()["counters"]
            connection.execute("BEGIN IMMEDIATE")
            successor = bridge.index(descriptor)
            successor.apply_delta(OwnerContentDelta(removed_current=(old,), added_current=(new,),
                added_retained=(new,)), update_lifetime=False)
            staged = dict(connection.execute("SELECT digest,body FROM temp.rhx_stage_blobs"))
            staged_reused_bytes = sum(len(body) for digest, body in staged.items() if digest in bodies)
            self.assertEqual(staged_reused_bytes, 0)
            self.assertTrue(staged)
            self.assertTrue(all(body.startswith(b"{") and json.loads(body)["type"] == "source-v2" for body in staged.values()))
            self.assertTrue(set(fields).issubset(dict(connection.execute("SELECT digest,refs FROM temp.rhx_stage_blob_refs"))))
            staged_bytes = sum(map(len, staged.values()))
            middle = bridge.stats()["counters"]
            self.assertEqual(middle.get("blob_body_bytes_staged", 0) - before.get("blob_body_bytes_staged", 0), staged_bytes)
            self.assertEqual(dict(connection.execute("SELECT digest,body FROM rhx_index_blobs")), bodies)
            successor.retire_previous_root(descriptor)
            connection.execute("COMMIT")
            descriptor = successor.descriptor
            after = bridge.stats()["counters"]
            self.assertEqual(after.get("blob_body_bytes_flushed", 0) - before.get("blob_body_bytes_flushed", 0), staged_bytes)
            final_bodies = dict(connection.execute("SELECT digest,body FROM rhx_index_blobs"))
            self.assertEqual({digest: final_bodies[digest] for digest in fields}, fields)
            self.assertEqual({digest: final_bodies[digest] for digest in text_bodies}, text_bodies)
            self.assertEqual(set(final_bodies) - set(bodies), set(staged))
            self.assertTrue(bridge.index(descriptor).audit_structure()["complete_graph"])
            current_snapshot = {table: connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                for table in ("rhx_index_meta", "rhx_index_pages", "rhx_index_blobs", "rhx_index_blob_refs")}
            field_digest = next(iter(fields))
            newest = _source(new.identity, 3, text)
            for table in ("rhx_index_blobs", "rhx_index_blob_refs"):
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(f"DELETE FROM {table} WHERE digest=?", (field_digest,))
                with self.assertRaises(sqlite3.DatabaseError):
                    bridge.index(descriptor).apply_delta(OwnerContentDelta(removed_current=(new,),
                        added_current=(newest,), added_retained=(newest,)))
                connection.execute("ROLLBACK")
                bridge.abort()
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("UPDATE rhx_index_blob_refs SET refs=1 WHERE digest=?", (field_digest,))
            with self.assertRaisesRegex(sqlite3.DatabaseError, "count underflow"):
                bridge.index(descriptor).apply_delta(OwnerContentDelta(removed_current=(new,), removed_retained=(old, new)))
            connection.execute("ROLLBACK")
            bridge.abort()
            self.assertEqual(current_snapshot, {table: connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                for table in current_snapshot})

    def _assert_gram_intersection_work(self, bridge, descriptor, sources):
        measured = {}
        for scope in ("current_at_cut", "retained_history"):
            for query in ("abczzzaa", "abczzzzy"):
                before = bridge.stats()["counters"]
                actual = [posting.key for posting in bridge.index(descriptor).search_field(
                    directory_prefix=("lexical", "project", "mission", scope, "root", "context", "content"),
                    query=query, origin_commit_at_most=10000)]
                after = bridge.stats()["counters"]
                expected = sorted((source.kind, source.identity, source.revision) for source in sources
                    if query in source.fields["root"]["content"])
                self.assertEqual(actual, expected)
                delta = {name: after.get(name, 0) - before.get(name, 0) for name in (
                    "lexical_candidate_occurrences", "candidate_field_utf8_bytes",
                    "current_gram_membership_seeks", "retained_gram_run_seeks",
                    "retained_intersection_occurrence_seeks", "page_loads")}
                # A common first gram cannot cause source reads for every
                # owner. The rare positive loads only its real candidate; the
                # absent later gram loads no candidate or occurrence bodies.
                self.assertEqual(delta["lexical_candidate_occurrences"], len(expected))
                if not expected:
                    self.assertEqual(delta["candidate_field_utf8_bytes"], 0)
                    self.assertEqual(delta["retained_intersection_occurrence_seeks"], 0)
                grams = len({query[n:n + 3] for n in range(len(query) - 2)})
                seek_name = "current_gram_membership_seeks" if scope == "current_at_cut" else "retained_gram_run_seeks"
                self.assertLessEqual(delta[seek_name], 8 * (grams + 1))
                measured[(scope, query)] = delta
        return measured

    def _intersection_run_edges(self):
        with tempfile.TemporaryDirectory(prefix="rhx-runs-") as directory:
            connection, bridge = self._connection(Path(directory) / "fixture.sqlite3")
            texts = ["abc bcz czz zzz zza zaa", "abczzz", "bcz czz zza zaa",
                "abczzzaa", "abcxxx", "abczzzaa"]
            retained = [_source("run-owner", revision, text) for revision, text in enumerate(texts, 1)]
            descriptor = self._import(connection, bridge, retained, retained[-1:])
            for cut in (3, 4, 6):
                expected = [(source.kind, source.identity, source.revision) for source in retained
                    if source.origin_commit <= cut and "abczzzaa" in source.fields["root"]["content"]]
                after, observed = None, []
                for limit in (1, 2, 1, 3):
                    page = bridge._call("rhx_read", descriptor, {"op": "search_field",
                        "directory_prefix": ["lexical", "project", "mission", "retained_history", "root", "context", "content"],
                        "query": "abczzzaa", "origin_commit_at_most": cut, "after": after, "limit": limit})
                    observed.extend(tuple(row["key"]) for row in page["items"])
                    if not page["has_more"]:
                        break
                    after = page["next_after"]
                else:
                    self.fail("retained interval continuation did not finish")
                self.assertEqual(observed, expected)
            # All query grams exist in revision 1 at incorrect relative
            # positions, so membership intersection still requires exact joins.
            before = bridge.stats()["counters"]
            matches = list(bridge.index(descriptor).search_field(
                directory_prefix=("lexical", "project", "mission", "retained_history", "root", "context", "content"),
                query="abczzzaa", origin_commit_at_most=6))
            after = bridge.stats()["counters"]
            self.assertEqual([posting.key[2] for posting in matches], [4, 6])
            self.assertEqual(after.get("lexical_candidate_occurrences", 0)
                - before.get("lexical_candidate_occurrences", 0), 3)

    def _multilevel_revision_deletion(self):
        """Actual extension pages, not Rust unit tests or a timing fixture."""
        with tempfile.TemporaryDirectory(prefix="rhx-tree-") as directory:
            connection, bridge = self._connection(Path(directory) / "fixture.sqlite3")
            # Long valid logical owners put useful pressure on actual page
            # fences. The finite fixture must prove it reached height >= 2.
            original = [_source(f"owner-{n:03d}-" + hashlib.sha256(str(n).encode()).hexdigest() * 3,
                1, f"shared phase-zero abcd owner {n:03d}" + (" abczzzaa" if n == 0 else "")) for n in range(64)]
            connection.execute("BEGIN IMMEDIATE")
            bridge.begin_import()
            for begin in range(0, len(original), 16):
                batch = original[begin:begin + 16]
                descriptor = bridge.import_batch(retained=batch, current=batch)
                if begin == 0:
                    small_work = self._assert_gram_intersection_work(bridge, descriptor, original[:16])
            bridge.finalize(None, descriptor)
            connection.execute("COMMIT")
            manifest = json.loads(connection.execute("SELECT manifest FROM rhx_index_meta").fetchone()[0])
            initial_height = max(root["height"] for root in manifest["roots"].values() if root)
            self.assertGreaterEqual(initial_height, 2, "fixture failed to exercise a multilevel tree")
            initial_pages = connection.execute("SELECT count(*) FROM rhx_index_pages").fetchone()[0]
            retained, current = list(original), list(original)
            large_work = self._assert_gram_intersection_work(bridge, descriptor, original)
            for key, first in small_work.items():
                for counter in ("lexical_candidate_occurrences", "current_gram_membership_seeks", "retained_gram_run_seeks"):
                    self.assertEqual(large_work[key][counter], first[counter], (key, counter))
                # Page-path depth can grow; this is not a constant-I/O claim.
                self.assertLessEqual(large_work[key]["page_loads"], first["page_loads"] * 4 + 20)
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
                for table in ("rhx_index_meta", "rhx_index_pages", "rhx_index_blobs", "rhx_index_blob_refs")}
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
                    self.assertEqual(connection.execute("SELECT count(*) FROM rhx_index_blob_refs").fetchone()[0], 0)

    def test_same_transaction_bridge(self):
        with tempfile.TemporaryDirectory(prefix="rhx-bridge-") as directory:
            connection, bridge = self._connection(Path(directory) / "fixture.sqlite3")
            connection.execute("CREATE TABLE scientific_records(revision INTEGER PRIMARY KEY)")
            old = _source("stable", 1, "old exact value")
            connection.execute("BEGIN IMMEDIATE")
            bridge.begin_import()
            # Empty and first-insert scratch lookups must return absence without
            # stepping again after SQLITE_DONE or replaying a bound statement.
            empty_descriptor = bridge.import_batch()
            self.assertEqual(_keys(bridge.index(empty_descriptor)), [])
            retained_descriptor = bridge.import_batch(retained=[old])
            self.assertEqual(_keys(bridge.index(retained_descriptor)), [])
            self.assertEqual(_keys(bridge.index(retained_descriptor), "retained_history"),
                [("context", "stable", 1)])
            descriptor = bridge.import_batch(current=[old])
            self.assertEqual(_keys(bridge.index(descriptor)), [("context", "stable", 1)])
            bridge.finalize(None, descriptor)
            connection.execute("COMMIT")
            initial_rows = {table: connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                for table in ("rhx_index_meta", "rhx_index_pages", "rhx_index_blobs", "rhx_index_blob_refs")}
            connection.execute("INSERT INTO scientific_records VALUES(1)")
            new = _source("stable", 2, "new exact value")
            delta = OwnerContentDelta(removed_current=(old,), added_current=(new,), added_retained=(new,))
            qualified = replace(new, selected_at_commit=3)
            raw_save = bridge.save_content
            for bad_index in (2, True):
                def wrong_index(previous, control, chunk=b""):
                    if control.get("scope_action") == "added_current":
                        control = {**control, "source": bad_index}
                    return raw_save(previous, control, chunk)
                connection.execute("BEGIN IMMEDIATE")
                with patch.object(bridge, "save_content", side_effect=wrong_index):
                    with self.assertRaises(sqlite3.DatabaseError):
                        bridge.index(descriptor).apply_delta(delta, update_lifetime=False)
                connection.execute("ROLLBACK")
                bridge.abort()
                self.assertEqual(initial_rows, {table: connection.execute(
                    f"SELECT * FROM {table} ORDER BY 1").fetchall() for table in initial_rows})
            duplicated = OwnerContentDelta(removed_current=(old,), added_current=(new, new), added_retained=(new,))
            disagreement = OwnerContentDelta(removed_current=(old,), added_current=(new,), added_retained=(qualified,))
            for invalid in (duplicated, disagreement):
                connection.execute("BEGIN IMMEDIATE")
                with self.assertRaises(sqlite3.DatabaseError):
                    bridge.index(descriptor).apply_delta(invalid, update_lifetime=False)
                connection.execute("ROLLBACK")
                bridge.abort()
                self.assertEqual(initial_rows, {table: connection.execute(
                    f"SELECT * FROM {table} ORDER BY 1").fetchall() for table in initial_rows})
                self.assertEqual(_keys(bridge.index(descriptor)), [("context", "stable", 1)])
            unused = _source("unused", 1, "not an action")
            unreferenced = OwnerContentDelta(removed_current=(old,), added_current=(new,), added_retained=(new, unused))
            def leave_unused(previous, control, chunk=b""):
                if control.get("action") == "scope_action" and control["source"] == 2:
                    control = {**control, "source": 0}  # harmless old-retained replay; source2 stays unused
                return raw_save(previous, control, chunk)
            connection.execute("BEGIN IMMEDIATE")
            with patch.object(bridge, "save_content", side_effect=leave_unused):
                with self.assertRaises(sqlite3.DatabaseError):
                    bridge.index(descriptor).apply_delta(unreferenced, update_lifetime=False)
            connection.execute("ROLLBACK")
            bridge.abort()
            self.assertEqual(initial_rows, {table: connection.execute(
                f"SELECT * FROM {table} ORDER BY 1").fetchall() for table in initial_rows})
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT INTO scientific_records VALUES(2)")
            successor = bridge.index(descriptor)
            before_work = bridge.stats()["counters"]
            with patch.object(bridge, "save_content", wraps=raw_save) as transport:
                successor.apply_delta(delta, update_lifetime=False)
            after_work = bridge.stats()["counters"]
            controls = [call.args[1] for call in transport.call_args_list]
            self.assertEqual([c["source"] for c in controls if c["action"] == "source_begin"], [0, 1])
            self.assertEqual([(c["scope_action"], c["source"]) for c in controls if c["action"] == "scope_action"],
                [("removed_current", 0), ("added_current", 1), ("added_retained", 1)])
            self.assertGreater(after_work.get("blob_body_bytes_reused", 0)
                - before_work.get("blob_body_bytes_reused", 0), 0)
            self.assertEqual(_keys(bridge.index(descriptor)), [("context", "stable", 1)])
            self.assertEqual(initial_rows, {table: connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                for table in initial_rows})
            self.assertEqual(_keys(successor), [("context", "stable", 2)])
            successor.retire_previous_root(descriptor)
            shared_descriptor = successor.descriptor
            shared_rows = {table: connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                for table in initial_rows}
            # Simulate a later Store validator rejecting after native finalization.
            connection.execute("ROLLBACK")
            bridge.abort()
            self.assertEqual(connection.execute("SELECT * FROM scientific_records").fetchall(), [(1,)])
            self.assertEqual(_keys(bridge.index(descriptor)), [("context", "stable", 1)])
            self.assertEqual(initial_rows, {table: connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                for table in initial_rows})
            # A minimum apply budget changes continuation granularity, not the
            # scientific result or physical root. There is no second save path.
            def tiny_steps(previous, control, chunk=b""):
                if control["action"] == "apply_step":
                    control = {**control, "budget": 1}
                return raw_save(previous, control, chunk)
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT INTO scientific_records VALUES(2)")
            repeated = bridge.index(descriptor)
            equal_clone = OwnerContentDelta(removed_current=(old,), added_current=(new,), added_retained=(replace(new),))
            with patch.object(bridge, "save_content", side_effect=tiny_steps) as transport:
                repeated.apply_delta(equal_clone, update_lifetime=False)
            headers = [call.args[1]["native_header"] for call in transport.call_args_list
                if call.args[1]["action"] == "source_begin"]
            self.assertEqual(len(headers), 3)  # equal but distinct qualified objects stay distinct inputs
            self.assertEqual(headers[1], headers[2])
            repeated.retire_previous_root(descriptor)
            self.assertEqual(repeated.descriptor, shared_descriptor)
            self.assertEqual(shared_rows, {table: connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                for table in initial_rows})
            connection.execute("ROLLBACK")
            bridge.abort()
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
                _source("ordered", 0, "genesis source", origin=0),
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
                    # Capture publication uses revision -1 as a before-zero
                    # bound. Compare query behavior against literal tuple order,
                    # not the native key encoder; stored revisions stay natural.
                    for identity in ("before", "ordered", "other\0𐐀", "z-after"):
                        for revision in (-2**100, -1, 0, 1, 100, 2**100):
                            bound = ("context", identity, revision)
                            directory_key = _directory(scope, variant)
                            self.assertEqual([p.key for p in index.postings(directory_key, after=bound)],
                                [key for key in expected if key > bound])
                            self.assertEqual([p.key for p in index.postings(directory_key, after=bound, reverse=True)],
                                [key for key in reversed(expected) if key < bound])
                            item = index.posting(directory_key, bound)
                            self.assertEqual(None if item is None else item.key,
                                bound if bound in expected else None)
                            item = index.posting_at_or_before(directory_key, bound)
                            before = [key for key in expected if key <= bound]
                            self.assertEqual(None if item is None else item.key, before[-1] if before else None)
                    for invalid in (True, 1.5, -1.5, None):
                        for bound in (("context", "ordered", invalid), ("context", "ordered", -1, invalid)):
                            with self.assertRaises(sqlite3.DatabaseError):
                                list(index.postings(_directory(scope, variant), after=bound))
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
            with self.assertRaises(ValueError):
                _source("invalid", -1, "not a query")
            from research_core.native_store import _native_header
            invalid_source = _native_header(retained[0])
            invalid_source["qualification"]["revision"] = -1
            connection.execute("BEGIN IMMEDIATE")
            bridge.save_content(descriptor, {"action": "begin", "store_cut": None, "pending_capture_projection": False})
            with self.assertRaises(sqlite3.DatabaseError):
                bridge.save_content(descriptor, {"action": "source_begin", "source": 0, "native_header": invalid_source})
            connection.execute("ROLLBACK")
            bridge.abort()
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
        self._intersection_run_edges()
        self._audit_contract_and_corruption()
        self._immutable_blob_count_separation()

    def test_incumbent_long_scope_parity_reopen_and_held_cuts(self):
        """A concrete old-supported scope, not a claim of infinite key sizes."""
        from research_core.owner_content_index import OwnerContentIndex

        project = "p" * 2100
        def source(identity, revision, body, origin):
            original = _source(identity, revision, body, origin=origin)
            return replace(original, project_id=project, fields={"root": dict(original.fields["root"])})
        old = source("owner-00", 1, "shared old", 0)
        new = source("owner-00", 2, "shared new", 2)
        peers = [source(f"owner-{i:02d}", 1, "shared peer", 0) for i in range(1, 12)]
        retained, current = [old, new, *peers], [new, *peers]
        inventory = ("owner_inventory", project, "mission", "current_at_cut", "root", "context")
        lexical = ("lexical", project, "mission", "current_at_cut", "root", "context", "content")
        with tempfile.TemporaryDirectory(prefix="rhx-long-scope-") as directory:
            path = Path(directory) / "native.sqlite3"
            connection, bridge = self._connection(path)
            baseline = sqlite3.connect(":memory:", isolation_level=None)
            self.addCleanup(baseline.close)
            baseline.execute("CREATE TABLE owner_content_index_node (node_digest TEXT PRIMARY KEY, node_kind TEXT, node_json TEXT)")
            reference = OwnerContentIndex(baseline, bridge.profile_digest, integrity_error=ValueError)
            baseline.execute("BEGIN IMMEDIATE")
            reference.bootstrap([("retained_history", s) for s in retained]
                + [("current_at_cut", s) for s in current])
            baseline.execute("COMMIT")

            connection.execute("BEGIN IMMEDIATE")
            bridge.begin_import(temporal={"project_id": project, "source_cut": 2, "target_cut": 3})
            for item in retained:
                bridge.import_batch(retained=[item])
            bridge.import_batch(current=current)
            events = [{"cut": s.origin_commit, "owner": [project, "mission", "root", "context", s.identity],
                       "revision": s.revision} for s in retained]
            events.sort(key=lambda event: (event["cut"], event["owner"]))
            bridge.import_temporal_events(events)
            descriptor = bridge.finish_temporal_import()
            bridge.finalize(None, descriptor)
            connection.execute("COMMIT")
            connection.close()
            connection, bridge = self._connection(path)
            index = bridge.index(descriptor)
            self.assertEqual([p.to_mapping() for p in index.postings(inventory)],
                [p.to_mapping() for p in reference.postings(inventory)])
            for cut, expected in ((0, [old, *peers]), (2, current), (3, current)):
                keys = sorted((s.kind, s.identity, s.revision) for s in expected)
                self.assertEqual([p.key for p in index.inventory_at_cut(inventory, cut)], keys)
                self.assertEqual([p.key for p in index.search_field_at_cut(
                    directory_prefix=lexical, query="shared", origin_commit_at_most=cut)], keys)
            # Default CPython strict JSON accepts these 4,097-digit query-only
            # bounds; the former 4,096-digit native guard rejected them.
            huge = int("9" * 4097)
            expected = sorted(p.key for p in reference.postings(inventory))
            for revision in (-huge, huge):
                bound = ("context", "owner-00", revision)
                self.assertEqual([p.key for p in index.postings(inventory, after=bound)],
                    [key for key in expected if key > bound])
            third = source("owner-00", 3, "shared third", 4)
            delta = OwnerContentDelta(removed_current=(new,), added_current=(third,), added_retained=(third,))
            connection.execute("BEGIN IMMEDIATE")
            index.apply_delta(delta, update_lifetime=False,
                store_cut={"project_id": project, "previous": 3, "target": 4})
            index.retire_previous_root(descriptor)
            connection.execute("COMMIT")
            self.assertEqual([p.key for p in index.inventory_at_cut(inventory, 0)],
                sorted((s.kind, s.identity, s.revision) for s in [old, *peers]))
            self.assertEqual([p.key for p in index.inventory_at_cut(inventory, 4)],
                sorted((s.kind, s.identity, s.revision) for s in [third, *peers]))
