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
from research_core.mission_executive import (  # noqa: E402
    OwnerRevisionRef,
    prepare_direct_continuation_checkpoint,
    prepare_direct_executive_epoch_checkpointed_event,
)
from research_core.mission_interface import MissionInterface  # noqa: E402
from research_core.mission_evidence import (  # noqa: E402
    CaptureScope,
    RawCaptureArtifactInput,
    commit_capture_scope_annotation,
    commit_evidence_meaning,
    commit_raw_capture,
    prepare_capture_scope_annotation,
    prepare_evidence_meaning,
    prepare_raw_capture,
    read_evidence_meaning,
)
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
    def test_migrations_0001_through_0009_remain_byte_frozen(self):
        expected = {
            1: "cf4f855aefb956c49b136d80d51ff4ad5b9bae1cf7a4eae04b36dfc4ab18a4b7",
            2: "1d01f35fb0e7d4ea19ed4e9a8d06fa3cd17ee2d42496c70838e20658c5995558",
            3: "24b59b9e82076b50ef8950ea2ce31de46e8de0403b4f991d3ac08ccbc26ab572",
            4: "82b0a3d64e004ffc8797926fd8604eb3587973bf9141f8ca31433f53f5a29c69",
            5: "dcc911051f148645eb533314065e1f0b25ca0323aa5300538a069a08e8cd7a13",
            6: "1986e197826a1fc0b6dfa6ab03d0d6ae0221ff13290519e47fd2361f3b3a9767",
            7: "6083884cf5ed700400dade29c1c932945af4084932b52116ac394b21b21d5b77",
            8: "2246d7420b65c413b9a804faa33bc1e9073e05732dee1ec92af93c3885882c96",
            9: "cd2b34758f9c4b45f4a49956af6fecb6998175e4301f5d57542a4ede06ed09de",
        }
        self.assertEqual(
            {item.version: item.digest_sha256 for item in load_migrations()[:9]},
            expected,
        )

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
                               "capture_coverage_root_digest",
                               "capture_coverage_entry_count",
                               "project_commit_no" if table == "evidence_item_revision" else "",
                           }]
                selected = ", ".join(f'"{column}"' for column in columns)
                rows[table] = tuple(connection.execute(f'SELECT {selected} FROM "{table}" ORDER BY rowid'))
            return rows
        finally:
            connection.close()

    def _advance_strategy_revision(
        self,
        store: WorkspaceStore,
        *,
        command_id: str,
        marker: str,
    ):
        metadata = store.read_metadata()
        lease = store.claim_writer(
            owner=f"test.schema10.{marker}",
            creation_basis=f"advance Strategy for {marker}",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=self.fixture.authority_digest,
        )
        head = store.get_head(
            store_module.TypedWorkspaceId(
                store_module.IdentityKind.STRATEGY,
                "strategy.recovery",
            )
        )
        assert head is not None
        payload = json.loads(store_module.canonical_json_bytes(head.payload))
        payload["integrated_comparison"] = (
            str(payload["integrated_comparison"]) + f" [{marker}]"
        )
        try:
            store.commit_strategy_revision(
                executive_epoch_id=self.fixture.epoch_id,
                mission_id=self.fixture.mission_id,
                strategy_id="strategy.recovery",
                payload=payload,
                expected_head_revision=head.reference.revision,
                expected_head_payload_digest=head.payload_digest,
                dependency_heads=None,
                lease=lease,
                command_id=command_id,
                actor=f"test.schema10.{marker}",
                expected_canonical_authority_digest=self.fixture.authority_digest,
            )
            return store.get_head(
                store_module.TypedWorkspaceId(
                    store_module.IdentityKind.STRATEGY,
                    "strategy.recovery",
                )
            )
        finally:
            current = store.read_metadata()
            if current["current_writer_epoch"] is not None:
                store.release_writer(
                    lease,
                    expected_project_commit=int(current["current_project_commit"]),
                    expected_root_digest=str(current["current_root_digest"]),
                    expected_canonical_authority_digest=self.fixture.authority_digest,
                )

    def _seed_legacy_current_dependencies(
        self,
        *,
        a2_scope_count=1,
        directive_lifecycle="active",
    ):
        """Add valid root5-only A2/security state and rebind its current root."""

        if directive_lifecycle not in {"active", "closed"}:
            raise ValueError("fixture directive lifecycle must be active or closed")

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
                "INSERT INTO deletion_directive VALUES (?, ?, ?, ?, 'fixture')",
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
                    directive_lifecycle,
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
        with fixture.store.direct_recovery_read_scope():
            self.assertEqual(
                fixture.store.read_root_retrieval_cut()["route"],
                "legacy_root_exhaustive_compatibility",
            )
        source = fixture.create_backup("schema9-source")
        source_hash = hashlib.sha256(source.path.joinpath("workspace.sqlite3").read_bytes()).hexdigest()
        portable9 = verify_portable_backup_set(source.path)
        self.assertTrue(portable9.semantic_verification_passed)
        self.assertEqual(source.manifest.store.schema_version, 9)
        before = self._rows(fixture.paths.database)
        with closing(sqlite3.connect(fixture.paths.database)) as connection:
            self.assertNotIn(
                "project_commit_no",
                {
                    str(row[1])
                    for row in connection.execute(
                        "PRAGMA table_info(evidence_item_revision)"
                    )
                },
            )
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
        with closing(sqlite3.connect(migrated.path / "workspace.sqlite3")) as connection:
            connection.row_factory = sqlite3.Row
            metadata = connection.execute(
                "SELECT * FROM workspace_metadata WHERE singleton = 1"
            ).fetchone()
            self.assertIsNotNone(metadata)
            self.assertEqual(
                store_module._root_retrieval_route_from_connection(
                    connection,
                    metadata,
                ),
                "migrated_root5_exhaustive_compatibility",
            )
        portable10 = verify_portable_backup_set(migrated.path)
        self.assertTrue(portable10.semantic_verification_passed)
        self.assertEqual(portable10.project_root_digest, migrated.manifest.store.project_root_digest)
        after = self._rows(migrated.path / "workspace.sqlite3")
        with closing(sqlite3.connect(migrated.path / "workspace.sqlite3")) as connection:
            projections = tuple(connection.execute(
                "SELECT changed_head_rows_json FROM transition_journal ORDER BY sequence_no"
            ))
            migrated_evidence_origins = tuple(
                connection.execute(
                    "SELECT project_commit_no FROM evidence_item_revision "
                    "ORDER BY evidence_id, revision"
                )
            )
        self.assertEqual(projections[:-1], ((None,),) * len(before["transition_journal"]))
        self.assertEqual(projections[-1], ("[]",))
        self.assertTrue(migrated_evidence_origins)
        self.assertTrue(all(row == (None,) for row in migrated_evidence_origins))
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

    def test_schema9_capture_coverage_seeds_once_and_advances_under_root6(self):
        fixture = self.fixture
        metadata = fixture.store.read_metadata()
        source_lease = fixture.store.claim_writer(
            owner="test.schema10.coverage-source",
            creation_basis="seed exact schema9 Capture coverage owners",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=fixture.authority_digest,
        )
        try:
            capture = prepare_raw_capture(
                fixture.store,
                mission_id=fixture.mission_id,
                executive_epoch_id=fixture.epoch_id,
                capture_kind="output",
                observation_id="schema9.coverage-migration",
                assignment_id="schema9.coverage-migration",
                provenance={"kind": "schema9_migration_fixture"},
                completion={"lifecycle": "completed"},
                artifacts=(
                    RawCaptureArtifactInput(
                        role="first",
                        logical_name="first.txt",
                        content_bytes=b"first schema9 migration artifact",
                    ),
                    RawCaptureArtifactInput(
                        role="second",
                        logical_name="second.txt",
                        content_bytes=b"second schema9 migration artifact",
                    ),
                ),
            )
            commit_raw_capture(
                fixture.store,
                cas=fixture.cas,
                record=capture,
                lease=source_lease,
                actor="test.schema10.coverage-source",
            )
            first_scope = CaptureScope(
                capture.capture_id,
                0,
                {"coverage": "complete artifact"},
            )
            source_evidence = prepare_evidence_meaning(
                authority=fixture.epoch_authority,
                evidence_id="evidence.schema9.coverage-migration",
                statement="The first exact schema9 artifact was reviewed.",
                exact_scope="the first exact schema9 Capture artifact",
                strength="exact_finite_identity",
                semantic_role="result",
                authority_basis="direct review of exact captured material",
                sources=(
                    first_scope,
                    first_scope,
                    CaptureScope(
                        capture.capture_id,
                        1,
                        {"coverage": "partial artifact"},
                    ),
                ),
                non_inferences=("does not establish a mathematical theorem",),
            )
            commit_evidence_meaning(
                fixture.store,
                record=source_evidence,
                lease=source_lease,
                actor="test.schema10.coverage-source",
            )
            source_evidence_read = read_evidence_meaning(
                fixture.store,
                evidence_id=source_evidence.evidence_id,
            )
            persisted_target = prepare_evidence_meaning(
                authority=fixture.epoch_authority,
                evidence_id=source_evidence.evidence_id,
                statement="The second exact schema9 artifact was reviewed.",
                exact_scope="the second exact schema9 Capture artifact",
                strength="exact_finite_identity",
                semantic_role="result",
                authority_basis="direct review of exact captured material",
                sources=(
                    CaptureScope(
                        capture.capture_id,
                        1,
                        {"coverage": "complete artifact"},
                    ),
                ),
                non_inferences=("does not establish a mathematical theorem",),
                expected_head_revision=source_evidence_read.revision,
                expected_head_payload_digest=source_evidence_read.payload_digest,
            )
            persisted_payload = persisted_target.evidence.to_payload()
            persisted_digest = canonical_payload(persisted_payload).sha256
            persisted_source = persisted_target.sources[0].to_payload(0)
            persisted_record = dict(persisted_payload)
            persisted_record.pop("revision")
            persisted_semantic_payload = {
                "record": persisted_record,
                "sources": [persisted_source],
                "interpreted_inputs": [],
            }
            persisted_auxiliary = (
                store_module.AuxiliaryWrite(
                    store_module.AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                    {
                        "evidence_id": persisted_target.evidence_id,
                        "revision": persisted_target.revision,
                        "subtype": persisted_target.evidence.subtype,
                        "subject_json": persisted_payload["subject"],
                        "exact_scope_json": {
                            "scope": persisted_target.evidence.exact_scope
                        },
                        "rigor": persisted_target.evidence.rigor,
                        "limitations_json": list(
                            persisted_target.evidence.limitations
                        ),
                        "non_inferences_json": list(
                            persisted_target.evidence.non_inferences
                        ),
                        "security_json": {
                            "classification": (
                                persisted_target.evidence.security_classification
                            )
                        },
                        "retention_json": {
                            "policy": persisted_target.evidence.retention
                        },
                        "availability_state": (
                            persisted_target.evidence.availability_state
                        ),
                        "payload_digest": persisted_digest,
                    },
                ),
                store_module.AuxiliaryWrite(
                    store_module.AuxiliaryTable.EVIDENCE_CAPTURE_SOURCE,
                    {
                        "evidence_id": persisted_target.evidence_id,
                        "evidence_revision": persisted_target.revision,
                        "source_ordinal": 0,
                        "capture_id": persisted_source["capture_id"],
                        "artifact_ordinal": persisted_source["artifact_ordinal"],
                        "exact_scope_json": persisted_source["exact_scope"],
                    },
                ),
            )
            original_family_scope = store_module._validate_family_scope

            def allow_legacy_persisted_revision(**scope):
                if (
                    scope["family"] is store_module.RevisionCommandFamily.EVIDENCE
                    and scope["command_kind"]
                    == "commit_evidence_meaning_revision"
                    and not scope["evidence_head_advances"]
                ):
                    self.assertFalse(scope["writes"])
                    self.assertEqual(
                        {item.table for item in scope["auxiliary_writes"]},
                        {
                            store_module.AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                            store_module.AuxiliaryTable.EVIDENCE_CAPTURE_SOURCE,
                        },
                    )
                    return
                original_family_scope(**scope)

            # Schema9 retained compatibility includes exact journaled revisions
            # created before a later contiguous head advance.  Patch only the
            # current ingress guard to reproduce that older valid stored state.
            with patch.object(
                store_module,
                "_validate_family_scope",
                side_effect=allow_legacy_persisted_revision,
            ):
                persisted_revision_outcome = (
                    fixture.store._apply_successor_storage_command(
                        family=store_module.RevisionCommandFamily.EVIDENCE,
                        lease=source_lease,
                        command_id="schema9.coverage.persist-target-revision",
                        actor="test.schema10.coverage-source",
                        command_kind="commit_evidence_meaning_revision",
                        executive_epoch_id=fixture.epoch_id,
                        request={
                            "evidence_id": persisted_target.evidence_id,
                            "historical_fixture": "persist_target_without_head",
                        },
                        semantic_payload=persisted_semantic_payload,
                        auxiliary_writes=persisted_auxiliary,
                        evidence_head_advances=(),
                        target_head_key=(
                            f"evidence:{source_evidence.evidence_id}"
                        ),
                        expected_target_revision=(
                            source_evidence_read.revision
                        ),
                        expected_target_payload_digest=(
                            source_evidence_read.payload_digest
                        ),
                        expected_canonical_authority_digest=(
                            fixture.authority_digest
                        ),
                    )
                )
            persisted_revision_commit = int(
                persisted_revision_outcome.project_commit
            )
            annotation = prepare_capture_scope_annotation(
                authority=fixture.epoch_authority,
                annotation_id="annotation.schema9.coverage-migration",
                capture_id=capture.capture_id,
                exact_scope={
                    "artifact_ordinal": 0,
                    "coverage": "complete artifact",
                },
                lifecycle="active",
            )
            commit_capture_scope_annotation(
                fixture.store,
                record=annotation,
                lease=source_lease,
                actor="test.schema10.coverage-source",
            )
        finally:
            current = fixture.store.read_metadata()
            if current["current_writer_epoch"] is not None:
                fixture.store.release_writer(
                    source_lease,
                    expected_project_commit=int(current["current_project_commit"]),
                    expected_root_digest=str(current["current_root_digest"]),
                    expected_canonical_authority_digest=fixture.authority_digest,
                )

        source = fixture.create_backup("schema9-coverage-source")
        source_database = source.path / "workspace.sqlite3"
        source_sha256 = hashlib.sha256(source_database.read_bytes()).hexdigest()
        source_rows = self._rows(source_database)
        plan = prepare_offline_migration(
            backup=source,
            target_schema_version=10,
            lifecycle=RecoveryLifecycle.QUIESCED,
        )
        result = execute_offline_migration(
            plan=plan,
            backup=source,
            migration_id="schema10-coverage-migration",
            actor="test.schema10",
        )
        self.assertEqual(
            hashlib.sha256(source_database.read_bytes()).hexdigest(),
            source_sha256,
        )
        self.assertEqual(self._rows(source_database), source_rows)
        migrated_rows = self._rows(result.database)
        for table in (
            "raw_capture",
            "raw_capture_artifact",
            "evidence_item_revision",
            "evidence_capture_source",
            "evidence_item_head",
            "capture_scope_annotation_revision",
            "capture_scope_annotation_head",
        ):
            self.assertEqual(migrated_rows[table], source_rows[table], table)

        def coverage_state(database):
            with closing(sqlite3.connect(database)) as connection:
                connection.row_factory = sqlite3.Row
                metadata_row = connection.execute(
                    "SELECT current_project_commit FROM workspace_metadata "
                    "WHERE singleton = 1"
                ).fetchone()
                assert metadata_row is not None
                current_commit = int(metadata_row["current_project_commit"])
                journal = connection.execute(
                    "SELECT capture_coverage_root_digest, "
                    "capture_coverage_entry_count FROM transition_journal "
                    "WHERE project_commit_no = ?",
                    (current_commit,),
                ).fetchone()
                assert journal is not None
                commitment = store_module._CaptureCoverageCommitment(
                    str(journal["capture_coverage_root_digest"]),
                    int(journal["capture_coverage_entry_count"]),
                )
                tree = store_module._CaptureCoverageMutation(
                    connection,
                    project_id=fixture.project_id,
                    commitment=commitment,
                )
                counts = tuple(
                    tree.lookup(
                        mission_id=fixture.mission_id,
                        capture_id=capture.capture_id,
                        artifact_ordinal=ordinal,
                    )
                    for ordinal in (0, 1)
                )
                artifact_count = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM raw_capture_artifact"
                    ).fetchone()[0]
                )
                pre_root6_with_projection = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM transition_journal "
                        "WHERE project_commit_no < ? AND "
                        "(capture_coverage_root_digest IS NOT NULL OR "
                        "capture_coverage_entry_count IS NOT NULL)",
                        (current_commit,),
                    ).fetchone()[0]
                )
                return commitment, counts, artifact_count, pre_root6_with_projection

        migrated_commitment, migrated_counts, artifact_count, pre_root6 = (
            coverage_state(result.database)
        )
        self.assertEqual(migrated_counts, (2, 0))
        self.assertEqual(migrated_commitment.entry_count, artifact_count)
        self.assertEqual(pre_root6, 0)

        source_uri = f"{result.database.resolve().as_uri()}?mode=ro"
        with closing(
            sqlite3.connect(source_uri, uri=True, isolation_level=None)
        ) as source_connection, closing(
            _connect_workspace(fixture.paths.database)
        ) as target_connection:
            source_connection.backup(target_connection)
        migrated_store = WorkspaceStore.open(
            fixture.paths,
            expected_project_id=fixture.project_id,
        )
        fixture.store = migrated_store
        metadata = migrated_store.read_metadata()
        intervening_migration_commit = int(metadata["current_project_commit"])
        headless_target_read = read_evidence_meaning(
            migrated_store,
            evidence_id=persisted_target.evidence_id,
            revision=persisted_target.revision,
        )
        self.assertEqual(headless_target_read.payload_digest, persisted_digest)
        successor_lease = migrated_store.claim_writer(
            owner="test.schema10.coverage-successor",
            creation_basis="advance one inherited Evidence coverage owner",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=fixture.authority_digest,
        )
        try:
            head_advance_outcome = migrated_store._apply_successor_storage_command(
                family=store_module.RevisionCommandFamily.EVIDENCE,
                lease=successor_lease,
                command_id="schema10.coverage.first-inherited-advance",
                actor="test.schema10.coverage-successor",
                command_kind="commit_evidence_meaning_revision",
                executive_epoch_id=fixture.epoch_id,
                request={
                    "evidence_id": persisted_target.evidence_id,
                    "head_only": True,
                },
                semantic_payload=persisted_semantic_payload,
                auxiliary_writes=(),
                evidence_head_advances=(
                    store_module.EvidenceHeadAdvance(
                        evidence_id=persisted_target.evidence_id,
                        target_revision=persisted_target.revision,
                        target_payload_digest=persisted_digest,
                        expected_revision=source_evidence_read.revision,
                        expected_payload_digest=(
                            source_evidence_read.payload_digest
                        ),
                    ),
                ),
                target_head_key=f"evidence:{persisted_target.evidence_id}",
                expected_target_revision=source_evidence_read.revision,
                expected_target_payload_digest=(
                    source_evidence_read.payload_digest
                ),
                expected_canonical_authority_digest=fixture.authority_digest,
            )
            head_advance_commit = int(head_advance_outcome.project_commit)
        finally:
            current = migrated_store.read_metadata()
            if current["current_writer_epoch"] is not None:
                migrated_store.release_writer(
                    successor_lease,
                    expected_project_commit=int(current["current_project_commit"]),
                    expected_root_digest=str(current["current_root_digest"]),
                    expected_canonical_authority_digest=fixture.authority_digest,
                )
        successor_commitment, successor_counts, successor_artifacts, _ = (
            coverage_state(fixture.paths.database)
        )
        self.assertEqual(successor_counts, (1, 1))
        self.assertEqual(successor_commitment.entry_count, successor_artifacts)
        self.assertNotEqual(
            successor_commitment.root_digest,
            migrated_commitment.root_digest,
        )
        successor_rows = self._rows(fixture.paths.database)
        for table in (
            "raw_capture",
            "raw_capture_artifact",
            "evidence_item_revision",
            "evidence_capture_source",
            "capture_scope_annotation_revision",
        ):
            self.assertEqual(successor_rows[table], migrated_rows[table], table)
        migrated_store.verify_integrity()
        with migrated_store._connection(read_only=True) as connection:
            connection.execute("BEGIN")
            journal_index = store_module._validated_journal_index(
                connection,
                project_id=fixture.project_id,
            )
            complete_facts = store_module._direct_recovery_facts_from_connection(
                connection,
                project_id=fixture.project_id,
                cut_project_commit=None,
                journal_index=journal_index,
            )
            cut_facts = store_module._direct_recovery_facts_from_connection(
                connection,
                project_id=fixture.project_id,
                cut_project_commit=intervening_migration_commit,
                journal_index=journal_index,
            )

            complete_head = next(
                item
                for item in complete_facts["head_history"]
                if item["kind"] == "evidence"
                and item["identity"] == persisted_target.evidence_id
            )
            retained_target = next(
                item
                for item in complete_facts["retained_history"]
                if item["source_family"] == "evidence"
                and item["identity"] == persisted_target.evidence_id
                and int(item["revision"]) == persisted_target.revision
            )
            cut_head = next(
                item
                for item in cut_facts["head_history"]
                if item["kind"] == "evidence"
                and item["identity"] == persisted_target.evidence_id
            )
            retained_target_at_cut = next(
                item
                for item in cut_facts["retained_history"]
                if item["source_family"] == "evidence"
                and item["identity"] == persisted_target.evidence_id
                and int(item["revision"]) == persisted_target.revision
            )
            selected_target = next(
                item
                for item in complete_head["revisions"]
                if int(item["revision"]) == persisted_target.revision
            )
            self.assertEqual(
                int(retained_target["project_commit"]),
                persisted_revision_commit,
            )
            self.assertEqual(
                int(retained_target_at_cut["project_commit"]),
                persisted_revision_commit,
            )
            self.assertEqual(
                int(selected_target["project_commit"]),
                head_advance_commit,
            )
            self.assertEqual(
                int(cut_head["at_cut_revision"]),
                source_evidence_read.revision,
            )
            self.assertLess(
                persisted_revision_commit,
                intervening_migration_commit,
            )
            self.assertLess(intervening_migration_commit, head_advance_commit)

        with closing(sqlite3.connect(fixture.paths.database)) as connection:
            migrated_pointers = tuple(
                connection.execute(
                    "SELECT revision, project_commit_no "
                    "FROM evidence_item_revision WHERE evidence_id = ? "
                    "ORDER BY revision",
                    (source_evidence.evidence_id,),
                )
            )
            self.assertEqual(migrated_pointers, ((1, None), (2, None)))
            original_pointer = migrated_pointers[0][1]
            self.assertIsNone(original_pointer)
            connection.execute(
                "UPDATE evidence_item_revision SET project_commit_no = 1 "
                "WHERE evidence_id = ? AND revision = 1",
                (source_evidence.evidence_id,),
            )
            connection.commit()
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "exact-origin pointer is invalid",
        ):
            migrated_store.verify_integrity()
        with closing(sqlite3.connect(fixture.paths.database)) as connection:
            connection.execute(
                "UPDATE evidence_item_revision SET project_commit_no = NULL "
                "WHERE evidence_id = ? AND revision = 1",
                (source_evidence.evidence_id,),
            )
            connection.commit()
        migrated_store.verify_integrity()

    def test_migrated_root5_strategy_origin_retains_exhaustive_source_authentication(self):
        fixture = self.fixture
        root5_revision = self._advance_strategy_revision(
            fixture.store,
            command_id="schema9.strategy.revision-2",
            marker="root5-revision-2",
        )
        assert root5_revision is not None
        self.assertEqual(root5_revision.reference.revision, 2)
        with closing(sqlite3.connect(fixture.paths.database)) as connection:
            root5_origin_commit = int(connection.execute(
                "SELECT project_commit_no FROM strategy_head "
                "WHERE object_id = 'strategy.recovery'"
            ).fetchone()[0])
        self.assertGreater(root5_origin_commit, 0)
        source = fixture.create_backup("schema9-historical-origin-source")
        plan = prepare_offline_migration(
            backup=source,
            target_schema_version=10,
            lifecycle=RecoveryLifecycle.QUIESCED,
        )
        result = execute_offline_migration(
            plan=plan,
            backup=source,
            migration_id="schema10-historical-origin",
            actor="test.schema10",
        )
        # Materialize the verified executor image back into this test's exact
        # disposable workspace root so physical-root and WAL bindings remain
        # realistic. The immutable migration artifact itself stays untouched.
        source_uri = f"{result.database.resolve().as_uri()}?mode=ro"
        with closing(
            sqlite3.connect(source_uri, uri=True, isolation_level=None)
        ) as source_connection, closing(
            _connect_workspace(fixture.paths.database)
        ) as target_connection:
            source_connection.backup(target_connection)
        migrated = WorkspaceStore.open(
            fixture.paths,
            expected_project_id=fixture.project_id,
        )
        with closing(sqlite3.connect(fixture.paths.database)) as connection:
            retained = connection.execute(
                "SELECT revision, source_project_commit "
                "FROM workspace_root_transition_retained_head "
                "WHERE kind = 'strategy' AND object_id = 'strategy.recovery' "
                "AND revision = 2"
            ).fetchone()
            superseded = connection.execute(
                "SELECT 1 FROM workspace_root_transition_retained_head "
                "WHERE kind = 'strategy' AND object_id = 'strategy.recovery' "
                "AND revision = 1"
            ).fetchone()
        self.assertEqual(retained, (2, root5_origin_commit))
        self.assertIsNone(superseded)

        with (
            patch.object(
                store_module,
                "_validated_journal_index",
                side_effect=AssertionError("current inherited head indexed history"),
            ),
            patch.object(
                store_module,
                "_direct_recovery_facts_from_connection",
                side_effect=AssertionError("current inherited head reconstructed history"),
            ),
        ):
            current = migrated.get_head(store_module.TypedWorkspaceId(
                store_module.IdentityKind.STRATEGY,
                "strategy.recovery",
            ))
        assert current is not None
        self.assertEqual(current.reference.revision, 2)
        self.assertEqual(current.payload_digest, root5_revision.payload_digest)

        with closing(sqlite3.connect(fixture.paths.database)) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM strategy_revision "
                "WHERE object_id = 'strategy.recovery' AND revision = 2"
            ).fetchone()
            assert row is not None
            original = dict(row)
            forged_document = json.loads(str(row["payload_json"]))
            forged_document["integrated_comparison"] = "coordinated current-head tamper"
            forged_payload = canonical_payload(forged_document)
            forged_values = {
                column: row[column]
                for column in store_module._REVISION_DIGEST_COLUMNS
            }
            forged_values["payload_json"] = forged_payload.text
            forged_values["payload_digest"] = forged_payload.sha256
            forged_row_digest = store_module._row_digest(
                "strategy_revision",
                forged_values,
            )
            connection.execute(
                "UPDATE strategy_revision SET payload_json = ?, "
                "payload_digest = ?, row_digest = ? "
                "WHERE object_id = 'strategy.recovery' AND revision = 2",
                (forged_payload.text, forged_payload.sha256, forged_row_digest),
            )
            connection.execute(
                "UPDATE strategy_head SET payload_digest = ? "
                "WHERE object_id = 'strategy.recovery'",
                (forged_payload.sha256,),
            )
            connection.commit()
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "not an authenticated current frontier member",
        ):
            migrated.get_head(store_module.TypedWorkspaceId(
                store_module.IdentityKind.STRATEGY,
                "strategy.recovery",
            ))
        with self.assertRaises(WorkspaceIntegrityError):
            migrated.verify_integrity()
        with closing(sqlite3.connect(fixture.paths.database)) as connection:
            connection.execute(
                "UPDATE strategy_revision SET payload_json = ?, "
                "payload_digest = ?, row_digest = ? "
                "WHERE object_id = 'strategy.recovery' AND revision = 2",
                (
                    original["payload_json"],
                    original["payload_digest"],
                    original["row_digest"],
                ),
            )
            connection.execute(
                "UPDATE strategy_head SET payload_digest = ? "
                "WHERE object_id = 'strategy.recovery'",
                (original["payload_digest"],),
            )
            connection.commit()
        self.assertEqual(
            migrated.get_head(store_module.TypedWorkspaceId(
                store_module.IdentityKind.STRATEGY,
                "strategy.recovery",
            )).reference.revision,
            2,
        )

        root6_revision = self._advance_strategy_revision(
            migrated,
            command_id="schema10.strategy.revision-3",
            marker="root6-revision-3",
        )
        assert root6_revision is not None
        self.assertEqual(root6_revision.reference.revision, 3)
        with patch.object(
            store_module,
            "_validate_root6_retained_auxiliary_rows",
            wraps=store_module._validate_root6_retained_auxiliary_rows,
        ) as source_validation:
            historical = migrated.read_strategy_revision(
                mission_id=fixture.mission_id,
                strategy_id="strategy.recovery",
                revision=2,
            )
        self.assertEqual(historical["revision"], 2)
        source_validation.assert_called_once()

        with closing(sqlite3.connect(fixture.paths.database)) as connection:
            marker = connection.execute(
                "SELECT 1 FROM current_dependency_node "
                "WHERE family = 'inherited_current_head' "
                "AND json_extract(scope_json, '$.kind') = 'strategy' "
                "AND json_extract(scope_json, '$.object_id') = 'strategy.recovery'"
            ).fetchone()
            root6_head = connection.execute(
                "SELECT revision, payload_digest, project_commit_no "
                "FROM strategy_head WHERE object_id = 'strategy.recovery'"
            ).fetchone()
            assert root6_head is not None
            connection.execute(
                "UPDATE strategy_head SET revision = 2, payload_digest = ?, "
                "project_commit_no = ? WHERE object_id = 'strategy.recovery'",
                (root5_revision.payload_digest, root5_origin_commit),
            )
            connection.commit()
        self.assertIsNone(marker)
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "not an authenticated current frontier member",
        ):
            migrated.get_head(store_module.TypedWorkspaceId(
                store_module.IdentityKind.STRATEGY,
                "strategy.recovery",
            ))
        with closing(sqlite3.connect(fixture.paths.database)) as connection:
            connection.execute(
                "UPDATE strategy_head SET revision = ?, payload_digest = ?, "
                "project_commit_no = ? WHERE object_id = 'strategy.recovery'",
                root6_head,
            )
            connection.commit()

        with closing(sqlite3.connect(fixture.paths.database)) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM strategy_revision "
                "WHERE object_id = 'strategy.recovery' AND revision = 2"
            ).fetchone()
            assert row is not None
            document = json.loads(str(row["payload_json"]))
            document["integrated_comparison"] = "coordinated historical tamper"
            payload = canonical_payload(document)
            revision_values = {
                column: row[column]
                for column in store_module._REVISION_DIGEST_COLUMNS
            }
            revision_values["payload_json"] = payload.text
            revision_values["payload_digest"] = payload.sha256
            row_digest = store_module._row_digest(
                "strategy_revision",
                revision_values,
            )
            connection.execute(
                "UPDATE strategy_revision SET payload_json = ?, "
                "payload_digest = ?, row_digest = ? "
                "WHERE object_id = 'strategy.recovery' AND revision = 2",
                (payload.text, payload.sha256, row_digest),
            )
            connection.commit()
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "root5 source inventory commitment mismatch",
        ):
            migrated.read_strategy_revision(
                mission_id=fixture.mission_id,
                strategy_id="strategy.recovery",
                revision=2,
            )

    def test_schema9_v1_checkpoint_migrates_and_precedes_a_root6_v2_checkpoint(self):
        fixture = self.fixture
        source_lease, checkpoint_v1 = fixture.complete_checkpoint_and_keep_writer()
        self.assertEqual(checkpoint_v1.document["schema_version"], 1)
        fixture.release_writer(source_lease)
        source = fixture.create_backup("schema9-checkpoint-lineage-source")
        plan = prepare_offline_migration(
            backup=source,
            target_schema_version=10,
            lifecycle=RecoveryLifecycle.QUIESCED,
        )
        result = execute_offline_migration(
            plan=plan,
            backup=source,
            migration_id="schema10-checkpoint-lineage",
            actor="test.schema10",
        )
        source_uri = f"{result.database.resolve().as_uri()}?mode=ro"
        with closing(
            sqlite3.connect(source_uri, uri=True, isolation_level=None)
        ) as source_connection, closing(
            _connect_workspace(fixture.paths.database)
        ) as target_connection:
            source_connection.backup(target_connection)
        migrated = WorkspaceStore.open(
            fixture.paths,
            expected_project_id=fixture.project_id,
        )
        fixture.store = migrated

        retained_v1 = migrated.read_continuation_checkpoint(
            checkpoint_id=str(checkpoint_v1.document["checkpoint_id"]),
        )
        assert retained_v1 is not None
        self.assertEqual(retained_v1["document"]["schema_version"], 1)
        with migrated.direct_recovery_read_scope():
            v1_facts = migrated.read_direct_recovery_facts(
                cut_project_commit=int(retained_v1["project_commit_no"]),
            )
            v1_sections = migrated.materialize_continuation_checkpoint_sections(
                retained_v1,
                recovery_facts=v1_facts,
            )
        self.assertEqual(
            canonical_payload(v1_sections["transitive_owner_refs"]).text,
            canonical_payload(
                retained_v1["document"]["transitive_owner_refs"]
            ).text,
        )

        metadata = migrated.read_metadata()
        successor_lease = migrated.claim_writer(
            owner="test.schema10.checkpoint-lineage",
            creation_basis="write one v2 successor to a migrated v1 checkpoint",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=fixture.authority_digest,
        )
        try:
            successor_epoch = fixture.start_successor_epoch(
                successor_lease,
                checkpoint_v1,
            )
            mission = migrated.get_head(store_module.TypedWorkspaceId(
                store_module.IdentityKind.MISSION,
                fixture.mission_id,
            ))
            strategy = migrated.get_head(store_module.TypedWorkspaceId(
                store_module.IdentityKind.STRATEGY,
                "strategy.recovery",
            ))
            assert mission is not None and strategy is not None
            current = migrated.read_metadata()
            checkpoint_v2 = prepare_direct_continuation_checkpoint(
                mission_root=OwnerRevisionRef(
                    "mission",
                    fixture.mission_id,
                    mission.reference.revision,
                    mission.payload_digest,
                ),
                strategy_root=OwnerRevisionRef(
                    "strategy",
                    "strategy.recovery",
                    strategy.reference.revision,
                    strategy.payload_digest,
                ),
                unresolved_pointers=(),
                predecessor_checkpoint=checkpoint_v1.to_reference(),
                authoring_epoch_id=successor_epoch,
                project_commit=int(current["current_project_commit"]) + 1,
                schema_version=2,
            )
            events = migrated.read_executive_epoch_events(
                executive_epoch_id=successor_epoch,
                mission_id=fixture.mission_id,
            )
            event = prepare_direct_executive_epoch_checkpointed_event(
                checkpoint_v2
            )
            with migrated.direct_checkpoint_write_scope():
                migrated.commit_direct_continuation_checkpoint(
                    mission_id=fixture.mission_id,
                    executive_epoch_id=successor_epoch,
                    checkpoint_document=checkpoint_v2,
                    event=event,
                    expected_event_ordinal=int(events[-1]["event_ordinal"]),
                    expected_event_digest=str(events[-1]["event_digest"]),
                    lease=successor_lease,
                    command_id="schema10.checkpoint-lineage.v2",
                    actor="test.schema10",
                    expected_canonical_authority_digest=fixture.authority_digest,
                )
        finally:
            fixture.release_writer(successor_lease)

        retained_v2 = migrated.read_continuation_checkpoint(
            checkpoint_id=str(checkpoint_v2.document["checkpoint_id"]),
        )
        assert retained_v2 is not None
        self.assertEqual(retained_v2["document"]["schema_version"], 2)
        self.assertEqual(
            retained_v2["document"]["predecessor_checkpoint"],
            checkpoint_v1.to_reference(),
        )
        migrated.verify_integrity()
        reconstruction = MissionInterface(
            store=migrated,
            cas=fixture.cas,
            expected_mission_id=fixture.mission_id,
        ).reconstruct()
        self.assertEqual(
            reconstruction["recovery_opening"]["cut"]["document"]["schema_version"],
            2,
        )
        self.assertEqual(
            reconstruction["recovery_opening"]["cut"]["document"]
            ["predecessor_checkpoint"],
            checkpoint_v1.to_reference(),
        )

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
            inherited_current_heads = int(connection.execute(
                "SELECT COUNT(*) FROM current_dependency_node "
                "WHERE family = 'inherited_current_head'"
            ).fetchone()[0])
            retained_frontier = int(connection.execute(
                "SELECT COUNT(*) FROM workspace_root_transition_retained_head"
            ).fetchone()[0])
            self.assertEqual(inherited_current_heads, retained_frontier)
            self.assertEqual(
                int(projection["entry_count"]),
                len(scope_ids) + 6 + inherited_current_heads,
            )
            candidate_routes = store_module._current_candidate_a1_projection_routes(
                connection,
                project_id=fixture.project_id,
                mission_id=fixture.mission_id,
            )
            self.assertEqual(len(candidate_routes), 1)
            self.assertEqual(
                candidate_routes[0]["candidate_id"],
                "candidate.recovery-closure",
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

            evidence_row = connection.execute(
                "SELECT * FROM evidence_item_revision "
                "WHERE evidence_id = ? AND revision = ?",
                (evidence.evidence_id, evidence.revision),
            ).fetchone()
            evidence_head = connection.execute(
                "SELECT * FROM evidence_item_head WHERE evidence_id = ?",
                (evidence.evidence_id,),
            ).fetchone()
            assert evidence_row is not None and evidence_head is not None
            owner_created_at = connection.execute(
                "SELECT created_at FROM transition_journal "
                "WHERE project_commit_no = ?",
                (int(evidence_head["project_commit_no"]),),
            ).fetchone()
            assert owner_created_at is not None
            self.assertNotEqual(
                str(evidence_row["created_at"]),
                str(owner_created_at["created_at"]),
            )
            with patch.object(
                store_module,
                "_validated_journal_index",
                side_effect=AssertionError(
                    "current migrated Evidence indexed complete history"
                ),
            ):
                self.assertEqual(
                    store_module._require_historical_evidence_revision_origin(
                        connection,
                        project_id=fixture.project_id,
                        row=evidence_row,
                    ),
                    int(evidence_head["project_commit_no"]),
                )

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

    def test_closed_security_directive_releases_shared_blob_but_not_tombstoned_evidence(self):
        fixture = self.fixture
        _scope_ids, evidence, blob_sha256, disposition = (
            self._seed_legacy_current_dependencies(
                directive_lifecycle="closed"
            )
        )
        source = fixture.create_backup("schema9-closed-security-source")
        plan = prepare_offline_migration(
            backup=source,
            target_schema_version=10,
            lifecycle=RecoveryLifecycle.QUIESCED,
        )
        result = execute_offline_migration(
            plan=plan,
            backup=source,
            migration_id="schema10-closed-security-migration",
            actor="test.schema10",
        )
        with closing(sqlite3.connect(result.database)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("BEGIN")
            metadata = connection.execute(
                "SELECT current_project_commit FROM workspace_metadata "
                "WHERE singleton = 1"
            ).fetchone()
            assert metadata is not None
            current_commit = int(metadata["current_project_commit"])
            _verify_current_dependency_projection_full(
                connection,
                project_id=fixture.project_id,
                current_project_commit=current_commit,
                current_journal=_validated_commit_envelope(
                    connection,
                    project_id=fixture.project_id,
                    commit_no=current_commit,
                ),
            )
            self.assertEqual(
                _closure_security_records(
                    connection,
                    project_id=fixture.project_id,
                    root_digest_version=6,
                    blob_sha256s=(blob_sha256,),
                    evidence_references=(),
                    journal_index=None,
                    auxiliary_specs=store_module._ROOT6_AUXILIARY_SPECS,
                ),
                ((), ()),
            )
            directives, tombstones = _closure_security_records(
                connection,
                project_id=fixture.project_id,
                root_digest_version=6,
                blob_sha256s=(),
                evidence_references=((evidence.evidence_id, evidence.revision),),
                journal_index=None,
                auxiliary_specs=store_module._ROOT6_AUXILIARY_SPECS,
            )
            self.assertEqual(
                tuple(item.directive_id for item in directives),
                (disposition.directive.directive_id,),
            )
            self.assertEqual(directives[0].lifecycle, "closed")
            self.assertEqual(
                tuple(item.tombstone_id for item in tombstones),
                (disposition.tombstone.tombstone_id,),
            )
            store_module._require_ordinary_security_availability(
                connection,
                project_id=fixture.project_id,
                root_digest_version=6,
                blob_sha256s=(blob_sha256,),
            )
            with self.assertRaises(store_module._OrdinarySecurityDispositionError):
                store_module._require_ordinary_security_availability(
                    connection,
                    project_id=fixture.project_id,
                    root_digest_version=6,
                    evidence_references=(
                        (evidence.evidence_id, evidence.revision),
                    ),
                )
            self.assertIsNone(
                _current_dependency_lookup(
                    connection,
                    project_id=fixture.project_id,
                    family="security_blob",
                    scope={"blob_sha256": blob_sha256},
                )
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
            candidate_state_row = connection.execute(
                "SELECT state_json FROM current_dependency_node "
                "WHERE family = 'candidate_a1'"
            ).fetchone()
            assert candidate_state_row is not None
            candidate_state = json.loads(str(candidate_state_row["state_json"]))
            candidate_hold_id = candidate_state["hold_id"]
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
                (
                    "candidate-wrongly-resolved",
                    "UPDATE hold SET lifecycle = 'resolved' WHERE hold_id = ?",
                    (candidate_hold_id,),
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
