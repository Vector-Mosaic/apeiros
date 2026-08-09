from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from contextlib import closing
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
REPO_ROOT = Path(__file__).resolve().parents[5]
for candidate in (PACKAGE_ROOT, TEST_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from research_core.canonical_snapshot import load_canonical_snapshot  # noqa: E402
from research_core.evidence_store import (  # noqa: E402
    ClosureMember,
    ClosureReference,
    EvidenceCAS,
    EvidenceItemRevision,
    build_closure_manifest,
)
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.migration_executor import (  # noqa: E402
    MigrationExecutionError,
    execute_offline_migration,
)
from research_core.observability import (  # noqa: E402
    CaptureWorkspaceObserver,
    EventKind,
    ObservationEnvironment,
)
from research_core.workspace_recovery import (  # noqa: E402
    RecoveryLifecycle,
    _protect_closed_tree,
    _remove_tree,
    create_bound_backup,
    prepare_offline_migration,
    verify_backup_set,
)
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_schema import (  # noqa: E402
    APPLICATION_VERSION,
    _iter_statements,
    load_migrations,
    schema_object_digest,
)
from research_core.workspace_store import (  # noqa: E402
    AuxiliaryTable,
    AuxiliaryWrite,
    EvidenceHeadAdvance,
    RevisionCommandFamily,
    WorkspaceStore,
    _issue_revision_command_authority,
)
from research_core_test_support import resolve_verified_test_source_commit  # noqa: E402


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


_CRASH_WORKER_ENV = "RESEARCH_CORE_MIGRATION_CRASH_WORKER"


def _run_crash_worker() -> None:
    configuration = json.loads(os.environ[_CRASH_WORKER_ENV])
    source_commit = str(configuration["source_commit"])
    with patch(
        "research_core.workspace_recovery._git_head",
        return_value=source_commit,
    ):
        backup = verify_backup_set(Path(configuration["backup_path"]))
        plan = prepare_offline_migration(
            backup=backup,
            target_schema_version=3,
            lifecycle=RecoveryLifecycle.OFFLINE,
        )

        def crash(point, details):
            if point == configuration["crash_point"]:
                os._exit(86)

        execute_offline_migration(
            plan=plan,
            backup=backup,
            migration_id=str(configuration["migration_id"]),
            actor="test.crash-worker",
            fault_hook=crash,
        )
    os._exit(87)


class OfflineMigrationExecutorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="codex-rh-migration-tests-")
        self.addCleanup(self.temporary.cleanup)
        self.owner = Path(self.temporary.name)
        self.paths = WorkspacePaths.from_root(self.owner / "workspace")
        self.addCleanup(
            _remove_tree,
            self.paths.root,
            owned_parent=self.owner,
            ignore_errors=True,
        )
        source_commit, archive_bound = resolve_verified_test_source_commit(REPO_ROOT)
        if archive_bound:
            git_head = patch(
                "research_core.workspace_recovery._git_head",
                return_value=source_commit,
            )
            git_head.start()
            self.addCleanup(git_head.stop)
        loaded = load_canonical_snapshot(REPO_ROOT, source_commit=source_commit)
        self.assertTrue(loaded.ok, loaded.failure)
        self.snapshot = loaded.value
        assert self.snapshot is not None
        self.authority = self.snapshot.authority_vector.to_mapping()
        self.store = WorkspaceStore.initialize(
            self.paths,
            project_id="riemann_hypothesis",
            canonical_authority=self.authority,
            actor="test.migration.fixture",
        )
        self.paths = self.store.paths
        self.cas = EvidenceCAS(self.paths)

    def _create_current_backup(self):
        installed = self.cas.ingest_bytes(
            b"migration fixture Evidence",
            original_name="migration-evidence.txt",
            media_type="text/plain",
            encoding="utf-8",
        ).record
        blob = replace(installed, availability_state="verified_available")
        evidence = EvidenceItemRevision(
            evidence_id="evidence.migration",
            revision=1,
            subtype="derivation",
            subject={"candidate_id": "candidate.migration"},
            exact_scope="offline migration fixture",
            rigor="exact_symbolic",
            limitations=("fixture only",),
            non_inferences=("does not establish RH",),
            security_classification="internal",
            retention="retain",
            blob_roles=(("primary", blob.sha256),),
            availability_state="verified_available",
        )
        evidence_digest = digest(canonical_json_bytes(evidence.to_payload()))
        provenance = {
            "provenance_id": "provenance.migration",
            "evidence_id": evidence.evidence_id,
            "evidence_revision": evidence.revision,
            "origin": {"source": "fixture"},
            "activity": {"kind": "seal"},
            "agent": {"id": "agent"},
            "tool": {"id": "unittest"},
            "input": {"digest": blob.sha256},
            "transformation": {"kind": "none"},
            "custody": {"state": "sealed"},
        }
        independence = {
            "disclosure_id": "independence.migration",
            "evidence_id": evidence.evidence_id,
            "evidence_revision": evidence.revision,
            "model": {"model": "fixture"},
            "exposure": {"context": "minimal"},
            "method": {"method": "test"},
            "sources": [],
            "implementation": {"shared": False},
            "environment": {"kind": "temporary"},
            "correlation": {"known": []},
        }
        members = (
            ClosureMember(
                "candidate",
                "candidate.migration",
                1,
                digest(b"candidate.migration"),
                references=(
                    ClosureReference("evidence", "evidence", evidence.evidence_id, 1),
                    ClosureReference(
                        "dependency", "dependency", "dependency.migration", 1
                    ),
                ),
            ),
            ClosureMember(
                "evidence",
                evidence.evidence_id,
                1,
                evidence_digest,
                references=(
                    ClosureReference("blob", "blob", blob.sha256),
                    ClosureReference(
                        "provenance", "provenance", "provenance.migration", 1
                    ),
                    ClosureReference(
                        "independence_disclosure",
                        "independence_disclosure",
                        "independence.migration",
                        1,
                    ),
                ),
            ),
            ClosureMember(
                "provenance",
                "provenance.migration",
                1,
                digest(canonical_json_bytes(provenance)),
            ),
            ClosureMember(
                "independence_disclosure",
                "independence.migration",
                1,
                digest(canonical_json_bytes(independence)),
            ),
            ClosureMember(
                "dependency",
                "dependency.migration",
                1,
                digest(b"dependency.migration"),
            ),
            ClosureMember("blob", blob.sha256, None, blob.sha256),
        )
        closure = build_closure_manifest(
            closure_id="closure.migration",
            root=ClosureReference("candidate", "candidate", "candidate.migration", 1),
            members=members,
            blobs={blob.sha256: blob},
            cas=self.cas,
            canonical_pre_state=self.authority,
        )
        metadata = self.store.read_metadata()
        lease = self.store.claim_writer(
            owner="migration-fixture-writer",
            creation_basis="persist migration fixture",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        metadata = self.store.read_metadata()
        envelope = {
            "command_id": "command.commit-migration-evidence",
            "actor": "migration-fixture-writer",
            "command_kind": "commit_verified_evidence_bundle",
            "request": {"closure_id": closure.closure_id},
            "writes": (),
            "auxiliary_writes": (
                AuxiliaryWrite(
                    AuxiliaryTable.BLOB,
                    {
                        "sha256": blob.sha256,
                        "byte_length": blob.length,
                        "media_type": blob.media_type,
                        "encoding": blob.encoding,
                        "integrity_state": "verified",
                        "availability_state": "verified_available",
                        "logical_cas_path": blob.logical_path,
                        "first_verified_at": blob.first_verified_at,
                        "last_verified_at": blob.last_verified_at,
                        "quarantine_state": "clear",
                    },
                ),
                AuxiliaryWrite(
                    AuxiliaryTable.EVIDENCE_ITEM_REVISION,
                    {
                        "evidence_id": evidence.evidence_id,
                        "revision": evidence.revision,
                        "subtype": evidence.subtype,
                        "subject_json": dict(evidence.subject),
                        "exact_scope_json": {"scope": evidence.exact_scope},
                        "rigor": evidence.rigor,
                        "limitations_json": list(evidence.limitations),
                        "non_inferences_json": list(evidence.non_inferences),
                        "security_json": {
                            "classification": evidence.security_classification
                        },
                        "retention_json": {"policy": evidence.retention},
                        "availability_state": "verified_available",
                        "payload_digest": evidence_digest,
                    },
                ),
                AuxiliaryWrite(
                    AuxiliaryTable.EVIDENCE_BLOB,
                    {
                        "evidence_id": evidence.evidence_id,
                        "evidence_revision": evidence.revision,
                        "ordinal": 0,
                        "role": "primary",
                        "blob_sha256": blob.sha256,
                    },
                ),
                AuxiliaryWrite(
                    AuxiliaryTable.PROVENANCE_EVENT,
                    {
                        "provenance_id": provenance["provenance_id"],
                        "evidence_id": evidence.evidence_id,
                        "evidence_revision": evidence.revision,
                        "origin_json": provenance["origin"],
                        "activity_json": provenance["activity"],
                        "agent_json": provenance["agent"],
                        "tool_json": provenance["tool"],
                        "input_json": provenance["input"],
                        "transformation_json": provenance["transformation"],
                        "custody_json": provenance["custody"],
                    },
                ),
                AuxiliaryWrite(
                    AuxiliaryTable.INDEPENDENCE_DISCLOSURE,
                    {
                        "disclosure_id": independence["disclosure_id"],
                        "evidence_id": evidence.evidence_id,
                        "evidence_revision": evidence.revision,
                        "model_json": independence["model"],
                        "exposure_json": independence["exposure"],
                        "method_json": independence["method"],
                        "sources_json": independence["sources"],
                        "implementation_json": independence["implementation"],
                        "environment_json": independence["environment"],
                        "correlation_json": independence["correlation"],
                    },
                ),
                AuxiliaryWrite(
                    AuxiliaryTable.EVIDENCE_RELATION,
                    {
                        "relation_id": "relation.migration.legacy-review",
                        "source_evidence_id": evidence.evidence_id,
                        "source_revision": evidence.revision,
                        "target_evidence_id": evidence.evidence_id,
                        "target_revision": evidence.revision,
                        "relation_kind": "review",
                        "scope_json": {"scope": "existing v2 relation"},
                    },
                ),
                AuxiliaryWrite(
                    AuxiliaryTable.CLOSURE_MANIFEST,
                    {
                        "closure_id": closure.closure_id,
                        "root_kind": closure.root.target_kind,
                        "root_digest": closure.manifest_sha256,
                        "members_json": [
                            member.to_payload() for member in closure.members
                        ],
                        "contract_json": closure.to_payload(),
                    },
                ),
            ),
            "evidence_head_advances": (
                EvidenceHeadAdvance(
                    evidence.evidence_id,
                    evidence.revision,
                    evidence_digest,
                ),
            ),
            "result": {"accepted": True, "canonical_effect": "none"},
            "authorization": {"scope": "disposable-root"},
            "expected_project_commit": int(metadata["current_project_commit"]),
            "expected_root_digest": str(metadata["current_root_digest"]),
            "expected_canonical_authority_digest": str(
                metadata["canonical_authority_digest"]
            ),
        }
        authority = _issue_revision_command_authority(
            family=RevisionCommandFamily.EVIDENCE,
            source=closure,
            project_id=self.store.project_id,
            root_identity=self.paths.root_identity,
            **envelope,
        )
        self.store.apply_revision_command(
            lease=lease,
            command_authority=authority,
            **envelope,
        )
        metadata = self.store.read_metadata()
        self.store.release_writer(
            lease,
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        return create_bound_backup(
            store=self.store,
            cas=self.cas,
            backup_id="migration-source-current",
            authority_repo_root=REPO_ROOT,
            closure_id=closure.closure_id,
        )

    def _downgrade_current_backup(self, target_schema_version: int):
        if target_schema_version not in {1, 2}:
            raise ValueError("test downgrade target must be schema v1 or v2")
        backup = self._create_current_backup()
        if os.name == "nt":
            from research_core.workspace_recovery import _remove_windows_write_deny

            _remove_windows_write_deny(backup.path)
        for directory in (
            backup.path,
            *(item for item in backup.path.rglob("*") if item.is_dir()),
        ):
            os.chmod(
                directory,
                stat.S_IMODE(directory.stat().st_mode) | stat.S_IWUSR,
            )
        database = backup.path / "workspace.sqlite3"
        manifest_path = backup.path / "manifest.json"
        os.chmod(database, stat.S_IREAD | stat.S_IWRITE if os.name == "nt" else 0o600)
        os.chmod(
            manifest_path, stat.S_IREAD | stat.S_IWRITE if os.name == "nt" else 0o600
        )

        connection = sqlite3.connect(database, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys = OFF")
            metadata_values = dict(
                connection.execute(
                    "SELECT singleton, project_id, application_version, "
                    "schema_version, root_identity, lifecycle, "
                    "canonical_authority_json, canonical_authority_digest, "
                    "current_writer_epoch, current_project_commit, "
                    "current_root_digest, transition_head_digest, created_at, "
                    "updated_at FROM workspace_metadata WHERE singleton = 1"
                ).fetchone()
            )
            metadata_ddl = next(
                statement
                for statement in _iter_statements(load_migrations()[0].sql)
                if statement.startswith("CREATE TABLE workspace_metadata ")
            )
            relation_rows = tuple(
                dict(row)
                for row in connection.execute(
                    "SELECT relation_id, source_evidence_id, source_revision, "
                    "target_evidence_id, target_revision, relation_kind, scope_json "
                    "FROM evidence_relation ORDER BY relation_id"
                )
            )
            relation_ddl = next(
                statement
                for statement in _iter_statements(load_migrations()[0].sql)
                if statement.startswith("CREATE TABLE evidence_relation ")
            )
            baseline_table_ddl = {
                table_name: next(
                    statement
                    for statement in _iter_statements(load_migrations()[0].sql)
                    if statement.startswith(f"CREATE TABLE {table_name} ")
                )
                for table_name in (
                    "session_settlement",
                    "outbox_intent",
                    "inbox_receipt",
                )
            }
            connection.execute("BEGIN EXCLUSIVE")
            connection.execute("DROP TABLE attempt_evidence_binding")
            connection.execute("DROP TABLE session_attempt_binding")
            connection.execute("DROP TABLE session_settlement")
            connection.execute("DROP TABLE outbox_intent")
            connection.execute("DROP TABLE inbox_receipt")
            for table_name in (
                "session_settlement",
                "outbox_intent",
                "inbox_receipt",
            ):
                connection.execute(baseline_table_ddl[table_name])
            connection.execute("DROP TABLE card11_campaign_observation")
            connection.execute("DROP TABLE card11_activation_binding")
            connection.execute("DROP TABLE card11_activation_record")
            connection.execute("DROP TABLE card11_capability_consumption")
            connection.execute("DROP TABLE workspace_metadata")
            connection.execute(metadata_ddl)
            metadata_columns = tuple(metadata_values)
            connection.execute(
                "INSERT INTO workspace_metadata ("
                + ", ".join(metadata_columns)
                + ") VALUES ("
                + ", ".join("?" for _ in metadata_columns)
                + ")",
                tuple(metadata_values[column] for column in metadata_columns),
            )
            connection.execute("DROP TABLE evidence_relation")
            connection.execute(relation_ddl)
            relation_columns = (
                "relation_id",
                "source_evidence_id",
                "source_revision",
                "target_evidence_id",
                "target_revision",
                "relation_kind",
                "scope_json",
            )
            connection.executemany(
                "INSERT INTO evidence_relation ("
                + ", ".join(relation_columns)
                + ") VALUES ("
                + ", ".join("?" for _ in relation_columns)
                + ")",
                tuple(
                    tuple(row[column] for column in relation_columns)
                    for row in relation_rows
                ),
            )
            if target_schema_version == 1:
                connection.execute("DROP TABLE alert_acknowledgement")
                connection.execute("DROP TABLE migration_execution")
            connection.execute(
                "DELETE FROM schema_migration WHERE version > ?",
                (target_schema_version,),
            )
            connection.execute(
                "UPDATE workspace_metadata "
                "SET schema_version = ?, application_version = ? WHERE singleton = 1",
                (target_schema_version, "research-workspace-inactive-v1"),
            )
            connection.execute(f"PRAGMA user_version = {target_schema_version}")
            connection.execute("COMMIT")
            connection.execute("PRAGMA foreign_keys = ON")
            object_sha256 = schema_object_digest(connection)
            metadata = connection.execute(
                "SELECT * FROM workspace_metadata WHERE singleton = 1"
            ).fetchone()
            revision_count = sum(
                int(
                    connection.execute(
                        f"SELECT COUNT(*) FROM {kind}_revision"
                    ).fetchone()[0]
                )
                for kind in (
                    "mission",
                    "branch",
                    "strategy",
                    "context",
                    "session",
                    "candidate",
                )
            )
            command_count = int(
                connection.execute("SELECT COUNT(*) FROM command_result").fetchone()[0]
            )
            journal_count = int(
                connection.execute(
                    "SELECT COUNT(*) FROM transition_journal"
                ).fetchone()[0]
            )
        finally:
            connection.close()

        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        history = payload["store"]["migration_history"][:target_schema_version]
        payload["store"]["application_version"] = "research-workspace-inactive-v1"
        payload["store"]["schema_version"] = target_schema_version
        payload["store"]["migration_history"] = history
        payload["store"]["migration_history_sha256"] = digest(
            canonical_json_bytes(history)
        )
        payload["store"]["migration_digest"] = digest(
            canonical_json_bytes(
                [
                    {
                        "version": row["version"],
                        "name": row["name"],
                        "sha256": row["digest_sha256"],
                    }
                    for row in history
                ]
            )
        )
        payload["store"]["schema_object_digest"] = object_sha256
        integrity_payload = {
            "project_id": str(metadata["project_id"]),
            "schema_version": target_schema_version,
            "current_writer_epoch": metadata["current_writer_epoch"],
            "current_project_commit": int(metadata["current_project_commit"]),
            "current_root_digest": str(metadata["current_root_digest"]),
            "transition_head_digest": metadata["transition_head_digest"],
            "revision_count": revision_count,
            "command_count": command_count,
            "journal_count": journal_count,
        }
        payload["store"]["integrity_report_sha256"] = digest(
            canonical_json_bytes(integrity_payload)
        )

        sqlite_raw = database.read_bytes()
        payload["sqlite_sha256"] = digest(sqlite_raw)
        payload["sqlite_length"] = len(sqlite_raw)
        fence_raw = canonical_json_bytes(
            {
                "deletion_directives": payload["deletion_directives"],
                "tombstones": payload["tombstones"],
                "effect": "retrieval_fence_only",
                "automatic_byte_deletion": False,
                "canonical_effect": "none",
            }
        )
        restore_entries = [
            {
                "path": "workspace.sqlite3",
                "sha256": payload["sqlite_sha256"],
                "length": payload["sqlite_length"],
            },
            {
                "path": "deletion_fence.json",
                "sha256": digest(fence_raw),
                "length": len(fence_raw),
            },
            *(
                {
                    "path": item["logical_path"],
                    "sha256": item["sha256"],
                    "length": item["length"],
                }
                for item in payload["evidence_inventory"]
            ),
        ]
        restored_root_sha256 = digest(
            canonical_json_bytes(sorted(restore_entries, key=lambda item: item["path"]))
        )
        restore = payload["restore_test"]
        restore["restored_root_sha256"] = restored_root_sha256
        restore["deletion_fence_sha256"] = digest(fence_raw)
        restore["read_only_seal_sha256"] = digest(
            canonical_json_bytes(
                {
                    "format": "research-workspace-read-only-v1",
                    "lifecycle": RecoveryLifecycle.VERIFIED_READ_ONLY.value,
                    "protected_files": sorted(
                        [
                            "workspace.sqlite3",
                            "deletion_fence.json",
                            *(
                                item["logical_path"]
                                for item in payload["evidence_inventory"]
                            ),
                        ]
                    ),
                    "protected_root_sha256": restored_root_sha256,
                    "writable": False,
                    "mission_auto_resume": False,
                    "canonical_effect": "none",
                }
            )
        )
        restore_body = {
            key: value for key, value in restore.items() if key != "receipt_sha256"
        }
        restore["receipt_sha256"] = digest(canonical_json_bytes(restore_body))
        manifest_body = {
            key: value for key, value in payload.items() if key != "manifest_sha256"
        }
        payload["manifest_sha256"] = digest(canonical_json_bytes(manifest_body))
        manifest_path.write_bytes(canonical_json_bytes(payload))
        _protect_closed_tree(backup.path)
        return verify_backup_set(backup.path)

    def _create_v2_backup(self):
        return self._downgrade_current_backup(2)

    def _downgrade_backup_to_v1(self):
        return self._downgrade_current_backup(1)

    def _plan(self, backup):
        return prepare_offline_migration(
            backup=backup,
            target_schema_version=3,
            lifecycle=RecoveryLifecycle.OFFLINE,
        )

    def _crash(
        self,
        *,
        backup,
        migration_id: str,
        crash_point: str,
    ) -> subprocess.CompletedProcess[str]:
        environment = dict(os.environ)
        environment[_CRASH_WORKER_ENV] = json.dumps(
            {
                "backup_path": str(backup.path),
                "source_commit": backup.manifest.canonical.source_commit,
                "migration_id": migration_id,
                "crash_point": crash_point,
            }
        )
        completed = subprocess.run(
            [sys.executable, str(Path(__file__).resolve())],
            cwd=PACKAGE_ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(
            completed.returncode,
            86,
            f"crash worker did not stop at {crash_point}: "
            f"stdout={completed.stdout!r} stderr={completed.stderr!r}",
        )
        return completed

    def _artifact(self, migration_id: str) -> Path:
        return self.paths.recovery / f"migration-{migration_id}"

    def _assert_no_effect_state(self, artifact: Path) -> dict:
        state = json.loads(
            (artifact / "migration_state.json").read_text(encoding="utf-8")
        )
        self.assertFalse(state["selected_live_root"])
        self.assertFalse(state["mission_auto_resume"])
        self.assertEqual(state["canonical_effect"], "none")
        return state

    def test_v2_to_v3_preserves_existing_relations_and_expands_only_the_closed_kind(self) -> None:
        backup = self._create_v2_backup()
        source_before = (backup.path / "workspace.sqlite3").read_bytes()
        self.assertEqual(backup.manifest.store.schema_version, 2)
        query = (
            "SELECT relation_id, source_evidence_id, source_revision, "
            "target_evidence_id, target_revision, relation_kind, scope_json "
            "FROM evidence_relation ORDER BY relation_id"
        )
        with closing(sqlite3.connect(backup.path / "workspace.sqlite3")) as connection:
            before_rows = tuple(connection.execute(query))
            before_sql = str(
                connection.execute(
                    "SELECT sql FROM sqlite_master "
                    "WHERE type='table' AND name='evidence_relation'"
                ).fetchone()[0]
            )
        self.assertEqual(len(before_rows), 1)
        self.assertNotIn("resolution_requirement", before_sql)

        plan = prepare_offline_migration(
            backup=backup,
            target_schema_version=3,
            lifecycle=RecoveryLifecycle.OFFLINE,
        )
        result = execute_offline_migration(
            plan=plan,
            backup=backup,
            migration_id="v2-to-v3-resolution-requirement",
            actor="test.migration",
        )

        self.assertEqual(result.target_schema_version, 3)
        self.assertEqual(result.migration_history_count, 3)
        self.assertFalse(result.selected_live_root)
        self.assertFalse(result.mission_auto_resume)
        self.assertEqual(result.canonical_effect, "none")
        with closing(sqlite3.connect(result.database)) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 3)
            after_rows = tuple(connection.execute(query))
            after_sql = str(
                connection.execute(
                    "SELECT sql FROM sqlite_master "
                    "WHERE type='table' AND name='evidence_relation'"
                ).fetchone()[0]
            )
            metadata = connection.execute(
                "SELECT schema_version, application_version "
                "FROM workspace_metadata WHERE singleton=1"
            ).fetchone()
        self.assertEqual(after_rows, before_rows)
        self.assertIn("resolution_requirement", after_sql)
        self.assertEqual(tuple(metadata), (3, APPLICATION_VERSION))
        self.assertEqual((backup.path / "workspace.sqlite3").read_bytes(), source_before)
        self._assert_no_effect_state(result.artifact)

    def test_v1_to_v2_remains_a_valid_explicit_historical_target(self) -> None:
        backup = self._downgrade_backup_to_v1()
        source_before = (backup.path / "workspace.sqlite3").read_bytes()
        plan = prepare_offline_migration(
            backup=backup,
            target_schema_version=2,
            lifecycle=RecoveryLifecycle.OFFLINE,
        )

        result = execute_offline_migration(
            plan=plan,
            backup=backup,
            migration_id="v1-to-v2-historical-target",
            actor="test.migration",
        )

        self.assertEqual(result.target_schema_version, 2)
        self.assertEqual(result.migration_history_count, 2)
        with closing(sqlite3.connect(result.database)) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM schema_migration").fetchone()[0],
                2,
            )
            self.assertIsNotNone(
                connection.execute(
                    "SELECT 1 FROM sqlite_master "
                    "WHERE type='table' AND name='migration_execution'"
                ).fetchone()
            )
            self.assertIsNone(
                connection.execute(
                    "SELECT 1 FROM sqlite_master "
                    "WHERE type='table' AND name='card11_activation_record'"
                ).fetchone()
            )
        self.assertEqual((backup.path / "workspace.sqlite3").read_bytes(), source_before)
        self._assert_no_effect_state(result.artifact)

    def test_fault_rolls_back_exact_v1_and_successful_retry_advances_once(self) -> None:
        backup = self._downgrade_backup_to_v1()
        source_before = (backup.path / "workspace.sqlite3").read_bytes()
        plan = prepare_offline_migration(
            backup=backup,
            target_schema_version=3,
            lifecycle=RecoveryLifecycle.OFFLINE,
        )
        fault_seen: list[tuple[str, dict]] = []
        observer = CaptureWorkspaceObserver()

        def fail_after_initial_ddl(point, details):
            fault_seen.append((point, dict(details)))
            if point == "after_migration_statement" and details["statement_index"] == 1:
                raise RuntimeError("injected after initial DDL")

        with self.assertRaises(MigrationExecutionError) as captured:
            execute_offline_migration(
                plan=plan,
                backup=backup,
                migration_id="v1-to-v3",
                actor="test.migration",
                fault_hook=fail_after_initial_ddl,
                observer=observer,
                observation_environment=ObservationEnvironment.CI,
            )
        self.assertEqual(captured.exception.code, "migration_execution_failed")
        self.assertIn(
            "after_migration_statement", tuple(item[0] for item in fault_seen)
        )
        artifact = captured.exception.artifact
        assert artifact is not None
        failed = json.loads(
            (artifact / "attempt-0001.outcome.json").read_text(encoding="utf-8")
        )
        self.assertTrue(failed["rollback_exact"])
        self.assertEqual(failed["pre_logical_sha256"], failed["post_logical_sha256"])
        self.assertEqual(failed["schema_version"], 1)
        with closing(sqlite3.connect(artifact / "workspace.sqlite3")) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM schema_migration").fetchone()[
                    0
                ],
                1,
            )
            self.assertIsNone(
                connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='migration_execution'"
                ).fetchone()
            )
            self.assertEqual(
                connection.execute(
                    "SELECT schema_version FROM workspace_metadata WHERE singleton=1"
                ).fetchone()[0],
                1,
            )
        self.assertEqual(
            (backup.path / "workspace.sqlite3").read_bytes(), source_before
        )

        result = execute_offline_migration(
            plan=plan,
            backup=backup,
            migration_id="v1-to-v3",
            actor="test.migration",
            observer=observer,
            observation_environment=ObservationEnvironment.CI,
        )
        self.assertEqual(result.attempt_id, "v1-to-v3.attempt.0002")
        self.assertEqual(result.lifecycle, RecoveryLifecycle.VERIFIED_READ_ONLY)
        self.assertFalse(result.selected_live_root)
        self.assertFalse(result.mission_auto_resume)
        self.assertEqual(result.canonical_effect, "none")
        self.assertNotEqual(result.pre_logical_sha256, result.post_logical_sha256)
        self.assertEqual(result.migration_history_count, 3)
        state = json.loads(
            (artifact / "migration_state.json").read_text(encoding="utf-8")
        )
        self.assertEqual(state["status"], "passed")
        self.assertEqual(state["attempt_count"], 2)
        self.assertFalse(state["selected_live_root"])
        self.assertEqual(
            sorted(item.name for item in artifact.glob("attempt-*.json")),
            [
                "attempt-0001.outcome.json",
                "attempt-0001.started.json",
                "attempt-0002.outcome.json",
                "attempt-0002.started.json",
            ],
        )
        uri = f"{result.database.resolve().as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 3)
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM schema_migration").fetchone()[
                    0
                ],
                3,
            )
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM migration_execution"
                ).fetchone()[0],
                1,
            )
            marker = connection.execute("SELECT * FROM migration_execution").fetchone()
            self.assertEqual(marker[1], result.attempt_id)
            self.assertEqual(marker[10], "none")
            self.assertEqual(
                connection.execute(
                    "SELECT schema_version FROM workspace_metadata WHERE singleton=1"
                ).fetchone()[0],
                3,
            )
        with self.assertRaises(MigrationExecutionError) as replay:
            execute_offline_migration(
                plan=plan,
                backup=backup,
                migration_id="v1-to-v3",
                actor="test.migration",
            )
        self.assertEqual(replay.exception.code, "migration_already_succeeded")
        self.assertEqual(
            (backup.path / "workspace.sqlite3").read_bytes(), source_before
        )
        migration_events = tuple(
            event
            for event in observer.events
            if event.kind is EventKind.MIGRATION_CHANGED
        )
        self.assertEqual(
            tuple(event.attributes["status"] for event in migration_events),
            ("started", "failed", "started", "passed"),
        )
        self.assertTrue(
            all(
                event.environment is ObservationEnvironment.CI
                for event in migration_events
            )
        )

    def test_process_exit_releases_external_lease_for_exact_retry(self) -> None:
        backup = self._downgrade_backup_to_v1()
        source_before = (backup.path / "workspace.sqlite3").read_bytes()
        migration_id = "crash-after-lease"
        self._crash(
            backup=backup,
            migration_id=migration_id,
            crash_point="after_lock_acquired",
        )
        artifact = self._artifact(migration_id)
        self.assertFalse(artifact.exists())
        lock_path = self.paths.recovery / f".migration-{migration_id}.executor.lock"
        self.assertTrue(lock_path.is_file())

        result = execute_offline_migration(
            plan=self._plan(backup),
            backup=backup,
            migration_id=migration_id,
            actor="test.restart",
        )
        self.assertEqual(result.attempt_id, f"{migration_id}.attempt.0001")
        self.assertEqual(self._assert_no_effect_state(artifact)["status"], "passed")
        self.assertEqual(
            (backup.path / "workspace.sqlite3").read_bytes(), source_before
        )

    def test_process_exit_before_atomic_publication_discards_staged_initialization(
        self,
    ) -> None:
        backup = self._downgrade_backup_to_v1()
        migration_id = "crash-before-publication"
        self._crash(
            backup=backup,
            migration_id=migration_id,
            crash_point="after_initial_state_fsynced",
        )
        artifact = self._artifact(migration_id)
        self.assertFalse(artifact.exists())
        self.assertEqual(
            len(tuple(self.paths.recovery.glob(f".stage-migration-{migration_id}-*"))),
            1,
        )

        result = execute_offline_migration(
            plan=self._plan(backup),
            backup=backup,
            migration_id=migration_id,
            actor="test.restart",
        )
        self.assertEqual(result.attempt_id, f"{migration_id}.attempt.0001")
        self.assertFalse(
            tuple(self.paths.recovery.glob(f".stage-migration-{migration_id}-*"))
        )
        self.assertEqual(self._assert_no_effect_state(artifact)["status"], "passed")

    def test_process_exit_before_commit_retries_only_after_exact_source_reconciliation(
        self,
    ) -> None:
        backup = self._downgrade_backup_to_v1()
        migration_id = "crash-before-commit"
        self._crash(
            backup=backup,
            migration_id=migration_id,
            crash_point="before_migration_commit",
        )
        artifact = self._artifact(migration_id)
        self.assertTrue((artifact / "attempt-0001.started.json").is_file())
        self.assertFalse((artifact / "attempt-0001.outcome.json").exists())

        result = execute_offline_migration(
            plan=self._plan(backup),
            backup=backup,
            migration_id=migration_id,
            actor="test.restart",
        )
        self.assertEqual(result.attempt_id, f"{migration_id}.attempt.0002")
        interrupted = json.loads(
            (artifact / "attempt-0001.outcome.json").read_text(encoding="utf-8")
        )
        self.assertEqual(interrupted["status"], "interrupted_before_commit")
        self.assertTrue(interrupted["rollback_exact"])
        self.assertEqual(
            interrupted["pre_logical_sha256"], interrupted["post_logical_sha256"]
        )
        state = self._assert_no_effect_state(artifact)
        self.assertEqual(state["status"], "passed")
        self.assertEqual(state["attempt_count"], 2)

    def test_process_exit_after_commit_forward_finalizes_without_rerunning_sql(
        self,
    ) -> None:
        backup = self._downgrade_backup_to_v1()
        migration_id = "crash-after-commit"
        self._crash(
            backup=backup,
            migration_id=migration_id,
            crash_point="after_migration_commit",
        )
        artifact = self._artifact(migration_id)
        self.assertFalse((artifact / "attempt-0001.outcome.json").exists())

        result = execute_offline_migration(
            plan=self._plan(backup),
            backup=backup,
            migration_id=migration_id,
            actor="test.restart",
        )
        self.assertEqual(result.attempt_id, f"{migration_id}.attempt.0001")
        self.assertEqual(self._assert_no_effect_state(artifact)["attempt_count"], 1)
        with closing(sqlite3.connect(result.database)) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM schema_migration").fetchone()[
                    0
                ],
                3,
            )
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM migration_execution"
                ).fetchone()[0],
                1,
            )

    def test_process_exit_after_outcome_repairs_state_from_commit_witness(self) -> None:
        backup = self._downgrade_backup_to_v1()
        migration_id = "crash-after-outcome"
        self._crash(
            backup=backup,
            migration_id=migration_id,
            crash_point="after_migration_outcome",
        )
        artifact = self._artifact(migration_id)
        self.assertEqual(
            json.loads(
                (artifact / "attempt-0001.outcome.json").read_text(encoding="utf-8")
            )["status"],
            "passed",
        )
        self.assertEqual(self._assert_no_effect_state(artifact)["status"], "running")

        result = execute_offline_migration(
            plan=self._plan(backup),
            backup=backup,
            migration_id=migration_id,
            actor="test.restart",
        )
        self.assertEqual(result.attempt_id, f"{migration_id}.attempt.0001")
        state = self._assert_no_effect_state(artifact)
        self.assertEqual(state["status"], "passed")
        self.assertEqual(state["attempt_count"], 1)

    def test_missing_commit_witness_refuses_ambiguous_target_without_retry(
        self,
    ) -> None:
        backup = self._downgrade_backup_to_v1()
        migration_id = "ambiguous-missing-commit-witness"
        self._crash(
            backup=backup,
            migration_id=migration_id,
            crash_point="after_migration_commit",
        )
        artifact = self._artifact(migration_id)
        database = artifact / "workspace.sqlite3"
        with closing(sqlite3.connect(database, isolation_level=None)) as connection:
            connection.execute(
                "DELETE FROM migration_execution WHERE execution_id = ?",
                (f"migration.{migration_id}",),
            )

        with self.assertRaises(MigrationExecutionError) as captured:
            execute_offline_migration(
                plan=self._plan(backup),
                backup=backup,
                migration_id=migration_id,
                actor="test.restart",
            )
        self.assertEqual(captured.exception.code, "migration_reconciliation_required")
        state = self._assert_no_effect_state(artifact)
        self.assertEqual(state["status"], "reconciliation_required")
        self.assertEqual(state["attempt_count"], 1)
        self.assertFalse((artifact / "attempt-0002.started.json").exists())
        with closing(sqlite3.connect(database)) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 3)
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM schema_migration").fetchone()[
                    0
                ],
                3,
            )
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM migration_execution"
                ).fetchone()[0],
                0,
            )

    def test_failing_observer_cannot_change_offline_migration_outcome(self) -> None:
        class FailingObserver:
            def emit_event(self, event):
                raise RuntimeError("observer unavailable")

            def observe_metric(self, sample):
                raise RuntimeError("observer unavailable")

        backup = self._downgrade_backup_to_v1()
        plan = prepare_offline_migration(
            backup=backup,
            target_schema_version=3,
            lifecycle=RecoveryLifecycle.OFFLINE,
        )
        result = execute_offline_migration(
            plan=plan,
            backup=backup,
            migration_id="observer-failure-v1-to-v3",
            actor="test.migration",
            observer=FailingObserver(),
        )
        self.assertEqual(result.target_schema_version, 3)
        self.assertEqual(result.lifecycle, RecoveryLifecycle.VERIFIED_READ_ONLY)
        self.assertTrue(result.database.is_file())


if __name__ == "__main__":
    if _CRASH_WORKER_ENV in os.environ:
        _run_crash_worker()
    unittest.main()
