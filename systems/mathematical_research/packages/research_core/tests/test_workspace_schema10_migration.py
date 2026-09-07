from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
for candidate in (PACKAGE_ROOT, TEST_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from research_core.migration_executor import MigrationExecutionError, execute_offline_migration  # noqa: E402
from research_core.evidence_store import (  # noqa: E402
    EvidenceItemRevision,
    prepare_evidence_security_disposition,
)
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
    WorkspaceIntegrityError,
    WorkspaceStore,
    _current_a2_scope_holds,
    _current_dependency_lookup,
    _current_mission_continuity,
    _closure_security_records,
    _validated_commit_envelope,
    _verify_current_dependency_projection_full,
    _verified_live_canonical_authority,
    _workspace_root_digest_for_connection,
)
from research_core import workspace_store as store_module  # noqa: E402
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
                # journal projections must remain NULL for all historical rows.
                columns = [row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')
                           if row[1] not in {
                               "changed_head_rows_json",
                               "current_dependency_root_digest",
                               "current_dependency_entry_count",
                           }]
                selected = ", ".join(f'"{column}"' for column in columns)
                rows[table] = tuple(connection.execute(f'SELECT {selected} FROM "{table}" ORDER BY rowid'))
            return rows
        finally:
            connection.close()

    def _seed_legacy_current_dependencies(self, *, a2_scope_count=1):
        """Add valid root5-only A2/security state and rebind its current root."""

        fixture = self.fixture
        blob_record = replace(
            fixture.cas.ingest_bytes(
                b"legacy disposed payload",
                original_name="legacy-disposed.bin",
                media_type="application/octet-stream",
            ).record,
            availability_state="verified_available",
        )
        blob_sha256 = blob_record.sha256
        evidence = EvidenceItemRevision(
            evidence_id="evidence.legacy.security",
            revision=1,
            subtype="security_disposition",
            subject={"scope": "legacy migration fixture"},
            exact_scope="one exact unavailable legacy revision",
            rigor="diagnostic",
            limitations=("security disposition only",),
            non_inferences=("does not establish RH",),
            security_classification="restricted",
            retention="security-policy",
            blob_roles=(("primary", blob_sha256),),
            availability_state="unavailable",
        )
        disposition = prepare_evidence_security_disposition(
            evidence=evidence,
            authorization={
                "authorization_kind": "migration_fixture",
                "authorized_by": "owner",
                "scope": {
                    "evidence_id": evidence.evidence_id,
                    "revision": evidence.revision,
                },
            },
            reason="Exact legacy disposition.",
            blob_sha256s=(blob_sha256,),
            directive_id="directive.legacy.security",
            tombstone_id="tombstone.legacy.security",
        )
        scope_ids = tuple(
            f"scope.legacy.{number:04d}" for number in range(a2_scope_count)
        )
        with closing(sqlite3.connect(fixture.paths.database)) as connection:
            connection.row_factory = sqlite3.Row
            metadata = connection.execute(
                "SELECT * FROM workspace_metadata WHERE singleton = 1"
            ).fetchone()
            assert metadata is not None
            connection.execute(
                "INSERT INTO alert_event VALUES "
                "('alert.legacy.a2', 'A2', ?, 1, 'fixture')",
                (canonical_payload({"summary": "legacy A2"}).text,),
            )
            connection.execute(
                "INSERT INTO hold VALUES "
                "('hold.legacy.a2', 'alert.legacy.a2', ?, 'open', 'fixture')",
                (canonical_payload(scope_ids).text,),
            )
            connection.execute(
                "INSERT INTO blob(sha256, byte_length, media_type, encoding, "
                "integrity_state, availability_state, logical_cas_path, "
                "first_verified_at, last_verified_at, quarantine_state, "
                "quarantine_reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    blob_record.sha256,
                    blob_record.length,
                    blob_record.media_type,
                    blob_record.encoding,
                    blob_record.integrity_state,
                    blob_record.availability_state,
                    blob_record.logical_path,
                    blob_record.first_verified_at,
                    blob_record.last_verified_at,
                    blob_record.quarantine_state,
                    blob_record.quarantine_reason,
                ),
            )
            evidence_payload = evidence.to_payload()
            connection.execute(
                "INSERT INTO evidence_item_revision("
                "evidence_id, revision, subtype, subject_json, exact_scope_json, "
                "rigor, limitations_json, non_inferences_json, security_json, "
                "retention_json, availability_state, canonical_effect, "
                "payload_digest, created_at) VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'none', ?, 'fixture')",
                (
                    evidence.evidence_id,
                    evidence.revision,
                    evidence.subtype,
                    canonical_payload(evidence.subject).text,
                    canonical_payload({"scope": evidence.exact_scope}).text,
                    evidence.rigor,
                    canonical_payload(list(evidence.limitations)).text,
                    canonical_payload(list(evidence.non_inferences)).text,
                    canonical_payload(
                        {"classification": evidence.security_classification}
                    ).text,
                    canonical_payload({"policy": evidence.retention}).text,
                    evidence.availability_state,
                    canonical_payload(evidence_payload).sha256,
                ),
            )
            connection.execute(
                "INSERT INTO evidence_blob VALUES (?, ?, 0, 'primary', ?)",
                (evidence.evidence_id, evidence.revision, blob_sha256),
            )
            current_commit = int(metadata["current_project_commit"])
            evidence_digest = canonical_payload(evidence_payload).sha256
            connection.execute(
                "INSERT INTO evidence_item_head VALUES (?, ?, ?, ?)",
                (
                    evidence.evidence_id,
                    evidence.revision,
                    evidence_digest,
                    current_commit,
                ),
            )
            directive = disposition.directive
            tombstone = disposition.tombstone
            connection.execute(
                "INSERT INTO deletion_directive VALUES "
                "(?, ?, ?, 'active', 'fixture')",
                (
                    directive.directive_id,
                    canonical_payload(
                        {
                            "authorization_sha256": (
                                disposition.authorization_sha256
                            )
                        }
                    ).text,
                    canonical_payload(
                        {
                            "reason": directive.reason,
                            "blob_sha256s": list(directive.blob_sha256s),
                            "evidence_references": [
                                list(item)
                                for item in directive.evidence_references
                            ],
                        }
                    ).text,
                ),
            )
            connection.execute(
                "INSERT INTO evidence_tombstone VALUES "
                "(?, ?, ?, ?, ?, 'fixture')",
                (
                    tombstone.tombstone_id,
                    tombstone.evidence_id,
                    tombstone.evidence_revision,
                    tombstone.directive_id,
                    canonical_payload(
                        {"reason_sha256": tombstone.reason_sha256}
                    ).text,
                ),
            )

            # This fixture represents legacy rows emitted by the last root5
            # command.  Bind every added row to that already authoritative
            # transition so migration exercises a valid, recoverable source
            # rather than laundering unjournaled bytes.
            added_rows = (
                (store_module.AuxiliaryTable.ALERT_EVENT, {"alert_id": "alert.legacy.a2"}),
                (store_module.AuxiliaryTable.HOLD, {"hold_id": "hold.legacy.a2"}),
                (store_module.AuxiliaryTable.BLOB, {"sha256": blob_sha256}),
                (
                    store_module.AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                    {"evidence_id": evidence.evidence_id, "revision": evidence.revision},
                ),
                (
                    store_module.AuxiliaryTable.EVIDENCE_BLOB,
                    {
                        "evidence_id": evidence.evidence_id,
                        "evidence_revision": evidence.revision,
                        "ordinal": 0,
                    },
                ),
                (
                    store_module.AuxiliaryTable.DELETION_DIRECTIVE,
                    {"directive_id": directive.directive_id},
                ),
                (
                    store_module.AuxiliaryTable.EVIDENCE_TOMBSTONE,
                    {"tombstone_id": tombstone.tombstone_id},
                ),
            )
            journal_row = connection.execute(
                "SELECT * FROM transition_journal WHERE project_commit_no = ?",
                (current_commit,),
            ).fetchone()
            assert journal_row is not None
            auxiliary_writes = list(json.loads(str(journal_row["auxiliary_writes_json"])))
            for table, primary_key in added_rows:
                spec = store_module._ROOT5_AUXILIARY_SPECS[table]
                predicate = " AND ".join(f"{column} = ?" for column in spec.primary_key)
                row = connection.execute(
                    f"SELECT * FROM {table.value} WHERE {predicate}",
                    tuple(primary_key[column] for column in spec.primary_key),
                ).fetchone()
                assert row is not None
                auxiliary_writes.append(
                    {
                        "table": table.value,
                        "primary_key": primary_key,
                        "row_digest": store_module._row_digest(
                            table.value,
                            {column: row[column] for column in spec.columns},
                        ),
                    }
                )
            auxiliary_payload = canonical_payload(auxiliary_writes)
            evidence_head_advances = list(
                json.loads(str(journal_row["evidence_head_advances_json"]))
            )
            evidence_head_advances.append(
                {
                    "evidence_id": evidence.evidence_id,
                    "expected_revision": None,
                    "expected_payload_digest": None,
                    "target_revision": evidence.revision,
                    "target_payload_digest": evidence_digest,
                }
            )
            evidence_head_payload = canonical_payload(evidence_head_advances)
            authorization_digest = canonical_payload(
                json.loads(str(journal_row["authorization_json"]))
            ).sha256
            transition_body = {
                "sequence_no": int(journal_row["sequence_no"]),
                "project_id": str(journal_row["project_id"]),
                "project_commit_no": int(journal_row["project_commit_no"]),
                "command_id": str(journal_row["command_id"]),
                "command_kind": str(journal_row["command_kind"]),
                "request_digest": str(journal_row["request_digest"]),
                "actor": str(journal_row["actor"]),
                "writer_epoch": int(journal_row["writer_epoch"]),
                "changed_heads": json.loads(str(journal_row["changed_heads_json"])),
                "auxiliary_writes_digest": auxiliary_payload.sha256,
                "evidence_head_advances_digest": evidence_head_payload.sha256,
                "authorization_digest": authorization_digest,
                "canonical_effect": str(journal_row["canonical_effect"]),
                "predecessor_digest": journal_row["predecessor_digest"],
                "created_at": str(journal_row["created_at"]),
            }
            transition_digest = hashlib.sha256(
                store_module.canonical_json_bytes(transition_body)
            ).hexdigest()
            connection.execute(
                "UPDATE transition_journal SET auxiliary_writes_json = ?, "
                "auxiliary_writes_digest = ?, evidence_head_advances_json = ?, "
                "evidence_head_advances_digest = ?, digest_sha256 = ? "
                "WHERE project_commit_no = ?",
                (
                    auxiliary_payload.text,
                    auxiliary_payload.sha256,
                    evidence_head_payload.text,
                    evidence_head_payload.sha256,
                    transition_digest,
                    current_commit,
                ),
            )

            root_digest = _workspace_root_digest_for_connection(
                connection,
                project_id=fixture.project_id,
                canonical_authority_digest=fixture.authority_digest,
                root_digest_version=5,
                operating_mode="mission_runtime",
            )
            result_row = connection.execute(
                "SELECT result_json FROM command_result "
                "WHERE project_commit_no = ?",
                (current_commit,),
            ).fetchone()
            assert result_row is not None
            result = json.loads(str(result_row["result_json"]))
            result["root_digest"] = root_digest
            result["transition_digest"] = transition_digest
            result["auxiliary_writes_digest"] = auxiliary_payload.sha256
            result["auxiliary_write_count"] = len(auxiliary_writes)
            result["evidence_head_advances_digest"] = (
                evidence_head_payload.sha256
            )
            result_payload = canonical_payload(result)
            connection.execute(
                "UPDATE command_result SET result_json = ?, result_digest = ? "
                "WHERE project_commit_no = ?",
                (result_payload.text, result_payload.sha256, current_commit),
            )
            connection.execute(
                "UPDATE project_commit SET root_digest = ?, "
                "transition_head_digest = ? WHERE commit_no = ?",
                (root_digest, transition_digest, current_commit),
            )
            connection.execute(
                "UPDATE workspace_metadata SET current_root_digest = ?, "
                "transition_head_digest = ? "
                "WHERE singleton = 1",
                (root_digest, transition_digest),
            )
            connection.commit()
        WorkspaceStore.open(
            fixture.paths,
            expected_project_id=fixture.project_id,
        ).verify_integrity()
        return scope_ids, evidence, blob_sha256, disposition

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

    def test_schema9_current_dependencies_migrate_to_authenticated_projection(self):
        fixture = self.fixture
        scope_ids, evidence, blob_sha256, disposition = (
            self._seed_legacy_current_dependencies(a2_scope_count=129)
        )
        source = fixture.create_backup("schema9-projection-source")
        plan = prepare_offline_migration(
            backup=source,
            target_schema_version=10,
            lifecycle=RecoveryLifecycle.QUIESCED,
        )
        result = execute_offline_migration(
            plan=plan,
            backup=source,
            migration_id="schema10-projection-migration",
            actor="test.schema10",
        )
        with closing(sqlite3.connect(result.database)) as connection:
            connection.row_factory = sqlite3.Row
            metadata = connection.execute(
                "SELECT * FROM workspace_metadata WHERE singleton = 1"
            ).fetchone()
            assert metadata is not None
            current_commit = int(metadata["current_project_commit"])
            current_journal = _validated_commit_envelope(
                connection,
                project_id=fixture.project_id,
                commit_no=current_commit,
            )
            _verify_current_dependency_projection_full(
                connection,
                project_id=fixture.project_id,
                current_project_commit=current_commit,
                current_journal=current_journal,
            )
            projection = connection.execute(
                "SELECT root_scope_key, root_digest, entry_count "
                "FROM current_dependency_projection WHERE singleton = 1"
            ).fetchone()
            assert projection is not None
            self.assertEqual(
                int(projection["entry_count"]),
                len(scope_ids) + 4,
            )
            root_node = connection.execute(
                "SELECT height FROM current_dependency_node WHERE scope_key = ?",
                (projection["root_scope_key"],),
            ).fetchone()
            assert root_node is not None
            self.assertLessEqual(
                int(root_node["height"]),
                2 * int(projection["entry_count"]).bit_length(),
            )

            with patch.object(
                store_module,
                "_derive_current_dependency_entries",
                side_effect=AssertionError("routine lookup ran the full rederivation"),
            ):
                selected_holds = _current_a2_scope_holds(
                    connection,
                    project_id=fixture.project_id,
                    scope_id=scope_ids[-1],
                )
                absent = _current_dependency_lookup(
                    connection,
                    project_id=fixture.project_id,
                    family="a2_scope",
                    scope={"scope_id": "scope.absent"},
                )
                directives, tombstones = _closure_security_records(
                    connection,
                    project_id=fixture.project_id,
                    root_digest_version=6,
                    blob_sha256s=(blob_sha256,),
                    evidence_references=((evidence.evidence_id, evidence.revision),),
                    journal_index=None,
                    auxiliary_specs=store_module._ROOT6_AUXILIARY_SPECS,
                )
                continuity = _current_mission_continuity(
                    connection,
                    project_id=fixture.project_id,
                    mission_id=fixture.mission_id,
                )
            self.assertEqual(
                tuple(item["hold_id"] for item in selected_holds),
                ("hold.legacy.a2",),
            )
            self.assertIsNone(absent)
            self.assertEqual(
                tuple(item.directive_id for item in directives),
                (disposition.directive.directive_id,),
            )
            self.assertEqual(
                tuple(item.tombstone_id for item in tombstones),
                (disposition.tombstone.tombstone_id,),
            )
            self.assertIsNotNone(continuity)

            node_selects = []
            connection.set_trace_callback(node_selects.append)
            _current_dependency_lookup(
                connection,
                project_id=fixture.project_id,
                family="a2_scope",
                scope={"scope_id": "scope.absent.again"},
            )
            connection.set_trace_callback(None)
            proof_reads = [
                statement
                for statement in node_selects
                if "FROM current_dependency_node" in statement
            ]
            self.assertTrue(proof_reads)
            self.assertTrue(
                all("WHERE scope_key =" in statement for statement in proof_reads),
                proof_reads,
            )

    def test_full_projection_audit_rejects_missing_extra_altered_and_wrong_state(self):
        fixture = self.fixture
        scope_ids, _evidence, _blob_sha256, _disposition = (
            self._seed_legacy_current_dependencies(a2_scope_count=3)
        )
        source = fixture.create_backup("schema9-projection-tamper-source")
        plan = prepare_offline_migration(
            backup=source,
            target_schema_version=10,
            lifecycle=RecoveryLifecycle.QUIESCED,
        )
        result = execute_offline_migration(
            plan=plan,
            backup=source,
            migration_id="schema10-projection-tamper",
            actor="test.schema10",
        )
        tamper_database = fixture.root / "projection-tamper.sqlite3"
        shutil.copyfile(result.database, tamper_database)
        with closing(sqlite3.connect(tamper_database)) as connection:
            connection.row_factory = sqlite3.Row
            metadata = connection.execute(
                "SELECT * FROM workspace_metadata WHERE singleton = 1"
            ).fetchone()
            assert metadata is not None
            current_commit = int(metadata["current_project_commit"])
            current_journal = _validated_commit_envelope(
                connection,
                project_id=fixture.project_id,
                commit_no=current_commit,
            )

            def verify():
                _verify_current_dependency_projection_full(
                    connection,
                    project_id=fixture.project_id,
                    current_project_commit=current_commit,
                    current_journal=current_journal,
                )

            rows = tuple(
                connection.execute(
                    "SELECT scope_key, family FROM current_dependency_node "
                    "ORDER BY scope_key"
                )
            )
            selected_key = next(
                str(row["scope_key"])
                for row in rows
                if str(row["family"]) == "a2_scope"
            )
            scenarios = (
                (
                    "missing",
                    "DELETE FROM current_dependency_node WHERE scope_key = ?",
                    (selected_key,),
                ),
                (
                    "altered",
                    "UPDATE current_dependency_node SET state_json = '{}' "
                    "WHERE scope_key = ?",
                    (selected_key,),
                ),
                (
                    "wrongly-resolved",
                    "UPDATE hold SET lifecycle = 'resolved' WHERE hold_id = ?",
                    ("hold.legacy.a2",),
                ),
            )
            for name, sql, parameters in scenarios:
                with self.subTest(corruption=name):
                    connection.execute("SAVEPOINT projection_tamper")
                    connection.execute(sql, parameters)
                    with self.assertRaises(WorkspaceIntegrityError):
                        verify()
                    connection.execute("ROLLBACK TO projection_tamper")
                    connection.execute("RELEASE projection_tamper")

            connection.execute("SAVEPOINT projection_extra")
            extra = store_module._new_current_dependency_node(
                fixture.project_id,
                "a2_scope",
                {"scope_id": "scope.extra"},
                {"holds": []},
            )
            connection.execute(
                "INSERT INTO current_dependency_node("
                "scope_key, family, scope_json, state_json, state_digest, "
                "left_scope_key, left_digest, left_height, right_scope_key, "
                "right_digest, right_height, height, subtree_digest) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                tuple(
                    getattr(extra, column)
                    for column in (
                        "scope_key",
                        "family",
                        "scope_json",
                        "state_json",
                        "state_digest",
                        "left_scope_key",
                        "left_digest",
                        "left_height",
                        "right_scope_key",
                        "right_digest",
                        "right_height",
                        "height",
                        "subtree_digest",
                    )
                ),
            )
            with self.assertRaisesRegex(
                WorkspaceIntegrityError,
                "missing or extra nodes",
            ):
                verify()
            connection.execute("ROLLBACK TO projection_extra")
            connection.execute("RELEASE projection_extra")

            # A duplicate current security disposition is invalid even when
            # its individual row shape and foreign keys are otherwise exact.
            connection.execute("SAVEPOINT projection_duplicate")
            connection.execute(
                "INSERT INTO evidence_tombstone "
                "SELECT 'tombstone.legacy.duplicate', evidence_id, "
                "evidence_revision, directive_id, reason_json, created_at "
                "FROM evidence_tombstone "
                "WHERE tombstone_id = 'tombstone.legacy.security'"
            )
            with self.assertRaisesRegex(
                WorkspaceIntegrityError,
                "not one exact current projection",
            ):
                verify()
            connection.execute("ROLLBACK TO projection_duplicate")
            connection.execute("RELEASE projection_duplicate")
            self.assertEqual(len(scope_ids), 3)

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
