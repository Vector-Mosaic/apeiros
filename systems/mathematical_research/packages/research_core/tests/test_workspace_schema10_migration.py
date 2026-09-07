from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for candidate in (PACKAGE_ROOT, TEST_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from research_core.migration_executor import MigrationExecutionError, execute_offline_migration  # noqa: E402
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_recovery import (  # noqa: E402
    RecoveryLifecycle,
    prepare_offline_migration,
    rebackup_verified_offline_migration,
    verify_portable_backup_set,
)
from research_core.workspace_schema import (  # noqa: E402
    APPLICATION_VERSION,
    WorkspaceSchemaError,
    _connect_workspace,
    _iter_statements,
    canonical_payload,
    is_current_store_generation,
    is_direct_mission_generation,
    load_migrations,
    verify_schema,
    verify_schema_contract,
)
from research_core.workspace_store import (  # noqa: E402
    WorkspaceStore,
    _verified_live_canonical_authority,
    _workspace_root_digest_for_connection,
)
import test_workspace_recovery as recovery_fixture  # noqa: E402

REPO_ROOT = recovery_fixture.REPO_ROOT


def initialize_schema9_fixture(paths, *, project_id, canonical_snapshot, actor, **kwargs):
    """Build the frozen registered schema9 genesis, then use real Store writes."""

    paths.root.mkdir(parents=True)
    paths = WorkspacePaths.from_root(paths.root)
    for directory in (paths.cas_sha256, paths.staging, paths.backups, paths.recovery):
        directory.mkdir(parents=True, exist_ok=True)
    authority = canonical_payload(_verified_live_canonical_authority(canonical_snapshot))
    now = "2026-09-07T00:00:00Z"
    connection = _connect_workspace(paths.database)
    try:
        connection.execute("PRAGMA foreign_keys=OFF")
        for migration in load_migrations()[:9]:
            for statement in _iter_statements(migration.sql):
                connection.execute(statement)
            connection.execute(
                "INSERT INTO schema_migration(version,name,digest_sha256,applied_at) "
                "VALUES(?,?,?,?)",
                (migration.version, migration.name, migration.digest_sha256, now),
            )
        connection.execute("PRAGMA user_version=9")
        connection.execute("PRAGMA foreign_keys=ON")
        root = _workspace_root_digest_for_connection(
            connection, project_id=project_id,
            canonical_authority_digest=authority.sha256,
            root_digest_version=5, operating_mode="mission_runtime",
        )
        connection.execute(
            "INSERT INTO workspace_metadata(singleton,project_id,application_version,"
            "schema_version,root_identity,lifecycle,canonical_authority_json,"
            "canonical_authority_digest,current_writer_epoch,current_project_commit,"
            "current_root_digest,transition_head_digest,created_at,updated_at,"
            "operating_mode,root_digest_version) "
            "VALUES(1,?,?,9,?,'offline',?,?,NULL,0,?,NULL,?,?,'mission_runtime',5)",
            (project_id, APPLICATION_VERSION, paths.root_identity, authority.text,
             authority.sha256, root, now, now),
        )
        connection.execute(
            "INSERT INTO project_commit(commit_no,project_id,root_digest,"
            "canonical_authority_digest,transition_head_digest,command_id,"
            "created_by,created_at) VALUES(0,?,?,?,NULL,NULL,?,?)",
            (project_id, root, authority.sha256, actor, now),
        )
        verify_schema(connection, schema_version=9)
    finally:
        connection.close()
    return WorkspaceStore.open(paths, expected_project_id=project_id)


class Schema10ContractTests(unittest.TestCase):
    def test_contract_validation_has_no_sqlite_or_foreign_key_scan(self):
        with tempfile.TemporaryDirectory(prefix="rh-schema10-contract-") as temporary:
            connection = _connect_workspace(Path(temporary) / "workspace.sqlite3")
            self.addCleanup(connection.close)
            connection.execute("PRAGMA foreign_keys=OFF")
            for migration in load_migrations():
                for statement in _iter_statements(migration.sql):
                    connection.execute(statement)
                connection.execute(
                    "INSERT INTO schema_migration VALUES(?,?,?,?)",
                    (migration.version, migration.name, migration.digest_sha256, "fixture"),
                )
            connection.execute("PRAGMA user_version=10")
            connection.execute("PRAGMA foreign_keys=ON")
            traced = []
            connection.set_trace_callback(traced.append)
            contract = verify_schema_contract(connection)
            self.assertEqual(contract.schema_version, 10)
            self.assertFalse(any("integrity_check" in q or "foreign_key_check" in q for q in traced))
            for table, index in (
                ("transition_journal", "transition_journal_project_commit"),
                ("command_result", "command_result_project_commit"),
            ):
                plan = tuple(connection.execute(
                    f"EXPLAIN QUERY PLAN SELECT * FROM {table} WHERE project_commit_no=?", (1,),
                ))
                self.assertTrue(any(index in str(row[3]) for row in plan), plan)
            for sql, parameters, index in (
                (
                    "SELECT project_commit_no FROM transition_journal "
                    "WHERE command_kind='commit_raw_capture' AND "
                    "json_extract(auxiliary_writes_json, '$[#-1].primary_key.capture_id')=?",
                    ("capture.fixture",), "transition_journal_capture_id",
                ),
                (
                    "SELECT * FROM transition_journal WHERE command_kind=? AND "
                    "json_extract(authorization_json, '$.target_canonical_authority_digest')=? "
                    "ORDER BY sequence_no",
                    ("rebind", "a" * 64), "transition_journal_canonical_target",
                ),
                (
                    "SELECT * FROM continuation_checkpoint WHERE mission_id=? "
                    "AND project_commit_no<? ORDER BY project_commit_no DESC, "
                    "checkpoint_id DESC LIMIT 1",
                    ("mission.fixture", 5), "continuation_checkpoint_mission_commit",
                ),
            ):
                plan = tuple(connection.execute("EXPLAIN QUERY PLAN " + sql, parameters))
                self.assertTrue(any(index in str(row[3]) for row in plan), plan)
            traced.clear()
            self.assertEqual(verify_schema(connection).integrity_check, "ok")
            self.assertTrue(any("integrity_check" in q for q in traced))
            self.assertTrue(any("foreign_key_check" in q for q in traced))
            connection.execute("CREATE TEMP TABLE shadow(value)")
            with self.assertRaisesRegex(WorkspaceSchemaError, "temporary"):
                verify_schema_contract(connection)
            connection.execute("DROP TABLE temp.shadow")
            connection.execute("ATTACH DATABASE ':memory:' AS unexpected")
            with self.assertRaisesRegex(WorkspaceSchemaError, "attached"):
                verify_schema_contract(connection)
            connection.close()

    def test_generation_selection_is_exact(self):
        self.assertTrue(is_current_store_generation(10, 6, "mission_runtime"))
        self.assertFalse(is_current_store_generation(9, 5, "mission_runtime"))
        self.assertTrue(is_direct_mission_generation(9, 5, "mission_runtime"))
        for pair in ((9, 6), (10, 5), (8, 4), (11, 6)):
            self.assertFalse(is_direct_mission_generation(*pair, "mission_runtime"))


class Schema10MigrationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = recovery_fixture.WorkspaceRecoveryTests(methodName="runTest")
        self.addCleanup(self.fixture.doCleanups)
        with patch.object(
            WorkspaceStore, "initialize_direct_mission_workspace",
            side_effect=initialize_schema9_fixture,
        ):
            self.fixture.setUp()

    @staticmethod
    def _rows(database):
        connection = sqlite3.connect(database)
        try:
            tables = [row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )]
            rows = {}
            for table in tables:
                if table in {"workspace_metadata", "schema_migration"}:
                    continue
                # Compare every pre-schema10 field exactly. The new optional
                # journal projection must remain NULL for all historical rows.
                columns = [row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')
                           if row[1] != "changed_head_rows_json"]
                selected = ", ".join(f'"{column}"' for column in columns)
                rows[table] = tuple(connection.execute(f'SELECT {selected} FROM "{table}" ORDER BY rowid'))
            return rows
        finally:
            connection.close()

    def test_schema9_backup_migration_rebackup_and_portable_verification(self):
        fixture = self.fixture
        source = fixture.create_backup("schema9-source")
        source_hash = hashlib.sha256(source.path.joinpath("workspace.sqlite3").read_bytes()).hexdigest()
        portable9 = verify_portable_backup_set(source.path)
        self.assertTrue(portable9.semantic_verification_passed)
        self.assertEqual(source.manifest.store.schema_version, 9)
        before = self._rows(fixture.paths.database)
        plan = prepare_offline_migration(
            backup=source, target_schema_version=10, lifecycle=RecoveryLifecycle.QUIESCED,
        )
        result = execute_offline_migration(
            plan=plan, backup=source, migration_id="schema10-migration", actor="test.schema10",
        )
        self.assertEqual(result.target_schema_version, 10)
        migrated = rebackup_verified_offline_migration(
            source_backup=source, migration_result=result, backup_id="schema10-rebackup",
            authority_repo_root=REPO_ROOT,
        )
        self.assertEqual(migrated.manifest.store.schema_version, 10)
        self.assertEqual(migrated.manifest.store.root_digest_version, 6)
        self.assertEqual(migrated.manifest.store.project_commit_id, source.manifest.store.project_commit_id + 1)
        self.assertEqual(migrated.manifest.canonical, source.manifest.canonical)
        self.assertEqual(migrated.manifest.evidence_inventory, source.manifest.evidence_inventory)
        portable10 = verify_portable_backup_set(migrated.path)
        self.assertTrue(portable10.semantic_verification_passed)
        self.assertEqual(portable10.project_root_digest, migrated.manifest.store.project_root_digest)
        after = self._rows(migrated.path / "workspace.sqlite3")
        with closing(sqlite3.connect(migrated.path / "workspace.sqlite3")) as connection:
            projections = tuple(connection.execute(
                "SELECT changed_head_rows_json FROM transition_journal ORDER BY sequence_no"
            ))
        self.assertEqual(projections[:-1], ((None,),) * len(before["transition_journal"]))
        self.assertEqual(projections[-1], ("[]",))
        appended = {"writer_epoch", "project_commit", "transition_journal", "command_result",
                    "migration_execution", "workspace_root_contract_transition"}
        for table, rows in before.items():
            if table in appended:
                self.assertEqual(after[table][:len(rows)], rows, table)
                self.assertEqual(len(after[table]), len(rows) + 1, table)
            else:
                self.assertEqual(after[table], rows, table)
        self.assertEqual(self._rows(fixture.paths.database), before)
        self.assertEqual(hashlib.sha256(source.path.joinpath("workspace.sqlite3").read_bytes()).hexdigest(), source_hash)

    def test_schema10_transition_failure_rolls_back_ddl_and_history(self):
        fixture = self.fixture
        source = fixture.create_backup("schema9-rollback-source")
        plan = prepare_offline_migration(
            backup=source, target_schema_version=10, lifecycle=RecoveryLifecycle.QUIESCED,
        )
        before = self._rows(fixture.paths.database)
        for fault_point in ("after_migration_statement", "after_schema_v10_journal"):
            with self.subTest(fault_point=fault_point):
                def fail(point, details):
                    if point == fault_point:
                        raise RuntimeError("injected schema10 migration fault")

                with self.assertRaises(MigrationExecutionError) as captured:
                    execute_offline_migration(
                        plan=plan, backup=source,
                        migration_id="rollback-" + fault_point.replace("_", "-"),
                        actor="test.schema10", fault_hook=fail,
                    )
                self.assertEqual(captured.exception.code, "migration_execution_failed")
                artifact = captured.exception.artifact
                self.assertIsNotNone(artifact)
                outcome = json.loads((artifact / "attempt-0001.outcome.json").read_text())
                self.assertTrue(outcome["rollback_exact"])
                self.assertEqual(outcome["pre_logical_sha256"], outcome["post_logical_sha256"])
                self.assertEqual(outcome["schema_version"], 9)
                self.assertEqual(self._rows(artifact / "workspace.sqlite3"), before)


if __name__ == "__main__":
    unittest.main()
