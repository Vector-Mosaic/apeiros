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

    def test_loaded_temporal_membership_plan_fallback_rollback_and_retry(self):
        # Two owners share the same terms in both variants. Only content and
        # revision change. Distinct uncased scalars force a cut past the
        # resident entry bound without relying on random input or a test knob.
        text = "later-only " + "".join(chr(0x4E00 + i) for i in range(3000))
        originals = [_source(f"spill-{i}", 1, "shared", origin=0) for i in range(2)]
        replacements = [_source(s.identity, 2, text, origin=10) for s in originals]
        events = [event for s in originals for event in _selection(0, s, 1)]
        events.sort(key=lambda event: (event["cut"], tuple(event["owner"])))
        delta = OwnerContentDelta(removed_current=tuple(originals),
            added_current=tuple(replacements), added_retained=tuple(replacements))
        cut = {"project_id": "project", "previous": 9, "target": 10}

        def grams(value):
            return {value[i:i + width] for width in (1, 2, 3)
                for i in range(len(value) - width + 1)}

        expected = len(events) * (1 + len(grams("shared") ^ grams(text)))
        self.assertGreater(expected, 32768)
        with tempfile.TemporaryDirectory(prefix="rhx-plan-fallback-") as directory:
            path = Path(directory) / "plan.sqlite3"
            connection, bridge = self._connection(path)
            descriptor = self._import(connection, bridge, originals, originals, events)
            self.assertGreater(bridge.stats()["counters"]["temporal_plan_resident_rows"], 0)
            snapshot = self._snapshot(connection)
            # This namespace appears only after the entire prefix has moved
            # to SQL and after dictionary admission. Fault the final ordered
            # transition projection, before the temporal writer consumes it.
            connection.execute(
                "CREATE TEMP TRIGGER reject_spilled_delta BEFORE INSERT ON temp.rhx_save_scratch "
                "WHEN NEW.namespace=CAST('temporal.plan/delta' AS BLOB) "
                "BEGIN SELECT RAISE(ABORT,'fixture spilled delta'); END"
            )
            connection.execute("BEGIN IMMEDIATE")
            with self.assertRaisesRegex(sqlite3.DatabaseError,
                    rf"native SQLite step: code={sqlite3.SQLITE_CONSTRAINT} "
                    rf"extended={sqlite3.SQLITE_CONSTRAINT_TRIGGER}"):
                bridge.index(descriptor).apply_delta(delta, update_lifetime=False, store_cut=cut)
            self.assertTrue(connection.in_transaction)
            self.assertEqual(bridge.stats()["counters"]["temporal_plan_spill_rows"], expected)
            self.assertEqual(self._snapshot(connection), snapshot)
            connection.execute("ROLLBACK")
            bridge.abort()
            self._assert_save_staging_cleared(connection, bridge)
            connection.close()

            connection, bridge = self._connection(path)
            self.assertEqual(self._snapshot(connection), snapshot)
            index = bridge.index(descriptor)
            connection.execute("BEGIN IMMEDIATE")
            index.apply_delta(delta, update_lifetime=False, store_cut=cut)
            counters = bridge.stats()["counters"]
            self.assertEqual(counters["temporal_plan_spill_cuts"], 1)
            self.assertEqual(counters["temporal_plan_spill_prefix_rows"], 32768)
            self.assertEqual(counters["temporal_plan_spill_rows"], expected)
            self.assertEqual(counters["temporal_transition_memberships"], expected)
            self.assertGreater(counters["temporal_transition_plan_spilled_bytes"], 0)
            self.assertLessEqual(counters["temporal_plan_peak_charge_bytes"], 32 * 1024 * 1024)
            index.retire_previous_root(descriptor)
            saved = dict(index.descriptor)
            self._assert_save_staging_cleared(connection, bridge)
            connection.execute("COMMIT")
            connection.close()

            connection, bridge = self._connection(path)
            self._assert_all_cuts(bridge.index(saved), {9: originals, 10: replacements})

    def test_loaded_temporal_scratch_reused_statement_failure_rollback_and_retry(self):
        # Fail a reused INSERT at sqlite3_step after earlier writes and custody
        # checks, through the physical path selected by the loaded engine.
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
            custody_names = ("temporal_owner_custody_cache_hits",
                "temporal_owner_custody_cache_misses")
            control_before = bridge.stats()["counters"]
            control.apply_delta(delta, update_lifetime=False, store_cut=store_cut)
            # The real KeyView has returned. Its terminal drain must preserve
            # attempted custody work without requiring a later read or finalize.
            control_after = bridge.stats()["counters"]
            for name in custody_names:
                self.assertGreater(control_after.get(name, 0), control_before.get(name, 0), name)
            self.assertEqual(
                {name: bridge.stats()["counters"].get(name, 0) for name in custody_names},
                {name: control_after.get(name, 0) for name in custody_names},
                "statistics reads must not double-drain a completed KeyView")
            control.retire_previous_root(descriptor)
            wanted_descriptor = dict(control.descriptor)
            wanted_snapshot = self._snapshot(connection)
            connection.execute("ROLLBACK")
            bridge.abort()
            self.assertEqual(self._snapshot(connection), snapshot)
            self._assert_temporal_scratch_cleared(bridge)

            if bridge.segmented:
                # V4 seals the changed temporal postings as new pages. Target
                # a real new root from this exact input's rolled-back control.
                # Its ID cannot match a durable predecessor or an ordinary
                # role page. The failed write must be in the Temporal phase.
                manifest = json.loads(wanted_snapshot["rhx_index_meta"][0][1])
                levels = manifest["temporal"]["posting_segments"]["changes"]["levels"]
                ids = [root["id"] for level in levels for run in
                       [*level["ready"], *(level["merging"] or {}).values()]
                       for root in run["normal"]["roots"]]
                self.assertTrue(ids)
                page_id = max(ids)
                self.assertIs(type(page_id), int)
                self.assertNotIn(page_id, dict(snapshot["rhx_index_pages"]))
                self.assertIn(page_id, dict(wanted_snapshot["rhx_index_pages"]))
                connection.execute(
                    "CREATE TEMP TRIGGER reject_temporal_entry "
                    "BEFORE INSERT ON temp.rhx_stage_pages "
                    f"WHEN NEW.id={page_id} AND NEW.removed=0 "
                    "BEGIN SELECT RAISE(ABORT,'fixture temporal posting insert'); END"
                )
                statement = b"INSERT OR REPLACE INTO temp.rhx_stage_pages VALUES(?,?,0)"
                reuse = "ordinary_page_sql_statement_reuses"
            else:
                # Earlier writers updated the temporal tree through scratch
                # O/A records, followed by the E record targeted here.
                connection.execute(
                    "CREATE TEMP TRIGGER reject_temporal_entry "
                    "BEFORE INSERT ON temp.rhx_temporal_scratch "
                    "WHEN substr(NEW.key,1,1)=x'45' "
                    "AND EXISTS(SELECT 1 FROM rhx_temporal_scratch WHERE substr(key,1,1)=x'4f') "
                    "AND EXISTS(SELECT 1 FROM rhx_temporal_scratch WHERE substr(key,1,1)=x'41') "
                    "BEGIN SELECT RAISE(ABORT,'fixture reused scratch insert'); END"
                )
                statement = b"INSERT OR REPLACE INTO temp.rhx_temporal_scratch VALUES(?,?)"
                reuse = "temporal_scratch_statement_reuses"
            before = bridge.stats()["counters"]
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT INTO scientific_records VALUES(10)")
            rejected = bridge.index(descriptor)
            put_query = hashlib.sha256(statement).hexdigest()
            with self.assertRaisesRegex(sqlite3.DatabaseError,
                    rf"native SQLite step: code={sqlite3.SQLITE_CONSTRAINT} "
                    rf"extended={sqlite3.SQLITE_CONSTRAINT_TRIGGER} query={put_query}"):
                rejected.apply_delta(delta, update_lifetime=False, store_cut=store_cut)
            self.assertTrue(connection.in_transaction, "native failure must not own outer rollback")
            self.assertEqual(connection.execute("SELECT cut FROM scientific_records ORDER BY cut").fetchall(),
                [(9,), (10,)])
            self.assertEqual(self._snapshot(connection), snapshot)
            failed = bridge.stats()["counters"]
            # The injected failure occurs inside temporal work after original
            # custody reads. Returned-error teardown must drain the actual
            # KeyView counters just like success, while authority stays failed.
            for name in custody_names:
                self.assertGreater(failed.get(name, 0), before.get(name, 0), name)
            self.assertEqual(
                {name: bridge.stats()["counters"].get(name, 0) for name in custody_names},
                {name: failed.get(name, 0) for name in custody_names})
            self.assertGreater(failed[reuse], before.get(reuse, 0))
            if bridge.segmented:
                self.assertEqual(failed["save_apply_temporal_failures"]
                    - before.get("save_apply_temporal_failures", 0), 1)
                self.assertGreater(failed["ordinary_page_sql_statement_errors"],
                    before.get("ordinary_page_sql_statement_errors", 0))
            else:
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
            retry_before = bridge.stats()["counters"]
            retry.apply_delta(delta, update_lifetime=False, store_cut=store_cut)
            retry_after = bridge.stats()["counters"]
            for name in custody_names:
                self.assertGreater(retry_after.get(name, 0), retry_before.get(name, 0), name)
            retry.retire_previous_root(descriptor)
            self.assertEqual(retry.descriptor, wanted_descriptor)
            self.assertEqual(self._snapshot(connection), wanted_snapshot)
            self._assert_temporal_scratch_cleared(bridge)
            self.assertGreater(retry_after[reuse], retry_before.get(reuse, 0))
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

    def _page_coalescing_fixture(self):
        retained, current, events, expected = _fixture()
        originals = [_source(f"coalesced-{i:02}", 1,
            f"shared old-only common owner {i:02}", origin=0,
            omissions=("old qualification",) if i % 2 == 0 else ()) for i in range(4)]
        replacements = [_source(source.identity, 2,
            source.fields["root"]["content"] if i == 1 else f"shared new-only revised owner {i:02}",
            origin=10, omissions=("new qualification",) if i % 2 else ())
            for i, source in enumerate(originals[:3])]
        inserted = _source("coalesced-new", 1, "shared new-only inserted owner", origin=10)
        retained = [*retained, *originals]
        current = [*current, *originals]
        events.extend(event for source in originals for event in _selection(0, source, 1))
        events.sort(key=lambda event: (event["cut"], tuple(event["owner"])))
        expected = {cut: [*sources, *originals] for cut, sources in expected.items()}
        # Four removals and four additions are not a revision-only batch: one
        # owner is withdrawn, one is inserted, and one revised body is identical.
        # Shared grams deliberately interleave different owners in Current/Events.
        added = (*replacements, inserted)
        delta = OwnerContentDelta(removed_current=tuple(originals),
            added_current=added, added_retained=added)
        newest = [source for source in current if source not in originals] + list(added)
        return retained, current, events, expected, delta, [*retained, *added], newest

    def _assert_save_staging_cleared(self, connection, bridge):
        self.assertFalse(bridge.stats()["staged"])
        for table in ("rhx_stage_control", "rhx_stage_pages", "rhx_stage_blobs",
                "rhx_stage_blob_refs", "rhx_save_scratch", "rhx_temporal_events",
                "rhx_temporal_scratch"):
            self.assertEqual(connection.execute(f"SELECT count(*) FROM temp.{table}").fetchone(),
                (0,), table)
        self._assert_temporal_scratch_cleared(bridge)

    def _assert_coalesced_ordinary_and_events(self, index, retained, current, *, latest_cut=10):
        # Derive every nonlexical posting from the source oracle, including
        # presence qualifiers; seed removed current directories as empty too.
        ordinary = {}
        for source in retained:
            for directory, _ in source_descriptor_entries(source, "current_at_cut"):
                ordinary.setdefault(directory, {})
        for scope, sources in (("retained_history", retained), ("current_at_cut", current)):
            for source in sources:
                for directory, posting in source_descriptor_entries(source, scope):
                    ordinary.setdefault(directory, {})[posting.key] = posting.to_mapping()
        for directory, wanted in ordinary.items():
            actual = list(index.postings(directory))
            self.assertEqual([posting.key for posting in actual], sorted(wanted), directory)
            self.assertEqual({posting.key: posting.to_mapping() for posting in actual}, wanted,
                directory)

        # This retained lexical route consumes the ordinary Events map, not
        # the temporal historical-cut tree. Old and equal-text revisions must
        # retain their distinct exact source and positions.
        for variant in ("root", "delegated"):
            for cut in sorted({0, 9, latest_cut}):
                for query in ("shared", "old-only", "new-only", "absent-query"):
                    sources = [source for source in retained if source.kind == "context"
                        and source.origin_commit <= cut
                        and query in source.fields[variant]["content"].casefold()]
                    wanted = {(source.kind, source.identity, source.revision): source for source in sources}
                    actual = list(index.search_field(
                        directory_prefix=("lexical", "project", "mission", "retained_history",
                            variant, "context", "content"), query=query, origin_commit_at_most=cut))
                    self.assertEqual([posting.key for posting in actual], sorted(wanted),
                        (variant, cut, query))
                    for posting in actual:
                        source = wanted[posting.key]
                        text = source.fields[variant]["content"].casefold()
                        self.assertEqual(posting.positions, tuple(offset
                            for offset in range(len(text) - len(query) + 1)
                            if text.startswith(query, offset)))
                        self.assertEqual(posting.field_length, len(text))
                        self.assertEqual(posting.payload_digest, source.payload_digest)
                        self.assertEqual(posting.origin_commit, source.origin_commit)
                        self.assertEqual(posting.metadata["reference"], source.reference)
                        self.assertEqual(posting.metadata["selected_at_commit"], source.selected_at_commit)
                        self.assertEqual(posting.metadata["retired_at_commit"], source.retired_at_commit)

    def test_loaded_save_page_coalescing_multi_owner_phase_barriers(self):
        retained, current, events, expected, delta, newest_retained, newest = self._page_coalescing_fixture()
        with tempfile.TemporaryDirectory(prefix="rhx-save-page-coalescing-") as directory:
            path = Path(directory) / "coalescing.sqlite3"
            connection, bridge = self._connection(path)
            connection.execute("CREATE TABLE scientific_records(cut INTEGER PRIMARY KEY)")
            connection.execute("INSERT INTO scientific_records VALUES(9)")
            descriptor = self._import(connection, bridge, retained, current, events)
            snapshot = self._snapshot(connection)
            temporary = self._temporary_objects(connection)
            predecessor = bridge.index(descriptor)
            phases = []
            event_plan_steps = 0
            event_assignments = []
            native_save = bridge.save_content

            def observe_save(previous, control, chunk=b""):
                nonlocal event_plan_steps
                # Use the real serving producer and native save function. A
                # legal unit budget exposes phase boundaries, not a fake engine.
                prior_phase = phases[-1] if phases else None
                page_probes = ("ordinary_write_page_cache_hits",
                    "ordinary_write_page_cache_misses", "page_read_requests")
                if control["action"] == "apply_step":
                    control = {**control, "budget": 1}
                    before = bridge.stats()["counters"]
                result = native_save(previous, control, chunk)
                if control["action"] == "apply_step":
                    phase = result["apply_phase"]
                    if prior_phase == phase == "Events":
                        # Cached point reads count too: a tiny fixture must not
                        # conceal the old per-key preimage walk behind residency.
                        # Compare before the independent predecessor readbacks.
                        after = bridge.stats()["counters"]
                        self.assertEqual(tuple(after.get(name, 0) for name in page_probes),
                            tuple(before.get(name, 0) for name in page_probes),
                            "Events planning must not read indexed preimages")
                        event_plan_steps += 1
                    if not phases or phases[-1] != phase:
                        phases.append(phase)
                        if phase == "Ordinary":
                            rows = connection.execute(
                                "SELECT value FROM temp.rhx_save_scratch "
                                "WHERE namespace=? ORDER BY key",
                                (b"save.apply.events",)).fetchall()
                            self.assertTrue(rows, "the loaded fixture must create Events assignments")
                            for (raw,) in rows:
                                assignment = json.loads(raw)
                                self.assertEqual(set(assignment), {"new"})
                                wanted = assignment["new"]
                                self.assertTrue(wanted == "Missing" or (
                                    isinstance(wanted, dict) and set(wanted) == {"Present"}
                                    and type(wanted["Present"]) is bool))
                                event_assignments.append(wanted)
                        if phase in ("NewHeads", "NewTargets", "Current", "Events", "Ordinary"):
                            self.assertEqual(self._snapshot(connection), snapshot)
                            self._assert_cut(predecessor, 9, current)
                return result

            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT INTO scientific_records VALUES(10)")
            candidate = bridge.index(descriptor)
            bridge.save_content = observe_save
            try:
                candidate.apply_delta(delta, update_lifetime=False,
                    store_cut={"project_id": "project", "previous": 9, "target": 10})
            finally:
                bridge.save_content = native_save
            # These are the actual native continuation phases. Occurrences
            # must seal before successor-head derivation; all derived heads
            # must seal before target derivation. Literal endpoint/history
            # checks below establish the resulting dependencies' meaning.
            self.assertLess(phases.index("Occurrences"), phases.index("NewHeads"))
            self.assertLess(phases.index("NewHeads"), phases.index("NewTargets"))
            self.assertLess(phases.index("NewTargets"), phases.index("Current"))
            self.assertLess(phases.index("Current"), phases.index("Events"))
            self.assertLess(phases.index("Events"), phases.index("Ordinary"))
            self.assertGreater(event_plan_steps, 0)
            self.assertIn("Missing", event_assignments)
            self.assertIn({"Present": True}, event_assignments)
            self.assertIn({"Present": False}, event_assignments)
            self.assertEqual(self._snapshot(connection), snapshot)
            self.assertEqual(connection.execute("SELECT count(*) FROM temp.rhx_save_scratch").fetchone(),
                (0,), "completed apply must release all plans and binary page drafts")
            self._assert_cut(candidate, 9, current)
            self._assert_cut(candidate, 10, newest)
            self._assert_coalesced_ordinary_and_events(candidate, newest_retained, newest)
            staged_pages, staged_bytes = connection.execute(
                "SELECT count(*),coalesce(sum(length(body)),0) "
                "FROM temp.rhx_stage_pages WHERE removed=0").fetchone()
            before_finalize = bridge.stats()["counters"]
            candidate.retire_previous_root(descriptor)
            after_finalize = bridge.stats()["counters"]
            self.assertGreater(staged_pages, 0)
            self.assertGreater(staged_bytes, 0)
            self.assertEqual(after_finalize["page_rows_flushed"] - before_finalize.get("page_rows_flushed", 0),
                staged_pages)
            self.assertEqual(after_finalize["page_body_bytes_flushed"] - before_finalize.get("page_body_bytes_flushed", 0),
                staged_bytes)
            self.assertTrue(connection.in_transaction, "native flush is not a claim of outer COMMIT")
            for phase in ("current", "events", "ordinary", "temporal"):
                self.assertGreater(before_finalize.get(f"save_apply_{phase}_page_writes_staged", 0), 0)
                self.assertGreater(before_finalize.get(f"save_apply_{phase}_page_bytes_staged", 0), 0)
            selected = dict(candidate.descriptor)
            committed = self._snapshot(connection)
            self._assert_save_staging_cleared(connection, bridge)
            self.assertEqual(self._temporary_objects(connection), temporary,
                "coalescing must reuse owner-created TEMP storage, not create another schema")
            connection.execute("COMMIT")
            connection.close()

            connection, bridge = self._connection(path)
            reopened = bridge.index(selected)
            self.assertEqual(reopened.temporal_info()["latest_cut"], 10)
            self._assert_all_cuts(reopened, {**expected, 10: newest})
            self._assert_coalesced_ordinary_and_events(reopened, newest_retained, newest)
            self.assertEqual(self._snapshot(connection), committed)
            self.assertEqual(connection.execute("SELECT cut FROM scientific_records ORDER BY cut").fetchall(),
                [(9,), (10,)])

    def test_loaded_save_page_coalescing_current_delta_failure_rollback_and_retry(self):
        self._loaded_save_page_coalescing_plan_failure_rollback_and_retry(
            "current", "Current ordered delta")

    def test_loaded_save_events_assignment_failure_rollback_and_retry(self):
        self._loaded_save_page_coalescing_plan_failure_rollback_and_retry(
            "events", "Events ordered assignment")

    def _loaded_save_page_coalescing_plan_failure_rollback_and_retry(self, role, label):
        retained, current, events, expected, delta, newest_retained, newest = self._page_coalescing_fixture()
        store_cut = {"project_id": "project", "previous": 9, "target": 10}
        with tempfile.TemporaryDirectory(prefix=f"rhx-save-{role}-plan-failure-") as directory:
            path = Path(directory) / "failure.sqlite3"
            connection, bridge = self._connection(path)
            connection.execute("CREATE TABLE scientific_records(cut INTEGER PRIMARY KEY)")
            connection.execute("INSERT INTO scientific_records VALUES(9)")
            descriptor = self._import(connection, bridge, retained, current, events)
            snapshot = self._snapshot(connection)
            temporary = self._temporary_objects(connection)

            # Actual successful control, including late finalization, establishes
            # exact output bytes. Its outer rollback must also restore science.
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT INTO scientific_records VALUES(10)")
            control = bridge.index(descriptor)
            control.apply_delta(delta, update_lifetime=False, store_cut=store_cut)
            control.retire_previous_root(descriptor)
            wanted_descriptor = dict(control.descriptor)
            wanted_snapshot = self._snapshot(connection)
            self.assertNotEqual(wanted_snapshot, snapshot)
            connection.execute("ROLLBACK")
            bridge.abort()
            self._assert_save_staging_cleared(connection, bridge)
            self.assertEqual(self._snapshot(connection), snapshot)
            self.assertEqual(connection.execute("SELECT cut FROM scientific_records").fetchall(), [(9,)])

            # Small page drafts may remain entirely resident. Inject this
            # loaded failure in the real ordered role plan instead;
            # Rust's forced-spill cases separately exercise draft get/put/clear.
            # No production cache override or enlarged synthetic corpus is needed.
            namespace = f"save.apply.{role}".encode().hex()
            connection.execute("CREATE TEMP TABLE current_delta_probe(first_key BLOB NOT NULL)")
            connection.execute(
                "CREATE TEMP TRIGGER reject_current_delta BEFORE INSERT ON temp.rhx_save_scratch "
                f"WHEN NEW.namespace=x'{namespace}' AND EXISTS(SELECT 1 FROM current_delta_probe) "
                f"BEGIN SELECT RAISE(ABORT,'fixture {label}'); END")
            connection.execute(
                "CREATE TEMP TRIGGER remember_current_delta AFTER INSERT ON temp.rhx_save_scratch "
                f"WHEN NEW.namespace=x'{namespace}' "
                "BEGIN INSERT INTO current_delta_probe VALUES(NEW.key); END")
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT INTO scientific_records VALUES(10)")
            rejected = bridge.index(descriptor)
            with self.assertRaisesRegex(sqlite3.DatabaseError,
                    rf"native SQLite step: code={sqlite3.SQLITE_CONSTRAINT} "
                    rf"extended={sqlite3.SQLITE_CONSTRAINT_TRIGGER}"):
                rejected.apply_delta(delta, update_lifetime=False, store_cut=store_cut)
            self.assertTrue(connection.in_transaction, "scratch failure must not own outer rollback")
            self.assertEqual(connection.execute("SELECT cut FROM scientific_records ORDER BY cut").fetchall(),
                [(9,), (10,)])
            self.assertEqual(self._snapshot(connection), snapshot)
            with self.assertRaises(sqlite3.DatabaseError):
                bridge.save_content(descriptor, {"action": "apply_step", "budget": 1})
            connection.execute("ROLLBACK")
            bridge.abort()
            self._assert_save_staging_cleared(connection, bridge)
            self.assertEqual(self._snapshot(connection), snapshot)
            self.assertEqual(connection.execute("SELECT cut FROM scientific_records").fetchall(), [(9,)])
            connection.execute("DROP TRIGGER temp.reject_current_delta")
            connection.execute("DROP TRIGGER temp.remember_current_delta")
            connection.execute("DROP TABLE temp.current_delta_probe")
            self.assertEqual(self._temporary_objects(connection), temporary)
            connection.close()

            # Fresh connection/extension state must see only the old committed
            # horizon. Retry is a qualification case, not an automatic retry rule.
            connection, bridge = self._connection(path)
            reopened = bridge.index(descriptor)
            self.assertFalse(bridge.stats()["staged"])
            self.assertEqual(reopened.temporal_info()["latest_cut"], 9)
            self._assert_all_cuts(reopened, expected)
            self._assert_coalesced_ordinary_and_events(reopened, retained, current, latest_cut=9)
            self.assertEqual(self._snapshot(connection), snapshot)
            with self.assertRaises(sqlite3.DatabaseError):
                list(reopened.inventory_at_cut(_directory(), 10))
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT INTO scientific_records VALUES(10)")
            retry = bridge.index(descriptor)
            retry.apply_delta(delta, update_lifetime=False, store_cut=store_cut)
            retry.retire_previous_root(descriptor)
            self.assertEqual(retry.descriptor, wanted_descriptor)
            self.assertEqual(self._snapshot(connection), wanted_snapshot)
            self._assert_save_staging_cleared(connection, bridge)
            connection.execute("COMMIT")
            connection.close()

            connection, bridge = self._connection(path)
            reopened = bridge.index(wanted_descriptor)
            self.assertEqual(reopened.temporal_info()["latest_cut"], 10)
            self._assert_cut(reopened, 9, current)
            self._assert_cut(reopened, 10, newest)
            self._assert_coalesced_ordinary_and_events(reopened, newest_retained, newest)
            self.assertEqual(self._snapshot(connection), wanted_snapshot)
            self.assertEqual(connection.execute("SELECT cut FROM scientific_records ORDER BY cut").fetchall(),
                [(9,), (10,)])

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
        if bridge.segmented:
            # Current writers refuse to publish an unbound control import.
            # The missing temporal basis cannot masquerade as a v4 history.
            with self.assertRaisesRegex(sqlite3.DatabaseError,
                    "native posting profile requires its frozen temporal basis"):
                bridge.finalize(None, descriptor)
            self.assertTrue(connection.in_transaction)
            connection.execute("ROLLBACK")
            bridge.abort()
            self.assertFalse(bridge.stats()["staged"])
            self.assertIsNone(connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name='rhx_index_meta'").fetchone())
            return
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
