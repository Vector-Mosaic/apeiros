"""Indexed discovery/permission parity, not a substitute for Store authentication.

The small SQLite fixture uses the real organization DDL and pure domain changes.
Hydration is replaced to count selected bodies; Store integrity and commit
recovery are exercised by the separate integration owner.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import re
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core import workspace_store as store_module  # noqa: E402
from research_core.mission_organization import OrganizationError, authorize_inspection  # noqa: E402
from research_core.research_model import deep_thaw  # noqa: E402
from test_mission_organization import OrganizationHarness  # noqa: E402


class MissionOrganizationPagingTests(unittest.TestCase):
    def setUp(self):
        self.h = OrganizationHarness()
        self.role1 = self.h.bootstrap()
        self.executive = self.h.investigation(self.role1)
        other = self.h.investigation(self.role1, "investigation.b")
        self.worker = self.h.assignment(self.executive)
        self.helper = self.h.assignment(self.worker, identity="assignment.child", parent="assignment.a", role="helper")
        self.h.assignment(self.executive, identity="assignment.sibling")
        self.h.assignment(other, responsibility_id="investigation.b", identity="assignment.b")
        self.successor = self.h.successor(self.role1, "responsibility", "investigation.a", transfer=False)
        for kind, identity in (
            ("responsibility", "investigation.a"), ("responsibility", "investigation.b"),
            ("assignment", "assignment.a"), ("assignment", "assignment.child"),
            ("assignment", "assignment.sibling"), ("participant", self.worker["participant_id"]),
            ("participant", self.helper["participant_id"]), ("participant", self.executive["participant_id"]),
        ):
            self.h.apply("grant_maintenance", {"grant_id": "grant." + kind + "." + identity,
                "grantee_kind": kind, "grantee_id": identity,
                "scope": {"owner_kind": "context", "owner_id": "context.a", "treatment_ids": None},
                "reason": "Maintain the particular scientific account."}, self.role1)
        self.connection = sqlite3.connect(":memory:")
        self.addCleanup(self.connection.close)
        self.connection.row_factory = sqlite3.Row
        ddl = (PACKAGE_ROOT / "research_core/migrations/0013_continuing_mission_organization.sql").read_text(encoding="utf-8")
        # This fixture isolates SQL discovery; it does not manufacture a native
        # root or pretend its rows have committed Store provenance. FK history
        # and authenticated hydration belong to the integration fixture.
        for statement in re.findall(r"CREATE (?:TABLE|INDEX) mission_organization_.*?;", ddl, re.S):
            self.connection.execute(statement)
        for (kind, identity), record in self.h.records.items():
            self._write(kind, identity, record)
        self.connection.commit()
        self.hydrated = []
        self.statements = []
        self.connection.set_trace_callback(self.statements.append)

        @contextmanager
        def connection_scope(*, read_only=False):
            self.assertTrue(read_only)
            yield self.connection
        self.facade = SimpleNamespace(project_id="project.paging", _connection=connection_scope,
            _metadata=lambda connection: {"schema_version": 13},
            _verify_current_generation_if_required=lambda connection, metadata: None)
        self.patcher = patch.object(store_module, "_organization_record_from_connection", side_effect=self._hydrate)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def _write(self, kind, identity, record):
        document = deep_thaw(record["document"])
        revision = record["revision"]
        self.connection.execute("INSERT INTO mission_organization_revision VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (self.h.mission_id, kind, identity, revision, None if revision == 1 else revision - 1,
             json.dumps(document), record["payload_digest"], "fixture", "2026-10-29T00:00:00Z", 0, "a" * 64))
        self.connection.execute("INSERT OR REPLACE INTO mission_organization_head VALUES (?,?,?,?,?,?)",
            (self.h.mission_id, kind, identity, revision, record["payload_digest"], 0))

    def _hydrate(self, connection, *, mission_id, record_kind, record_id, **unused):
        self.hydrated.append((record_kind, record_id))
        row = connection.execute("SELECT r.* FROM mission_organization_revision r JOIN mission_organization_head h"
            " ON h.mission_id=r.mission_id AND h.record_kind=r.record_kind AND h.record_id=r.record_id"
            " AND h.revision=r.revision AND h.payload_digest=r.payload_digest"
            " WHERE h.mission_id=? AND h.record_kind=? AND h.record_id=?",
            (mission_id, record_kind, record_id)).fetchone()
        return None if row is None else {"record_kind": record_kind, "record_id": record_id,
            "revision": row["revision"], "payload_digest": row["payload_digest"],
            "document": json.loads(row["document_json"])}

    def page(self, **kwargs):
        return store_module.WorkspaceStore.read_mission_organization_page(self.facade, self.h.mission_id, **kwargs)

    def all_keys(self, **kwargs):
        result, after = [], None
        while True:
            before = len(self.hydrated)
            page = self.page(page_size=3, after=after, **kwargs)
            self.assertLessEqual(len(page["records"]), 3)
            self.assertLessEqual(len(self.hydrated) - before, 3 + (kwargs.get("scope_kind") is not None))
            result.extend((item["record_kind"], item["record_id"]) for item in page["records"])
            after = page["next_after"]
            if after is None:
                break
            self.assertEqual(list(result[-1]), after)
        self.assertEqual(sorted(set(result)), result)
        return result

    def allowed(self, binding):
        allowed = []
        for kind, identity in self.h.records:
            try:
                authorize_inspection(self.h.state, binding, kind, identity)
            except OrganizationError:
                continue
            allowed.append((kind, identity))
        return sorted(allowed)

    def test_scope_pages_equal_domain_permission_for_every_record_kind(self):
        for binding, scope_kind, scope_id in (
            (self.role1, None, None),
            (self.executive, "responsibility", "investigation.a"),
            (self.successor, "responsibility", "investigation.a"),
            (self.worker, "assignment", "assignment.a"),
            (self.helper, "assignment", "assignment.child"),
        ):
            with self.subTest(scope_kind=scope_kind, participant=binding["participant_id"]):
                self.assertEqual(self.allowed(binding), self.all_keys(scope_kind=scope_kind, scope_id=scope_id))

    def test_kind_filter_exact_participant_and_keyset_exhaustion(self):
        expected = [key for key in self.allowed(self.executive) if key[0] == "participant"]
        self.assertEqual(expected, self.all_keys(record_kind="participant", scope_kind="responsibility", scope_id="investigation.a"))
        page = self.page(record_kind="participant", scope_kind="participant", scope_id=self.helper["participant_id"])
        self.assertEqual([self.helper["participant_id"]], [item["record_id"] for item in page["records"]])
        self.assertIsNone(page["next_after"])
        self.assertEqual((), self.page(record_kind="participant", after=["participant", self.helper["participant_id"]],
            scope_kind="participant", scope_id=self.helper["participant_id"])["records"])

    def test_old_membership_does_not_make_a_current_sibling_descendant(self):
        key = ("assignment", "assignment.child")
        old = self.h.records[key]
        moved = {**old, "revision": old["revision"] + 1, "payload_digest": "b" * 64,
                 "document": {**deep_thaw(old["document"]), "parent_assignment_id": "assignment.sibling"}}
        self._write(*key, moved)
        seen = self.all_keys(scope_kind="assignment", scope_id="assignment.a")
        self.assertNotIn(key, seen)
        self.assertNotIn(("participant", self.helper["participant_id"]), seen)
        self.assertNotIn(("launch", "l.assignment.child"), seen)
        self.assertNotIn(("maintenance_grant", "grant.assignment.assignment.child"), seen)
        self.assertNotIn(("maintenance_grant", "grant.participant." + self.helper["participant_id"]), seen)

    def test_scoped_selection_is_indexed_before_hydration(self):
        self.all_keys(scope_kind="assignment", scope_id="assignment.a")
        selects = [query for query in self.statements if query.startswith("WITH RECURSIVE")]
        self.assertTrue(selects)
        plans = "\n".join(str(row[3]) for query in selects
                          for row in self.connection.execute("EXPLAIN QUERY PLAN " + query))
        self.assertIn("mission_organization_assignment_parent", plans)
        self.assertIn("mission_organization_participant_assignment", plans)
        self.assertIn("mission_organization_launch_target", plans)
        self.assertIn("mission_organization_revision_grantee", plans)
        for query in selects:
            self.assertRegex(query, r"LIMIT [1-4]$")

    def test_direct_responsibility_pages_push_keyset_into_the_scope_index(self):
        for kind, after_id, index in (
            ("assignment", "assignment.a", "mission_organization_assignment_responsibility"),
            ("participant", "p.assignment.a", "mission_organization_participant_responsibility"),
        ):
            self.statements.clear()
            self.page(record_kind=kind, scope_kind="responsibility", scope_id="investigation.a",
                      after=[kind, after_id], page_size=2)
            query = next(query for query in self.statements if query.startswith("WITH RECURSIVE"))
            plan = "\n".join(str(row[3]) for row in self.connection.execute("EXPLAIN QUERY PLAN " + query))
            self.assertIn("SEARCH r USING INDEX " + index, plan)
            self.assertIn("record_id>?", plan)

    def test_native_binding_lookup_uses_current_revision_and_two_exact_indexes(self):
        view = store_module._OrganizationRecords(self.connection, "project.paging", self.h.mission_id)
        self.assertEqual((self.worker["participant_id"],), view.native_binding_participant_ids(
            execution_id=self.worker["execution_id"], native_thread_id="other"))
        key = ("participant", self.worker["participant_id"])
        old = self.h.records[key]
        self._write(*key, {**old, "revision": old["revision"] + 1, "payload_digest": "c" * 64,
            "document": {**deep_thaw(old["document"]), "execution_id": "renewed", "native_thread_id": "renewed-thread"}})
        self.assertEqual((), view.native_binding_participant_ids(
            execution_id=self.worker["execution_id"], native_thread_id=self.worker["native_thread_id"]))
        self.assertEqual((self.worker["participant_id"],), view.native_binding_participant_ids(
            execution_id="other", native_thread_id="renewed-thread"))
        selects = [query for query in self.statements if query.startswith("SELECT r.record_id") and "INDEXED BY mission_organization_participant_" in query]
        plans = "\n".join(str(row[3]) for query in selects for row in self.connection.execute("EXPLAIN QUERY PLAN " + query))
        self.assertIn("mission_organization_participant_execution", plans)
        self.assertIn("mission_organization_participant_thread", plans)

    def test_invalid_selectors_fail_before_query_or_hydration(self):
        for kwargs in ({"page_size": 0}, {"page_size": True}, {"page_size": 201},
                       {"after": "invented"}, {"after": ["unknown", "x"]},
                       {"record_kind": "participant", "after": ["launch", "x"]},
                       {"scope_kind": "participant", "scope_id": "p"},
                       {"scope_id": "without-kind"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.page(**kwargs)
        self.assertEqual([], self.hydrated)
        self.assertEqual([], self.statements)


if __name__ == "__main__":
    unittest.main()
