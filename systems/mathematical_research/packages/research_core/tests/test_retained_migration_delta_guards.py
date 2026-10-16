"""Focused delta guard/selection tests; execute on RH staging.

The SQLite rows below are synthetic routing fixtures, not authenticated Store
history. Journal/source authentication and native application belong to the
separate loaded importer tests. These cases only exercise guards and the exact
candidate-selection queries, including their 256-row continuation boundary.
"""
from contextlib import closing
from itertools import count
from pathlib import Path
import json
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from research_core import owner_content_access as access
from research_core import retained_migration_delta as delta
from research_core import workspace_schema as schema
from research_core import workspace_store as store


class RetainedMigrationDeltaGuardTests(unittest.TestCase):
    def test_source_cache_requires_immutable_exact_connection_and_accounts_document(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "source.sqlite3"
            with closing(sqlite3.connect(database)) as writer:
                writer.execute("CREATE TABLE workspace_metadata (singleton INTEGER PRIMARY KEY, "
                    "project_id TEXT, current_project_commit INTEGER, schema_version INTEGER, "
                    "root_digest_version INTEGER)")
                writer.execute("INSERT INTO workspace_metadata VALUES (1,'project',10,12,6)")
                writer.commit()
                with self.assertRaisesRegex(store.WorkspaceIntegrityError, "immutable readonly"):
                    delta.SourceCache(writer)
            with closing(schema.open_snapshot_connection(database)) as readonly:
                with self.assertRaisesRegex(store.WorkspaceIntegrityError, "immutable readonly"):
                    delta.SourceCache(readonly)
            with closing(schema.open_immutable_snapshot_connection(database)) as source, \
                    closing(schema.open_immutable_snapshot_connection(database)) as other:
                cache = delta.SourceCache(source)
                self.assertIs(cache.source, source)
                with self.assertRaisesRegex(store.WorkspaceIntegrityError, "another source connection"):
                    delta.inspect_cut(other, project_id="project", cut=10,
                        limits=dict.fromkeys(delta.LIMIT_KEYS, 100), cache=cache)
                for bound in (0, True, 64 * 1024 * 1024 + 1):
                    with self.subTest(bound=bound), self.assertRaises(ValueError):
                        delta.SourceCache(source, max_bytes=bound)

                source_value = access.SourceProjection(
                    project_id="project", mission_id="mission", kind="context", identity="context",
                    revision=1, payload_digest="a" * 64, origin_commit=1,
                    document={"private_unprojected_payload": "x" * 65536},
                    fields={"root": {"id": "context", "title": "", "content": "", "relationships": ""}},
                    selected_at_commit=1)
                cache.put("a", source_value)
                charge = cache.bytes
                self.assertGreater(charge, 65536)
                self.assertIs(cache.get("a"), source_value)
                too_small = delta.SourceCache(source, max_bytes=charge - 1)
                too_small.put("oversized", source_value)
                self.assertIsNone(too_small.get("oversized"))
                self.assertEqual(too_small.bytes, 0)

                bounded = delta.SourceCache(source, max_bytes=2 * charge)
                bounded.put("a", source_value)
                bounded.put("b", source_value)
                self.assertIs(bounded.get("a"), source_value)
                bounded.put("c", source_value)
                self.assertIsNone(bounded.get("b"))
                self.assertIs(bounded.get("a"), source_value)
                self.assertIs(bounded.get("c"), source_value)
                self.assertEqual(bounded.bytes, 2 * charge)

    def test_budget_rejects_open_or_invalid_limits_and_exceeding_exact_bound(self):
        limits = dict.fromkeys(delta.LIMIT_KEYS, 3)
        for invalid in ({}, {**limits, "unknown": 1}, {**limits, "source_bytes": 0},
                        {**limits, "source_bytes": True}):
            with self.subTest(limits=invalid), self.assertRaises(ValueError):
                delta._Budget(invalid)
        budget = delta._Budget(limits)
        budget.add("source_bytes", 3)
        self.assertEqual(budget.work["source_bytes"], 3)
        with self.assertRaisesRegex(delta.DeltaAdmissionError, r"source_bytes.*4 > 3"):
            budget.add("source_bytes")
        for amount in (-1, True):
            with self.subTest(amount=amount), self.assertRaisesRegex(
                    store.WorkspaceIntegrityError, "invalid work accounting"):
                budget.add("source_fields", amount)
        budget.add("capture_fanout", 2)
        self.assertEqual(budget.work["capture_fanout"], 2)

    def test_source_progress_preserves_callback_failures_and_clears_sql_handler(self):
        class StopRequested(BaseException):
            pass

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "source.sqlite3"
            with closing(sqlite3.connect(database)) as writer:
                writer.execute("CREATE TABLE marker (value INTEGER)")
                writer.commit()
            with closing(schema.open_immutable_snapshot_connection(database)) as source:
                limits = dict.fromkeys(delta.LIMIT_KEYS, 100)
                summary = {"project_id": "project", "cut": 10, "work": {"source_records": 0}}
                projected = access.OwnerContentDelta()
                in_sql, observed = [False], []
                verified_schema = object()

                def sql_work():
                    # Enough actual SQLite VM work to invoke its progress hook;
                    # no Store history, native execution or source mutation.
                    in_sql[0] = True
                    try:
                        result = source.execute("WITH RECURSIVE work(n) AS "
                            "(VALUES(1) UNION ALL SELECT n+1 FROM work WHERE n<100000) "
                            "SELECT sum(n) FROM work").fetchone()[0]
                        self.assertEqual(result, 5000050000)
                    finally:
                        in_sql[0] = False

                def inner(connection, **arguments):
                    self.assertIs(connection, source)
                    self.assertEqual(arguments["project_id"], "project")
                    self.assertEqual(arguments["cut"], 10)
                    self.assertTrue(connection.in_transaction)
                    self.assertIs(store._active_audit_verified_schema(
                        connection, project_id="project"), verified_schema)
                    sql_work()
                    return summary, projected

                def observe(event):
                    if in_sql[0]:
                        observed.append(event)

                with patch.object(delta.time, "monotonic", side_effect=count()), \
                        patch.object(delta.store, "verify_schema_contract", return_value=verified_schema), \
                        patch.object(delta, "_derive_inner", side_effect=inner) as derive:
                    actual_summary, actual_delta = delta.prepare_cut(source, project_id="project",
                        cut=10, limits=limits, progress=observe)
                    derive.assert_called_once()
                self.assertIs(actual_summary, summary)
                self.assertIs(actual_delta, projected)
                self.assertFalse(source.in_transaction)
                self.assertTrue(observed, "progress must arrive during actual SQL work")
                for event in observed:
                    self.assertTrue({"point", "phase", "cut", "work"} <= set(event))
                    self.assertEqual(event["point"], "source_derivation")
                    self.assertEqual(event["cut"], 10)
                observed_count = len(observed)
                sql_work()
                self.assertEqual(len(observed), observed_count, "success must clear the SQL handler")
                source.execute("BEGIN")
                with patch.object(delta.store, "verify_schema_contract", return_value=verified_schema), \
                        patch.object(delta, "_derive_inner", side_effect=inner):
                    delta.prepare_cut(source, project_id="project", cut=10, limits=limits)
                self.assertTrue(source.in_transaction, "caller-owned snapshot must remain held")
                source.execute("ROLLBACK")

                for entrypoint, failure in (("inspect", StopRequested("requested stop")),
                                            ("derive", ValueError("progress consumer failed"))):
                    calls = []
                    def fail_in_sql(event):
                        if in_sql[0]:
                            calls.append(event)
                            raise failure
                    with self.subTest(entrypoint=entrypoint), \
                            patch.object(delta.time, "monotonic", side_effect=count()), \
                            patch.object(delta.store, "verify_schema_contract", return_value=verified_schema), \
                            patch.object(delta, "_derive_inner", side_effect=inner) as derive:
                        with self.assertRaises(type(failure)) as caught:
                            if entrypoint == "inspect":
                                delta.inspect_cut(source, project_id="project", cut=10,
                                                  limits=limits, progress=fail_in_sql)
                            else:
                                delta.derive_delta(source, plan=summary, limits=limits,
                                                   progress=fail_in_sql)
                        self.assertIs(caught.exception, failure)
                        derive.assert_called_once()
                        self.assertTrue(calls, "failure must originate inside SQLite's progress callback")
                    calls_count = len(calls)
                    self.assertFalse(source.in_transaction)
                    self.assertEqual(source.execute("SELECT 1").fetchone()[0], 1)
                    sql_work()
                    self.assertEqual(len(calls), calls_count, "failure must clear the SQL handler")

    def test_capture_candidate_union_uses_source_ordinals_and_exact_boundaries(self):
        with closing(sqlite3.connect(":memory:")) as connection:
            connection.row_factory = sqlite3.Row
            connection.executescript("""
                CREATE TABLE evidence_capture_source (evidence_id TEXT, evidence_revision INTEGER,
                    source_ordinal INTEGER, capture_id TEXT);
                CREATE TABLE capture_scope_annotation_revision
                    (annotation_id TEXT, revision INTEGER, capture_id TEXT);
                CREATE TABLE raw_capture (capture_id TEXT PRIMARY KEY, mission_id TEXT,
                    executive_epoch_id TEXT, capture_kind TEXT, created_at TEXT);
                CREATE INDEX raw_capture_mission_epoch_order
                    ON raw_capture(mission_id,executive_epoch_id,created_at,capture_id);
                CREATE TABLE transition_journal
                    (project_commit_no INTEGER, command_kind TEXT, auxiliary_writes_json TEXT);
                CREATE INDEX transition_journal_capture_commit ON transition_journal(project_commit_no)
                    WHERE command_kind='commit_raw_capture';
                CREATE TABLE executive_epoch_event (project_commit_no INTEGER, mission_id TEXT,
                    executive_epoch_id TEXT, event_kind TEXT);
            """)
            # The actual column is source_ordinal, not ordinal. Cross one page.
            evidence_captures = {f"evidence-{number:03d}" for number in range(257)}
            connection.executemany("INSERT INTO evidence_capture_source VALUES ('evidence',1,?,?)",
                [(number, f"evidence-{number:03d}") for number in range(257)])
            connection.executemany("INSERT INTO evidence_capture_source VALUES ('evidence',2,?,?)",
                [(0, "evidence-000"), (1, "selected-new-scope")])
            connection.execute("INSERT INTO capture_scope_annotation_revision VALUES ('annotation',1,'annotation-old')")
            # Equal timestamps exercise the capture-id tie-breaker. Timestamps
            # do not determine eligibility: the origin journal cut does.
            connection.executemany("INSERT INTO raw_capture VALUES (?,?,?,?,?)", [
                ("terminal-old", "mission", "terminal-epoch", "assignment", "same-time"),
                ("terminal-future", "mission", "terminal-epoch", "output", "same-time"),
                ("other-mission", "other", "terminal-epoch", "output", "same-time"),
                ("failed-old-output", "mission", "failed-epoch", "output", "same-time"),
                ("failed-future", "mission", "failed-epoch", "output", "same-time"),
                ("failed-assignment", "mission", "failed-epoch", "assignment", "same-time"),
                ("at-old-cut", "mission", None, "assignment", "same-time"),
                ("checkpoint-new", "mission", None, "assignment", "same-time"),
                ("new-capture", "mission", None, "assignment", "same-time"),
                ("checkpoint-future", "mission", None, "assignment", "same-time"),
            ])
            for cut, identity in ((1, "terminal-old"), (2, "failed-old-output"),
                                  (3, "failed-assignment"), (5, "at-old-cut"), (6, "checkpoint-new"),
                                  (8, "other-mission"), (10, "new-capture"), (11, "checkpoint-future"),
                                  (12, "terminal-future"), (13, "failed-future")):
                connection.execute("INSERT INTO transition_journal VALUES (?,'commit_raw_capture',?)",
                    (cut, json.dumps([{"primary_key": {"capture_id": identity}}])))
            connection.execute("INSERT INTO executive_epoch_event VALUES (7,'mission','failed-epoch','failed_before_checkpoint')")
            journal = SimpleNamespace(row={"project_id": "project", "project_commit_no": 10},
                evidence_head_advances=[{"evidence_id": "evidence", "expected_revision": 1, "target_revision": 2}])
            def prepared(table, **values):
                return SimpleNamespace(table=store.AuxiliaryTable(table), values=values)
            rows = [
                prepared("raw_capture", capture_id="new-capture"),
                prepared("raw_capture_artifact", capture_id="new-capture"),
                prepared("evidence_capture_source", capture_id="issued-source"),
                prepared("capture_scope_annotation_revision", annotation_id="annotation", revision=2,
                         predecessor_revision=1, capture_id="annotation-new"),
                prepared("executive_epoch_event", mission_id="mission", executive_epoch_id="terminal-epoch",
                         event_kind="checkpointed"),
                prepared("continuation_checkpoint", mission_id="mission"),
            ]
            authenticated, accepted = [], set()
            future = {"terminal-future", "failed-future", "checkpoint-future"}
            with patch.object(delta.capture, "_checkpoint_at_cut",
                              return_value={"project_commit_no": 5}) as checkpoint:
                delta._capture_candidates(connection, journal, rows, accepted.add,
                    lambda identity, revision: authenticated.append((identity, revision)))
            checkpoint.assert_called_once_with(connection, "project", "mission", 9)
            self.assertEqual(authenticated, [("evidence", 1), ("evidence", 2)])
            self.assertTrue(accepted.isdisjoint(future))
            self.assertEqual(accepted, evidence_captures | {
                "selected-new-scope", "new-capture", "issued-source", "annotation-new", "annotation-old",
                "terminal-old", "checkpoint-new", "failed-old-output"})


if __name__ == "__main__":
    unittest.main()
