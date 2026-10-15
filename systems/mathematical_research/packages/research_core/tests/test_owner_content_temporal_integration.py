"""Loaded native temporal integration, not scientific Store conversion proof.

The fixture supplies an explicit selection timeline and independent literal
cut expectations. Retained revisions, source creation and endpoint equality are
not used as a substitute for that timeline. The Store conversion owner still
has to derive and authenticate the complete history from scientific records.
Only the exact staging-built extension is admitted; there is no local fallback.
"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import sqlite3
import tempfile
from pathlib import Path
import unittest

from research_core.owner_content_access import OwnerContentDelta, source_descriptor_entries
from research_core.research_model import deep_thaw
from rust_index_engine_adapter import RustIndexConnection
from test_owner_content_rust_engine_prototype import _capture, _directory, _source


def _selection(cut, source, revision):
    return [{"cut": cut, "owner": [source.project_id, source.mission_id, variant,
        source.kind, source.identity], "revision": revision} for variant in source.fields]


def _fixture():
    # Distinct revisions with identical searchable material must still resolve
    # their own exact source and qualification at the selected historical cut.
    first = _source("a-revised", 1, "Straße shared abcd conditional-bound", origin=0,
        omissions=("uniform bound is not established",))
    second = replace(_source(first.identity, 2, first.fields["root"]["content"], origin=2,
        omissions=("uniform bound is still not established",)), retired_at_commit=7)
    withdrawn = replace(_source("b-withdrawn", 1, "shared withdrawn β", origin=0),
        retired_at_commit=4)
    persistent = _source("c-persistent", 1, "shared persistent", origin=0)
    fields = deep_thaw(persistent.fields)
    fields["root"]["content"] += " root-only"
    fields["delegated"]["content"] += " delegated-only"
    persistent = replace(persistent, fields=fields)
    # Evidence exists at 1 but is first selected at 3. Creation is not selection.
    evidence = replace(_source("e-created-first", 1, "unselected-before-three", origin=1,
        selected=3), kind="evidence")
    old_capture, new_capture = _capture(5, "pending"), _capture(7, "preserved")
    retained = [first, withdrawn, persistent, evidence, second, old_capture, new_capture]
    current = [persistent, evidence, new_capture]
    events = []
    for source in (first, withdrawn, persistent):
        events.extend(_selection(0, source, source.revision))
    events.extend(_selection(2, second, second.revision))
    events.extend(_selection(3, evidence, evidence.revision))
    events.extend(_selection(4, withdrawn, None))
    events.extend(_selection(5, old_capture, old_capture.revision))
    events.extend(_selection(7, second, None))
    events.extend(_selection(7, new_capture, new_capture.revision))
    events.sort(key=lambda event: (event["cut"], tuple(event["owner"])))
    # Literal scientific-cut oracle, not a replay of the exported native index.
    expected = {
        0: [first, withdrawn, persistent],
        1: [first, withdrawn, persistent],
        2: [second, withdrawn, persistent],
        3: [second, withdrawn, persistent, evidence],
        4: [second, persistent, evidence],
        5: [second, persistent, evidence, old_capture],
        6: [second, persistent, evidence, old_capture],
        7: current,
        8: current,
        9: current,
    }
    return retained, current, events, expected


class TemporalIndexIntegrationTests(unittest.TestCase):
    def _connection(self, path):
        connection = sqlite3.connect(path, isolation_level=None)
        self.addCleanup(connection.close)
        return connection, RustIndexConnection(connection)

    def _import(self, connection, bridge, retained, current, events):
        connection.execute("BEGIN IMMEDIATE")
        bridge.begin_import(temporal={"project_id": "project", "source_cut": 8, "target_cut": 9})
        for source in retained:
            bridge.import_batch(retained=[source])
        bridge.import_batch(current=current)
        # Split an actual same-cut group across transport batches. The native
        # import must finish the complete cut, not commit a partial page batch.
        for start in range(0, len(events), 2):
            bridge.import_temporal_events(events[start:start + 2])
        descriptor = bridge.finish_temporal_import()
        bridge.finalize(None, descriptor)
        self._assert_temporal_scratch_cleared(bridge)
        connection.execute("COMMIT")
        return descriptor

    def _snapshot(self, connection):
        return {table: connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
            for table in ("rhx_index_meta", "rhx_index_pages", "rhx_index_blobs", "rhx_index_blob_refs")}

    def _assert_temporal_scratch_cleared(self, bridge):
        counters = bridge.stats()["counters"]
        self.assertEqual(counters["temporal_scratch_current_rows"], 0)
        self.assertEqual(counters["temporal_scratch_current_bytes"], 0)

    @staticmethod
    def _temporary_objects(connection):
        return connection.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_temp_master ORDER BY type,name"
        ).fetchall()

    def _audit_without_save_scratch(self, index):
        connection = index.connection

        def saved_rows():
            exists = connection.execute(
                "SELECT 1 FROM sqlite_temp_master WHERE type='table' AND name='rhx_save_scratch'"
            ).fetchone()
            return None if exists is None else connection.execute(
                "SELECT namespace,key,value FROM temp.rhx_save_scratch ORDER BY namespace,key"
            ).fetchall()

        before = saved_rows()
        forbidden = []

        def authorize(action, name, detail, database, trigger):
            if name == "rhx_save_scratch" or (action == sqlite3.SQLITE_ALTER_TABLE
                    and detail == "rhx_save_scratch"):
                forbidden.append((action, name, detail, database, trigger))
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        connection.set_authorizer(authorize)
        try:
            return index.audit_structure()
        finally:
            connection.set_authorizer(None)
            self.assertEqual(forbidden, [], "read audit must not access or create writer scratch")
            self.assertEqual(saved_rows(), before, "read audit must preserve existing writer scratch")

    def test_loaded_temporal_audit_workspace_lifecycle(self):
        retained, current, events, _ = _fixture()
        with tempfile.TemporaryDirectory(prefix="rhx-temporal-audit-") as directory:
            path = Path(directory) / "audit.sqlite3"
            connection, bridge = self._connection(path)
            descriptor = self._import(connection, bridge, retained, current, events)
            index = bridge.index(descriptor)
            snapshot = self._snapshot(connection)
            temporary = self._temporary_objects(connection)

            report = self._audit_without_save_scratch(index)
            self.assertTrue(report["complete_graph"])
            self.assertTrue(report["temporal"]["selected_source_relation_checked"])
            self.assertFalse(report["temporal"]["scientific_selection_timeline_checked"])
            self.assertFalse(connection.in_transaction)
            self.assertEqual(self._temporary_objects(connection), temporary)
            self.assertEqual(self._snapshot(connection), snapshot)

            # A colliding name is not proof that this invocation owns a TEMP
            # object. Reject it without deleting the caller's existing data.
            connection.execute("CREATE TEMP TABLE rhx_audit_work(sentinel TEXT NOT NULL)")
            connection.execute("INSERT INTO temp.rhx_audit_work VALUES('caller-owned')")
            collision = self._temporary_objects(connection)
            with self.assertRaises(sqlite3.DatabaseError):
                self._audit_without_save_scratch(index)
            self.assertEqual(self._temporary_objects(connection), collision)
            self.assertEqual(connection.execute(
                "SELECT sentinel FROM temp.rhx_audit_work").fetchall(), [("caller-owned",)])
            self.assertEqual(self._snapshot(connection), snapshot)
            connection.execute("DROP TABLE temp.rhx_audit_work")

            # The catalogue phase succeeds before this temporal-body failure.
            # Its operation-local relations must be released even on error,
            # without rolling back or committing the caller's transaction.
            manifest = json.loads(connection.execute(
                "SELECT manifest FROM rhx_index_meta WHERE singleton=1").fetchone()[0])
            page_id = manifest["temporal"]["tree"]["current_root"]
            connection.execute("BEGIN")
            connection.execute("UPDATE rhx_index_pages SET body=? WHERE id=?", (b"\x00", page_id))
            with self.assertRaises(sqlite3.DatabaseError):
                self._audit_without_save_scratch(index)
            self.assertTrue(connection.in_transaction)
            self.assertEqual(connection.execute(
                "SELECT body FROM rhx_index_pages WHERE id=?", (page_id,)).fetchone(), (b"\x00",))
            self.assertEqual(self._temporary_objects(connection), temporary)
            connection.execute("ROLLBACK")
            self.assertEqual(self._snapshot(connection), snapshot)
            self.assertTrue(self._audit_without_save_scratch(index)["complete_graph"])
            self.assertEqual(self._temporary_objects(connection), temporary)
            connection.close()

            # This is the Store's real read-only main-database opening mode.
            # TEMP work is permitted, but no durable mutation or transaction
            # boundary belongs to the native audit.
            reader = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True,
                isolation_level=None)
            self.addCleanup(reader.close)
            reader_bridge = RustIndexConnection(reader)
            before = self._temporary_objects(reader)
            reader.execute("BEGIN")
            reopened = self._audit_without_save_scratch(reader_bridge.index(descriptor))
            self.assertTrue(reopened["complete_graph"])
            for key in ("pages", "leaf_fragments", "root_intervals", "term_count", "target_count",
                    "latest_cut", "selected_source_relation_checked", "scientific_selection_timeline_checked"):
                self.assertEqual(reopened["temporal"][key], report["temporal"][key], key)
            self.assertTrue(reader.in_transaction)
            self.assertEqual(self._temporary_objects(reader), before)
            self.assertEqual(self._snapshot(reader), snapshot)
            reader.execute("ROLLBACK")

    def _assert_missing_predecessor_owner_rejected(self):
        # Both variants have one canonical owner key. Removing its catalogue
        # root isolates the prior silent-repair hole: no other missing owner
        # can cause an unrelated later rejection and conceal this regression.
        original = _source("custody-predecessor", 1, "shared original", origin=0)
        replacement = _source(original.identity, 2, "shared replacement", origin=10)
        events = sorted(_selection(0, original, 1), key=lambda event: tuple(event["owner"]))
        connection, bridge = self._connection(":memory:")
        descriptor = self._import(connection, bridge, [original], [original], events)
        snapshot = self._snapshot(connection)
        delta = OwnerContentDelta(removed_current=(original,), added_current=(replacement,),
            added_retained=(replacement,))
        store_cut = {"project_id": "project", "previous": 9, "target": 10}
        connection.execute("BEGIN IMMEDIATE")
        intact = bridge.index(descriptor)
        intact.apply_delta(delta, update_lifetime=False, store_cut=store_cut)
        self.assertEqual([row.key for row in intact.inventory_at_cut(_directory(), 10)],
            [("context", original.identity, 2)])
        connection.execute("ROLLBACK")
        bridge.abort()
        self._assert_temporal_scratch_cleared(bridge)
        self.assertEqual(snapshot, self._snapshot(connection))

        raw = connection.execute("SELECT manifest FROM rhx_index_meta WHERE singleton=1").fetchone()[0]
        manifest = json.loads(raw)
        # Manifest is a closed Rust struct. Preserve the emitted field order;
        # check exact serialization before reauthenticating deliberate damage.
        encoded = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode()
        self.assertEqual(encoded, raw)
        self.assertEqual(hashlib.sha256(encoded).hexdigest(), descriptor["root_digest"])
        self.assertIsNotNone(manifest["temporal"]["owner_keys"])
        manifest["temporal"]["owner_keys"] = None
        damaged = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode()
        corrupted_descriptor = {**descriptor, "root_digest": hashlib.sha256(damaged).hexdigest()}
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("UPDATE rhx_index_meta SET manifest=? WHERE singleton=1", (damaged,))
        with self.assertRaisesRegex(sqlite3.DatabaseError, "temporal predecessor identity absent"):
            bridge.index(corrupted_descriptor).apply_delta(delta, update_lifetime=False, store_cut=store_cut)
        connection.execute("ROLLBACK")
        bridge.abort()
        self._assert_temporal_scratch_cleared(bridge)
        self.assertEqual(snapshot, self._snapshot(connection))
        self.assertEqual([row.key for row in bridge.index(descriptor).inventory_at_cut(_directory(), 9)],
            [("context", original.identity, 1)])

    def _assert_complete_cut_rollback(self):
        # Enough owners sharing a term to cross default temporal leaf pages.
        # This supplements the q=2 cross-parent core guard with the actual
        # loaded bridge, late finalization, outer SQLite rollback and reopen.
        originals = [_source(f"batch-{i:04}", 1, f"shared batch original {i:04}", origin=0)
            for i in range(193)]
        replacements = [_source(source.identity, 2, f"shared batch revised {i:04}", origin=10)
            for i, source in enumerate(originals)]
        events = [event for source in originals for event in _selection(0, source, 1)]
        events.sort(key=lambda event: (event["cut"], tuple(event["owner"])))
        old_keys = [("context", source.identity, 1) for source in originals]
        new_keys = [("context", source.identity, 2) for source in originals]
        with tempfile.TemporaryDirectory(prefix="rhx-temporal-batch-rollback-") as directory:
            path = Path(directory) / "batch.sqlite3"
            connection, bridge = self._connection(path)
            connection.execute("CREATE TABLE scientific_records(cut INTEGER PRIMARY KEY)")
            connection.execute("INSERT INTO scientific_records VALUES(9)")
            descriptor = self._import(connection, bridge, originals, originals, events)
            snapshot = self._snapshot(connection)
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT INTO scientific_records VALUES(10)")
            candidate = bridge.index(descriptor)
            candidate.apply_delta(OwnerContentDelta(removed_current=tuple(originals),
                added_current=tuple(replacements), added_retained=tuple(replacements)),
                update_lifetime=False, store_cut={"project_id": "project", "previous": 9, "target": 10})
            self.assertEqual(self._snapshot(connection), snapshot)
            for variant in ("root", "delegated"):
                selected = _directory(variant=variant)
                self.assertEqual([row.key for row in candidate.inventory_at_cut(selected, 0)], old_keys)
                self.assertEqual([row.key for row in candidate.inventory_at_cut(selected, 10)], new_keys)
            candidate.retire_previous_root(descriptor)
            self._assert_temporal_scratch_cleared(bridge)
            self.assertNotEqual(self._snapshot(connection), snapshot)
            connection.execute("ROLLBACK")
            bridge.abort()
            self._assert_temporal_scratch_cleared(bridge)
            self.assertEqual(self._snapshot(connection), snapshot)
            self.assertEqual(connection.execute("SELECT cut FROM scientific_records").fetchall(), [(9,)])
            with self.assertRaises(sqlite3.DatabaseError):
                list(candidate.inventory_at_cut(_directory(), 10))
            connection.close()
            connection, bridge = self._connection(path)
            index = bridge.index(descriptor)
            self.assertEqual(index.temporal_info()["latest_cut"], 9)
            for cut in (0, 8, 9):
                for variant in ("root", "delegated"):
                    self.assertEqual([row.key for row in index.inventory_at_cut(_directory(variant=variant), cut)], old_keys)
            self.assertEqual(self._snapshot(connection), snapshot)
            self.assertEqual(connection.execute("SELECT cut FROM scientific_records").fetchall(), [(9,)])

    def test_loaded_temporal_scratch_reused_statement_failure_rollback_and_retry(self):
        # A real prepared INSERT succeeds for original-node/range (O/A) scratch
        # records before a later E record fails at sqlite3_step, not prepare.
        # Use the ordinary save producer and one tiny cut, not a mock SQL pool.
        originals = [_source(f"scratch-{i:02}", 1, f"shared original {i:02}", origin=0)
            for i in range(4)]
        replacements = [_source(source.identity, 2, f"shared revised {i:02}", origin=10)
            for i, source in enumerate(originals)]
        events = [event for source in originals for event in _selection(0, source, 1)]
        events.sort(key=lambda event: (event["cut"], tuple(event["owner"])))
        delta = OwnerContentDelta(removed_current=tuple(originals),
            added_current=tuple(replacements), added_retained=tuple(replacements))
        store_cut = {"project_id": "project", "previous": 9, "target": 10}
        old_keys = [("context", source.identity, 1) for source in originals]
        new_keys = [("context", source.identity, 2) for source in originals]

        with tempfile.TemporaryDirectory(prefix="rhx-temporal-scratch-step-") as directory:
            path = Path(directory) / "scratch.sqlite3"
            connection, bridge = self._connection(path)
            connection.execute("CREATE TABLE scientific_records(cut INTEGER PRIMARY KEY)")
            connection.execute("INSERT INTO scientific_records VALUES(9)")
            descriptor = self._import(connection, bridge, originals, originals, events)
            snapshot = self._snapshot(connection)
            temporary = self._temporary_objects(connection)

            # Save an actual successful-control result, then roll it back. The
            # later retry must produce the same root and durable tables, not
            # merely plausible query output after the failure.
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT INTO scientific_records VALUES(10)")
            control = bridge.index(descriptor)
            control.apply_delta(delta, update_lifetime=False, store_cut=store_cut)
            control.retire_previous_root(descriptor)
            wanted_descriptor = dict(control.descriptor)
            wanted_snapshot = self._snapshot(connection)
            connection.execute("ROLLBACK")
            bridge.abort()
            self.assertEqual(self._snapshot(connection), snapshot)
            self._assert_temporal_scratch_cleared(bridge)

            connection.execute(
                "CREATE TEMP TRIGGER reject_temporal_entry "
                "BEFORE INSERT ON temp.rhx_temporal_scratch "
                "WHEN substr(NEW.key,1,1)=x'45' "
                "AND EXISTS(SELECT 1 FROM rhx_temporal_scratch WHERE substr(key,1,1)=x'4f') "
                "AND EXISTS(SELECT 1 FROM rhx_temporal_scratch WHERE substr(key,1,1)=x'41') "
                "BEGIN SELECT RAISE(ABORT,'fixture reused scratch insert'); END"
            )
            before = bridge.stats()["counters"]
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT INTO scientific_records VALUES(10)")
            rejected = bridge.index(descriptor)
            put_query = hashlib.sha256(
                b"INSERT OR REPLACE INTO temp.rhx_temporal_scratch VALUES(?,?)").hexdigest()
            with self.assertRaisesRegex(sqlite3.DatabaseError,
                    rf"native SQLite step: code={sqlite3.SQLITE_CONSTRAINT} "
                    rf"extended={sqlite3.SQLITE_CONSTRAINT_TRIGGER} query={put_query}"):
                rejected.apply_delta(delta, update_lifetime=False, store_cut=store_cut)
            self.assertTrue(connection.in_transaction, "native failure must not own outer rollback")
            self.assertEqual(connection.execute("SELECT cut FROM scientific_records ORDER BY cut").fetchall(),
                [(9,), (10,)])
            self.assertEqual(self._snapshot(connection), snapshot)
            failed = bridge.stats()["counters"]
            self.assertGreater(failed["temporal_scratch_statement_reuses"],
                before.get("temporal_scratch_statement_reuses", 0))
            self.assertGreaterEqual(failed["temporal_scratch_rows_written"]
                - before.get("temporal_scratch_rows_written", 0), 2)

            connection.execute("ROLLBACK")
            bridge.abort()
            self.assertFalse(bridge.stats()["staged"])
            self._assert_temporal_scratch_cleared(bridge)
            self.assertEqual(connection.execute("SELECT count(*) FROM temp.rhx_temporal_scratch").fetchone(), (0,))
            self.assertEqual(self._snapshot(connection), snapshot)
            self.assertEqual(connection.execute("SELECT cut FROM scientific_records").fetchall(), [(9,)])
            connection.execute("DROP TRIGGER temp.reject_temporal_entry")
            self.assertEqual(self._temporary_objects(connection), temporary)
            # SQLite rejects DROP with a live cursor on this table. Successful
            # release complements the empty-data checks; it is not a claim to
            # enumerate every inactive statement in the SQLite connection.
            connection.execute("DROP TABLE temp.rhx_temporal_scratch")
            connection.close()

            connection, bridge = self._connection(path)
            index = bridge.index(descriptor)
            self.assertEqual(index.temporal_info()["latest_cut"], 9)
            self.assertEqual(self._snapshot(connection), snapshot)
            for variant in ("root", "delegated"):
                self.assertEqual([row.key for row in index.inventory_at_cut(_directory(variant=variant), 9)], old_keys)
            with self.assertRaises(sqlite3.DatabaseError):
                list(index.inventory_at_cut(_directory(), 10))

            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT INTO scientific_records VALUES(10)")
            retry = bridge.index(descriptor)
            retry.apply_delta(delta, update_lifetime=False, store_cut=store_cut)
            retry.retire_previous_root(descriptor)
            self.assertEqual(retry.descriptor, wanted_descriptor)
            self.assertEqual(self._snapshot(connection), wanted_snapshot)
            self._assert_temporal_scratch_cleared(bridge)
            self.assertGreater(bridge.stats()["counters"]["temporal_scratch_statement_reuses"], 0)
            connection.execute("COMMIT")
            connection.close()

            connection, bridge = self._connection(path)
            reopened = bridge.index(wanted_descriptor)
            self.assertEqual(reopened.temporal_info()["latest_cut"], 10)
            self.assertEqual(self._snapshot(connection), wanted_snapshot)
            self.assertEqual(connection.execute("SELECT cut FROM scientific_records ORDER BY cut").fetchall(),
                [(9,), (10,)])
            for variant in ("root", "delegated"):
                selected = _directory(variant=variant)
                self.assertEqual([row.key for row in reopened.inventory_at_cut(selected, 9)], old_keys)
                self.assertEqual([row.key for row in reopened.inventory_at_cut(selected, 10)], new_keys)
                matches = reopened.search_field_at_cut(
                    directory_prefix=("lexical", "project", "mission", "current_at_cut", variant, "context", "content"),
                    query="revised", origin_commit_at_most=10)
                self.assertEqual([row.key for row in matches], new_keys)
            connection.close()

    def _assert_cut(self, index, cut, sources):
        for variant in ("root", "delegated"):
            for kind in ("context", "evidence", "capture"):
                directory = _directory("current_at_cut", variant, kind)
                selected = [source for source in sources if source.kind == kind and variant in source.fields]
                expected = {}
                for source in selected:
                    for candidate_directory, posting in source_descriptor_entries(source, "current_at_cut"):
                        if candidate_directory == directory:
                            expected[posting.key] = posting.to_mapping()
                inventory = list(index.inventory_at_cut(directory, cut))
                self.assertEqual([posting.key for posting in inventory], sorted(expected),
                    (cut, variant, kind, "inventory"))
                self.assertEqual({posting.key: posting.to_mapping() for posting in inventory}, expected)
                for query in ("shared", "Straße", "ss", "β", "abcd", "unselected-before-three",
                        "root-only", "delegated-only", '"pending"', "preserved", "later-only", "absent-query"):
                    matches = list(index.search_field_at_cut(
                        directory_prefix=("lexical", "project", "mission", "current_at_cut", variant, kind, "content"),
                        query=query, origin_commit_at_most=cut))
                    wanted = sorted((source.kind, source.identity, source.revision) for source in selected
                        if query.casefold() in source.fields[variant]["content"].casefold())
                    self.assertEqual([posting.key for posting in matches], wanted, (cut, variant, kind, query))
                    by_key = {(source.kind, source.identity, source.revision): source for source in selected}
                    for posting in matches:
                        source = by_key[posting.key]
                        text, folded = source.fields[variant]["content"].casefold(), query.casefold()
                        self.assertEqual(posting.positions, tuple(offset for offset in range(len(text) - len(folded) + 1)
                            if text.startswith(folded, offset)))
                        self.assertEqual(posting.field_length, len(text))
                        self.assertEqual(posting.payload_digest, source.payload_digest)
                        self.assertEqual(posting.origin_commit, source.origin_commit)
                        self.assertEqual(posting.metadata["reference"], source.reference)
                        self.assertEqual(posting.metadata["selected_at_commit"], source.selected_at_commit)
                        self.assertEqual(posting.metadata["retired_at_commit"], source.retired_at_commit)
                        if kind == "capture":
                            self.assertEqual(posting.source_origin_commit, 5)
                            self.assertEqual(posting.metadata["reference"]["revision"], 0)

    def _assert_all_cuts(self, index, expected):
        for cut, sources in expected.items():
            self._assert_cut(index, cut, sources)

    def _assert_temporal_audit(self, index, expected):
        report = index.audit_structure()["temporal"]
        self.assertTrue(report["selected_source_relation_checked"])
        self.assertFalse(report["scientific_selection_timeline_checked"])
        exported = {}
        for role in ("terms", "targets", "fragments"):
            rows, after = [], None
            while True:
                page = index.audit_temporal(role, after=after, limit=1 if after is None else 37)
                rows.extend(page["items"])
                if not page["has_more"]:
                    self.assertIsNone(page["next_after"])
                    break
                self.assertTrue(page["items"])
                self.assertNotEqual(after, page["next_after"])
                after = page["next_after"]
            exported[role] = rows
        terms = {row["value"]: tuple(row["key"]) for row in exported["terms"]}
        targets = {row["key"][0]: tuple(row["value"]) for row in exported["targets"]}
        for cut, sources in expected.items():
            actual = set()
            for row in exported["fragments"]:
                if row["born"] > cut or (row["end"] is not None and row["end"] <= cut):
                    continue
                term = terms[row["term"]]
                value = targets[row["value"]][-1] if term[0] == "head" else True
                if term[0] == "lexical":
                    self.assertEqual(row["value"], "01" * 32)
                item = (term, row["owner"][0], value)
                self.assertNotIn(item, actual, "overlapping physical intervals at one cut")
                actual.add(item)
            wanted = set()
            for source in sources:
                for variant, fields in source.fields.items():
                    scope = (source.project_id, source.mission_id, variant, source.kind)
                    wanted.add((("head", *scope), source.identity, source.revision))
                    for field, text in fields.items():
                        folded = text.casefold()
                        for width in (1, 2, 3):
                            for offset in range(len(folded) - width + 1):
                                wanted.add((("lexical", *scope, field, folded[offset:offset + width]),
                                    source.identity, True))
            self.assertEqual(actual, wanted, ("complete temporal event/source oracle", cut))

    def _continuation(self, bridge, descriptor, *, cut, op, after, limits):
        keys = []
        for limit in limits:
            request = {"op": op, "after": after, "limit": limit}
            if op == "inventory_at_cut":
                request.update(directory=list(_directory()), cut=cut)
            else:
                request.update(directory_prefix=["lexical", "project", "mission", "current_at_cut", "root", "context", "content"],
                    query="shared", origin_commit_at_most=cut)
            page = bridge._call("rhx_read", descriptor, request)
            keys.extend(tuple(row["key"]) for row in page["items"])
            if not page["has_more"]:
                return keys
            self.assertTrue(page["items"])
            self.assertEqual(page["next_after"], page["items"][-1]["key"])
            self.assertNotEqual(after, page["next_after"])
            after = page["next_after"]
        self.fail("bounded fixture navigation did not finish")

    def test_loaded_temporal_import_save_reads_and_atomicity(self):
        self._assert_missing_predecessor_owner_rejected()
        self._assert_complete_cut_rollback()
        retained, current, events, expected = _fixture()

        def lexical_page(selected, cut, **changes):
            request = {"op": "search_field_at_cut", "directory_prefix": ["lexical", "project",
                "mission", "current_at_cut", "root", "context", "content"],
                "query": "shared", "origin_commit_at_most": cut, "limit": 128, "after": None}
            request.update(changes)
            return bridge._call("rhx_read", selected.descriptor, request)

        def assert_route(selected, cut, wanted, *, endpoint):
            before = bridge.stats()["counters"]
            page = lexical_page(selected, cut)
            after = bridge.stats()["counters"]
            self.assertEqual([tuple(row["key"]) for row in page["items"]], wanted)
            self.assertGreater(after.get("ordinary_read_page_cache_misses", 0)
                - before.get("ordinary_read_page_cache_misses", 0), 0,
                "each held read must authenticate its own first-touch pages")
            self.assertGreater(after.get("ordinary_read_page_cache_hits", 0)
                - before.get("ordinary_read_page_cache_hits", 0), 0,
                "repeated ordinary pages must reuse this read's authenticated decode")
            current_seeks = after.get("current_gram_membership_seeks", 0) - before.get("current_gram_membership_seeks", 0)
            temporal_loads = after.get("temporal_body_loads", 0) - before.get("temporal_body_loads", 0)
            if endpoint:
                self.assertGreater(current_seeks, 0, "latest cut must use the authenticated endpoint map")
                self.assertEqual(temporal_loads, 0)
            else:
                self.assertEqual(current_seeks, 0, "older logical cuts must not use latest heads")
                self.assertGreater(temporal_loads, 0)

        def decoded_cache_counts():
            counters = bridge.stats()["counters"]
            return tuple(counters.get("ordinary_read_page_cache_" + suffix, 0)
                for suffix in ("hits", "misses", "evictions"))

        with tempfile.TemporaryDirectory(prefix="rhx-temporal-integration-") as directory:
            path = Path(directory) / "fixture.sqlite3"
            connection, bridge = self._connection(path)
            connection.execute("CREATE TABLE scientific_records(cut INTEGER PRIMARY KEY)")
            connection.execute("INSERT INTO scientific_records VALUES(9)")
            descriptor = self._import(connection, bridge, retained, current, events)
            index = bridge.index(descriptor)
            self.assertTrue(index.supports_historical_current)
            self.assertEqual(index.temporal_info(), {"enabled": True, "project_id": "project", "latest_cut": 9})
            snapshot = self._snapshot(connection)
            assert_route(index, 9, [("context", "c-persistent", 1)], endpoint=True)
            # The format-introduction commit is eventless: equal populations do
            # not make its predecessor the latest cut of this held manifest.
            assert_route(index, 8, [("context", "c-persistent", 1)], endpoint=False)
            assert_route(index, 3, [("context", "a-revised", 2),
                ("context", "b-withdrawn", 1), ("context", "c-persistent", 1)], endpoint=False)
            self.assertEqual([row["key"] for row in lexical_page(index, 9,
                after=["context", "c-persistent", 0])["items"]], [["context", "c-persistent", 1]])
            self.assertEqual(lexical_page(index, 9, after=["context", "c-persistent", 1])["items"], [])
            self.assertEqual(lexical_page(index, 9, after=["evidence", "", 0])["items"], [])
            for invalid in (
                    {"directory_prefix": ["lexical", "other-project", "mission", "current_at_cut", "root", "context", "content"]},
                    {"directory_prefix": ["lexical", "project", "mission", "retained_history", "root", "context", "content"]},
                    {"after": ["context", "c-persistent", "1"]},
                    {"after": ["context", "c-persistent", True]},
                    {"origin_commit_at_most": True},
                    {"origin_commit_at_most": 10},
                    {"limit": 0}):
                with self.subTest(latest_cut_invalid=invalid), self.assertRaises(sqlite3.DatabaseError):
                    lexical_page(index, 9, **invalid)
            self._assert_all_cuts(index, expected)
            audit_cache_before = decoded_cache_counts()
            self._assert_temporal_audit(index, expected)
            self.assertEqual(decoded_cache_counts(), audit_cache_before,
                "audit proof must not use ordinary read decoded residency")
            self.assertEqual(snapshot, self._snapshot(connection), "historical reads must not write or rebuild")
            # Retained discovery sees the created Evidence at 1; historical
            # current sees it only at its explicit first selection at 3.
            self.assertEqual([posting.key for posting in index.search_field(
                directory_prefix=("lexical", "project", "mission", "retained_history", "root", "evidence", "content"),
                query="unselected-before-three", origin_commit_at_most=1)], [("evidence", "e-created-first", 1)])
            for op in ("inventory_at_cut", "search_field_at_cut"):
                self.assertEqual(self._continuation(bridge, descriptor, cut=3, op=op, after=None,
                    limits=(1, 2, 1)), [("context", "a-revised", 2), ("context", "b-withdrawn", 1),
                    ("context", "c-persistent", 1)])
            with self.assertRaises(sqlite3.DatabaseError):
                list(index.inventory_at_cut(_directory(), 10))
            with self.assertRaises(sqlite3.DatabaseError):
                list(index.search_field_at_cut(directory_prefix=("lexical", "project", "mission", "current_at_cut", "root", "context", "content"),
                    query="absent-query", origin_commit_at_most=10))

            persistent = next(source for source in current if source.kind == "context")
            replacement = _source(persistent.identity, 2, "shared later-only correction", origin=10)
            delta = OwnerContentDelta(removed_current=(persistent,), added_current=(replacement,),
                added_retained=(replacement,))
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT INTO scientific_records VALUES(10)")
            successor = bridge.index(descriptor)
            writer_cache_before = decoded_cache_counts()
            successor.apply_delta(delta, update_lifetime=False,
                store_cut={"project_id": "project", "previous": 9, "target": 10})
            self.assertEqual(decoded_cache_counts(), writer_cache_before,
                "mutable apply must not use ordinary read decoded residency")
            self.assertEqual(snapshot, self._snapshot(connection))
            self._assert_all_cuts(index, expected)
            newest = [replacement if source is persistent else source for source in current]
            self._assert_cut(successor, 10, newest)
            self._assert_cut(successor, 3, expected[3])
            # A staged successor must not redirect an old descriptor's endpoint,
            # and an older logical cut of the successor still selects history.
            assert_route(index, 9, [("context", "c-persistent", 1)], endpoint=True)
            assert_route(successor, 10, [("context", "c-persistent", 2)], endpoint=True)
            assert_route(successor, 9, [("context", "c-persistent", 1)], endpoint=False)
            # The continuation is an exact key from a held logical cut. Later
            # selection/withdrawal and transport page size do not change it.
            for op in ("inventory_at_cut", "search_field_at_cut"):
                self.assertEqual(self._continuation(bridge, successor.descriptor, cut=3, op=op,
                    after=["context", "a-revised", 2], limits=(1, 3)),
                    [("context", "b-withdrawn", 1), ("context", "c-persistent", 1)])
            successor.retire_previous_root(descriptor)
            connection.execute("COMMIT")
            descriptor = successor.descriptor

            # An actual scientific commit may have no index delta. Its horizon
            # still advances atomically and is not the native generation number.
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT INTO scientific_records VALUES(11)")
            successor = bridge.index(descriptor)
            successor.apply_delta(OwnerContentDelta(), update_lifetime=False,
                store_cut={"project_id": "project", "previous": 10, "target": 11})
            self.assertEqual(bridge.index(descriptor).temporal_info()["latest_cut"], 10)
            self.assertEqual(successor.temporal_info()["latest_cut"], 11)
            self._assert_cut(successor, 11, newest)
            assert_route(successor, 11, [("context", "c-persistent", 2)], endpoint=True)
            successor.retire_previous_root(descriptor)
            connection.execute("COMMIT")
            descriptor = successor.descriptor
            snapshot = self._snapshot(connection)

            # Rejection after native late finalization must roll science and
            # temporal state back together, including the advertised horizon.
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT INTO scientific_records VALUES(12)")
            rejected = bridge.index(descriptor)
            third = _source(persistent.identity, 3, "rejected-never-visible", origin=12)
            rejected.apply_delta(OwnerContentDelta(removed_current=(replacement,), added_current=(third,),
                added_retained=(third,)), update_lifetime=False,
                store_cut={"project_id": "project", "previous": 11, "target": 12})
            self._assert_cut(bridge.index(descriptor), 11, newest)
            rejected.retire_previous_root(descriptor)
            connection.execute("ROLLBACK")
            with self.assertRaises(sqlite3.DatabaseError):
                list(rejected.inventory_at_cut(_directory(), 12))
            bridge.abort()
            self.assertEqual(snapshot, self._snapshot(connection))
            self.assertEqual(connection.execute("SELECT cut FROM scientific_records ORDER BY cut").fetchall(),
                [(9,), (10,), (11,)])
            connection.close()

            # A fresh extension lifetime must recover the committed horizon,
            # genesis and held-cut sources from SQLite, not process state.
            connection, bridge = self._connection(path)
            index = bridge.index(descriptor)
            self.assertEqual(index.temporal_info(), {"enabled": True, "project_id": "project", "latest_cut": 11})
            self._assert_all_cuts(index, expected)
            self._assert_cut(index, 10, newest)
            self._assert_cut(index, 11, newest)
            assert_route(index, 11, [("context", "c-persistent", 2)], endpoint=True)
            assert_route(index, 9, [("context", "c-persistent", 1)], endpoint=False)
            self._assert_temporal_audit(index, {**expected, 10: newest, 11: newest})
            self.assertEqual(snapshot, self._snapshot(connection))
            # Retained source identity cannot be rewritten through remove+add.
            # Nor may a source born after the actual Store cut be selected.
            imposter = _source(replacement.identity, replacement.revision, "rewritten-history", origin=10)
            future = _source(replacement.identity, 3, "future-source", origin=20)
            for bad_delta in (
                    OwnerContentDelta(removed_current=(replacement,), removed_retained=(replacement,),
                        added_current=(imposter,), added_retained=(imposter,)),
                    OwnerContentDelta(removed_current=(replacement,), added_current=(future,),
                        added_retained=(future,))):
                connection.execute("BEGIN IMMEDIATE")
                with self.assertRaises(sqlite3.DatabaseError):
                    bridge.index(descriptor).apply_delta(bad_delta, update_lifetime=False,
                        store_cut={"project_id": "project", "previous": 11, "target": 12})
                connection.execute("ROLLBACK")
                bridge.abort()
                self.assertEqual(snapshot, self._snapshot(connection))
            # Qualification updates are legitimate: the immutable fields,
            # payload and origin stay fixed while retirement becomes known.
            retired = replace(replacement, retired_at_commit=12)
            connection.execute("BEGIN IMMEDIATE")
            qualified = bridge.index(descriptor)
            qualified.apply_delta(OwnerContentDelta(removed_current=(replacement,),
                removed_retained=(replacement,), added_retained=(retired,)), update_lifetime=False,
                store_cut={"project_id": "project", "previous": 11, "target": 12})
            self._assert_cut(qualified, 11,
                [retired if source is replacement else source for source in newest])
            self._assert_cut(qualified, 12, [source for source in newest if source is not replacement])
            connection.execute("ROLLBACK")
            bridge.abort()
            self.assertEqual(snapshot, self._snapshot(connection))
            # Once temporal state exists, omitted, stale or differently scoped
            # Store cuts cannot quietly use the control-only update protocol.
            for store_cut in (None,
                    {"project_id": "wrong-project", "previous": 11, "target": 12},
                    {"project_id": "project", "previous": 10, "target": 11}):
                connection.execute("BEGIN IMMEDIATE")
                with self.assertRaises(sqlite3.DatabaseError):
                    bridge.index(descriptor).apply_delta(OwnerContentDelta(), update_lifetime=False,
                        store_cut=store_cut)
                connection.execute("ROLLBACK")
                bridge.abort()
                self.assertEqual(snapshot, self._snapshot(connection))
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("UPDATE rhx_index_pages SET body=x'000102'")
            with self.assertRaises(sqlite3.DatabaseError):
                list(index.inventory_at_cut(_directory(), 0))
            with self.assertRaises(sqlite3.DatabaseError):
                list(index.search_field_at_cut(directory_prefix=("lexical", "project", "mission", "current_at_cut", "root", "context", "content"),
                    query="absent-query", origin_commit_at_most=0))
            with self.assertRaises(sqlite3.DatabaseError):
                lexical_page(index, 11)
            connection.execute("ROLLBACK")
            self.assertEqual(snapshot, self._snapshot(connection))

    def test_temporal_capability_is_not_inferred_from_control_import(self):
        connection, bridge = self._connection(":memory:")
        source = _source("control", 1, "control-only", origin=0)
        connection.execute("BEGIN IMMEDIATE")
        bridge.begin_import()
        descriptor = bridge.import_batch(retained=[source], current=[source])
        bridge.finalize(None, descriptor)
        connection.execute("COMMIT")
        index = bridge.index(descriptor)
        self.assertEqual(index.temporal_info(), {"enabled": False, "project_id": None, "latest_cut": None})
        self.assertEqual([posting.key for posting in index.postings(_directory())], [("context", "control", 1)])
        with self.assertRaises(sqlite3.DatabaseError):
            list(index.inventory_at_cut(_directory(), 0))
        with self.assertRaises(sqlite3.DatabaseError):
            list(index.search_field_at_cut(directory_prefix=("lexical", "project", "mission", "current_at_cut", "root", "context", "content"),
                query="control-only", origin_commit_at_most=0))

    def test_temporal_import_rejects_invalid_selection_custody(self):
        connection, bridge = self._connection(":memory:")
        connection.execute("BEGIN IMMEDIATE")
        invalid_cut = {"project_id": "project", "source_cut": 8, "target_cut": 8}
        with self.assertRaises(ValueError):
            bridge.begin_import(temporal=invalid_cut)
        with self.assertRaises(sqlite3.DatabaseError):
            bridge._call("rhx_import", {"action": "begin", "temporal": invalid_cut})
        self.assertFalse(bridge.stats()["staged"])
        connection.execute("ROLLBACK")
        connection.close()
        source = _source("late-born", 2, "exact source", origin=2)
        valid = _selection(2, source, source.revision)
        valid.sort(key=lambda event: tuple(event["owner"]))
        cases = {
            "before-source-birth": [{**event, "cut": 1} for event in valid],
            "unknown-occurrence": [{**event, "revision": 99} for event in valid],
            "beyond-source-horizon": [{**event, "cut": 9} for event in valid],
            "duplicate-owner-at-cut": [valid[0], valid[0], valid[1]],
            "wrong-project": [{**event, "owner": ["wrong-project", *event["owner"][1:]]}
                for event in valid],
            "missing-endpoint-selection": [],
        }
        for name, events in cases.items():
            with self.subTest(name=name):
                connection, bridge = self._connection(":memory:")
                connection.execute("BEGIN IMMEDIATE")
                bridge.begin_import(temporal={"project_id": "project", "source_cut": 8, "target_cut": 9})
                bridge.import_batch(retained=[source], current=[source])
                with self.assertRaises(sqlite3.DatabaseError):
                    bridge.import_temporal_events(events)
                    bridge.finish_temporal_import()
                connection.execute("ROLLBACK")
                bridge.abort()
                self.assertFalse(bridge.stats()["staged"])
                connection.close()
