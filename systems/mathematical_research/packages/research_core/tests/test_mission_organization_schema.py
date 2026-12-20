"""Additive organization DDL and historical native schema selection.

Execute on RH staging.  These bounded contract tests do not substitute for the
Store's real stopped transition, recovery, or native save qualification.
"""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core import native_store_profile as profile
from research_core import workspace_schema as schema
from research_core import workspace_store as store


def native_schema12(connection):
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=OFF")
    main, _temporary = profile.expected_schema_objects(12)
    for item in sorted(main, key=lambda item: (item["type"] != "table", item["type"], item["name"])):
        connection.execute(item["sql"])
    for migration in schema.load_migrations():
        if migration.version <= 12:
            connection.execute("INSERT INTO schema_migration VALUES(?,?,?,?)",
                (migration.version, migration.name, migration.digest_sha256, "2026-10-29T00:00:00Z"))
    connection.execute("PRAGMA user_version=12")


def apply_ddl13(connection):
    migration = next(item for item in schema.load_migrations() if item.version == 13)
    for statement in schema._iter_statements(migration.sql):
        connection.execute(statement)
    connection.execute("INSERT INTO schema_migration VALUES(?,?,?,?)",
        (migration.version, migration.name, migration.digest_sha256, "2026-10-29T00:00:01Z"))
    connection.execute("PRAGMA user_version=13")


class MissionOrganizationSchemaTests(unittest.TestCase):
    def test_declared_profiles_keep_native_storage_and_historical_schema_distinct(self):
        old, _ = profile.expected_schema_objects(12)
        new, _ = profile.expected_schema_objects(13)
        old_by_name = {item["name"]: item for item in old}
        new_by_name = {item["name"]: item for item in new}
        self.assertEqual(set(old_by_name) - set(new_by_name), set())
        self.assertEqual(set(new_by_name) - set(old_by_name), {
            "mission_organization_revision", "mission_organization_head",
            "mission_organization_revision_cut", "mission_organization_revision_grantee",
            "mission_organization_assignment_parent", "mission_organization_assignment_responsibility",
            "mission_organization_participant_assignment", "mission_organization_participant_responsibility",
            "mission_organization_launch_target", "mission_organization_participant_execution",
            "mission_organization_participant_thread",
        })
        changed = {name for name in old_by_name if old_by_name[name] != new_by_name[name]}
        self.assertEqual(changed, {
            "workspace_root_contract_transition", "capture_scope_annotation_revision",
            "current_dependency_node", "migration_execution",
        })
        self.assertNotEqual(profile.declared_physical_contract(12), profile.declared_physical_contract(13))
        self.assertNotEqual(profile.declared_physical_contract(12), schema.registered_schema_contract(12))
        first = profile.declared_physical_contract(13)
        expected = first.copy()
        first["schema_object_digest"] = "0" * 64
        self.assertEqual(profile.declared_physical_contract(13), expected)
        self.assertTrue(schema.is_direct_mission_generation(12, 6, "mission_runtime"))
        self.assertTrue(schema.is_direct_mission_generation(13, 6, "mission_runtime"))
        self.assertFalse(schema.is_direct_mission_generation(13, 5, "mission_runtime"))

    def test_ddl_preserves_original_annotation_and_index_without_reading_corpus(self):
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as connection:
            native_schema12(connection)
            # These sentinel rows test exact physical retention, not a valid
            # scientific Store.  The integration tests own full provenance.
            connection.execute("INSERT INTO rhx_index_pages VALUES(?,?)", (7, b"existing native page"))
            connection.execute("INSERT INTO rhx_index_blobs VALUES(?,?)", ("a" * 64, b"existing blob"))
            annotation = ("a", 1, "c", "reviewed-no-current-semantic-delta", "{}", "active",
                          None, "original-author", "original-epoch", "t", "b" * 64, "c" * 64)
            connection.execute("INSERT INTO capture_scope_annotation_revision VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", annotation)
            original = tuple(connection.execute("SELECT * FROM capture_scope_annotation_revision").fetchone())
            node = ("d" * 64, "mission_continuity", "{}", "{}", "e" * 64,
                    None, None, 0, None, None, 0, 1, "f" * 64)
            connection.execute("INSERT INTO current_dependency_node VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", node)
            def authorizer(action, first, second, database, trigger):
                if action == sqlite3.SQLITE_READ and first in {
                    "rhx_index_pages", "rhx_index_blobs", "mission_revision", "evidence_item_revision", "raw_capture"
                }:
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            connection.set_authorizer(authorizer)
            connection.execute("BEGIN EXCLUSIVE")
            apply_ddl13(connection)
            connection.execute("COMMIT")
            connection.set_authorizer(None)
            self.assertEqual(tuple(connection.execute("SELECT * FROM capture_scope_annotation_revision").fetchone()), original)
            self.assertEqual(tuple(connection.execute("SELECT * FROM current_dependency_node").fetchone()), node)
            self.assertEqual(tuple(connection.execute("SELECT * FROM rhx_index_pages").fetchone()), (7, b"existing native page"))
            self.assertEqual(tuple(connection.execute("SELECT * FROM rhx_index_blobs").fetchone()), ("a" * 64, b"existing blob"))
            query = ("SELECT annotation_id FROM capture_scope_annotation_revision "
                     "WHERE annotation_id || '@' || CAST(revision AS TEXT) = ?")
            plan = tuple(str(row[3]) for row in connection.execute("EXPLAIN QUERY PLAN " + query, ("a@1",)))
            self.assertTrue(any("USING INDEX capture_annotation_revision_history_seek" in step for step in plan), plan)
            self.assertEqual([row[0] for row in connection.execute(query, ("a@1",))], ["a"])
            actual = schema.schema_object_digest(connection)
            self.assertEqual(actual, profile.declared_physical_contract(13)["schema_object_digest"])
            epoch_column = next(row for row in connection.execute("PRAGMA table_info(capture_scope_annotation_revision)")
                                if row["name"] == "created_epoch_id")
            self.assertEqual(epoch_column["notnull"], 0)

    def test_current_grant_lookup_uses_scoped_index_and_excludes_old_grantees(self):
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as connection:
            native_schema12(connection)
            connection.execute("PRAGMA trusted_schema=OFF")
            apply_ddl13(connection)
            # A grant can change its grantee.  An older matching revision is
            # discoverable history, never current admission authority.
            for revision, participant in ((1, "old-participant"), (2, "current-participant")):
                payload = schema.canonical_payload({"grantee_kind": "participant", "grantee_id": participant})
                connection.execute(
                    "INSERT INTO mission_organization_revision VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    ("mission", "maintenance_grant", "grant", revision,
                     None if revision == 1 else 1, payload.text, payload.sha256,
                     "actor", "t", revision, "a" * 64),
                )
            connection.execute("INSERT INTO mission_organization_head VALUES(?,?,?,?,?,?)",
                ("mission", "maintenance_grant", "grant", 2, payload.sha256, 2))
            query = (
                "SELECT r.record_id FROM mission_organization_revision r "
                "JOIN mission_organization_head h ON h.mission_id=r.mission_id "
                "AND h.record_kind=r.record_kind AND h.record_id=r.record_id "
                "AND h.revision=r.revision AND h.payload_digest=r.payload_digest "
                "WHERE r.mission_id=? AND r.record_kind='maintenance_grant' "
                "AND json_extract(r.document_json,'$.grantee_kind')=? "
                "AND json_extract(r.document_json,'$.grantee_id')=?"
            )
            def authorizer(action, first, second, database, trigger):
                if action == sqlite3.SQLITE_READ and first not in {
                    "mission_organization_revision", "mission_organization_head",
                }:
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            connection.set_authorizer(authorizer)
            parameters = ("mission", "participant", "current-participant")
            plan = tuple(str(row[3]) for row in connection.execute("EXPLAIN QUERY PLAN " + query, parameters))
            self.assertTrue(any("SEARCH r USING INDEX mission_organization_revision_grantee" in step for step in plan), plan)
            self.assertFalse(any(step.startswith("SCAN ") for step in plan), plan)
            self.assertEqual([row[0] for row in connection.execute(query, parameters)], ["grant"])
            self.assertEqual(list(connection.execute(query, ("mission", "participant", "old-participant"))), [])
            connection.set_authorizer(None)

    def test_interrupted_ddl_rolls_back_the_whole_registered_suffix(self):
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as connection:
            native_schema12(connection)
            before = schema.schema_object_digest(connection)
            connection.execute("BEGIN EXCLUSIVE")
            apply_ddl13(connection)
            connection.execute("ROLLBACK")
            self.assertEqual(schema.schema_object_digest(connection), before)
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 12)
            self.assertIsNone(connection.execute("SELECT 1 FROM schema_migration WHERE version=13").fetchone())
            self.assertIsNone(connection.execute("SELECT 1 FROM sqlite_master WHERE name='mission_organization_revision'").fetchone())

    def test_historical_schema_selection_preserves_each_authenticated_boundary(self):
        physical = schema.SchemaContractVerification(
            schema_version=13, migration_digest="c" * 64, schema_object_digest="d" * 64,
            connection_profile=schema.ConnectionProfile(True, "wal", 2, 0, schema.ACTIVE_BUSY_RETRY_POLICY, False))
        original_scientific = schema.registered_schema_contract(12)
        original_native = profile.declared_physical_contract(12)
        witness = {"contract_version": 1, "source_project_commit": 100, "source_schema_contract": original_scientific,
                   "target_schema_contract": original_native}
        transition = {"source_project_commit": 300, "source_schema_contract": original_native,
                      "target_schema_contract": profile.contract_value(physical)}
        with patch.object(profile, "_authenticated_witness", return_value=witness), \
             patch.object(profile, "_schema13_transition", return_value=transition):
            self.assertEqual(profile.contract_value(profile.schema_at_cut(None, 100, physical)), original_scientific)
            self.assertEqual(profile.contract_value(profile.schema_at_cut(None, 101, physical)), original_native)
            self.assertEqual(profile.contract_value(profile.schema_at_cut(None, 300, physical)), original_native)
            self.assertIs(profile.schema_at_cut(None, 301, physical), physical)

    def test_later_schema_cannot_rewrite_the_original_introduction_contract(self):
        physical = schema.SchemaContractVerification(
            schema_version=13, migration_digest="c" * 64, schema_object_digest="d" * 64,
            connection_profile=schema.ConnectionProfile(True, "wal", 2, 0, schema.ACTIVE_BUSY_RETRY_POLICY, False))
        original = profile.declared_physical_contract(12)
        transition = {"source_project_commit": 300, "source_schema_contract": original,
                      "target_schema_contract": profile.contract_value(physical)}
        with patch.object(profile, "_schema13_transition", return_value=transition):
            profile._verify_introduction_schema_lineage(None,
                {"contract_version": 1, "source_project_commit": 100, "target_schema_contract": original}, physical)
            with self.assertRaises(store.WorkspaceIntegrityError):
                profile._verify_introduction_schema_lineage(None,
                    {"contract_version": 1, "source_project_commit": 100, "target_schema_contract": profile.contract_value(physical)}, physical)
            with self.assertRaises(store.WorkspaceIntegrityError):
                profile._verify_introduction_schema_lineage(None,
                    {"contract_version": 1, "source_project_commit": 300, "target_schema_contract": original}, physical)

    def test_schema_transition_proof_is_reused_only_in_the_owning_read_snapshot(self):
        physical = schema.SchemaContractVerification(
            schema_version=13, migration_digest="c" * 64, schema_object_digest="d" * 64,
            connection_profile=schema.ConnectionProfile(True, "wal", 2, 0, schema.ACTIVE_BUSY_RETRY_POLICY, False))
        transition = {"source_project_commit": 300,
                      "source_schema_contract": profile.declared_physical_contract(12),
                      "target_schema_contract": profile.contract_value(physical)}
        proofs = SimpleNamespace(schema_transition=None)
        with patch.object(profile, "_direct_read_proofs", return_value=proofs), \
             patch.object(store, "_validated_schema_v13_root_transition", return_value=transition) as validate:
            self.assertIs(profile._schema13_transition(None, physical), transition)
            self.assertIs(profile._schema13_transition(None, physical), transition)
            validate.assert_called_once()
        with patch.object(profile, "_direct_read_proofs", return_value=None), \
             patch.object(store, "_validated_schema_v13_root_transition", return_value=transition) as validate:
            profile._schema13_transition(None, physical)
            profile._schema13_transition(None, physical)
            self.assertEqual(validate.call_count, 2)


if __name__ == "__main__":
    unittest.main()
