from __future__ import annotations

import hashlib
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

import research_core.dot6_successor_upgrade as upgrade_module  # noqa: E402
from research_core.canonical_snapshot import load_canonical_snapshot  # noqa: E402
from research_core.dot6_successor_conversion import (  # noqa: E402
    DOT6_MISSION_ID,
    DOT6_OBSOLETE_BRANCH_ID,
    DOT6_OBSOLETE_STRATEGY_ID,
    DOT6_PROJECT_ID,
    DOT6_SOURCE_CONTRACT,
    DOT6_SUCCESSOR_STRATEGY_ID,
    DOT6_TARGET_CONTRACT,
    OPENING_SMOKE_DISCRIMINATOR,
    OPENING_SMOKE_SELECTED_BET,
    OPENING_RESEARCH_HANDOFF_CONDITION,
)
from research_core.evidence_store import BlobRecord, cas_relative_path  # noqa: E402
from research_core.mission_interface import (  # noqa: E402
    MissionInterface,
    MissionInterfaceError,
)
from research_core.mission_frontier import StrategyRevision  # noqa: E402
from research_core.mission_owner import successor_mission_contract  # noqa: E402
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.workspace_paths import (  # noqa: E402
    WorkspacePaths,
    attest_current_principal,
    stable_principal_owner_binding,
)
from research_core.workspace_recovery import BackupSet  # noqa: E402
from research_core.workspace_schema import (  # noqa: E402
    IdentityKind,
    TypedWorkspaceId,
    LEGACY_MISSION_RUNTIME_APPLICATION_VERSION,
    _OfflineMigrationExecution,
    _apply_offline_migration_plan,
    _connect_workspace,
    _iter_statements,
    _offline_migration_capability,
    canonical_payload,
    load_migrations,
    open_snapshot_connection,
)
from research_core.workspace_store import (  # noqa: E402
    _REVISION_DIGEST_COLUMNS,
    _row_digest,
    _verify_historical_schema8_snapshot,
    _workspace_root_digest_for_connection,
    WorkspaceStore,
    StaleCommandError,
)


SOURCE_RELEASE = "a" * 40
TARGET_RELEASE = "b" * 40
OTHER_TARGET_RELEASE = "c" * 40
CREATED_AT = "2026-08-24T00:00:00Z"


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _history_digest(connection: sqlite3.Connection) -> str:
    payload = [
        {
            "version": int(row["version"]),
            "name": str(row["name"]),
            "digest_sha256": str(row["digest_sha256"]),
            "applied_at": str(row["applied_at"]),
        }
        for row in connection.execute(
            "SELECT version, name, digest_sha256, applied_at "
            "FROM schema_migration ORDER BY version"
        )
    ]
    return _digest(canonical_json_bytes(payload))


class Dot6SuccessorUpgradeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.paths = WorkspacePaths.from_root(
            Path(self.temporary.name) / "workspace"
        )
        self.paths.root.mkdir()
        for directory in (
            self.paths.cas_sha256,
            self.paths.staging,
            self.paths.backups,
            self.paths.recovery,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        self.paths = WorkspacePaths.from_root(self.paths.root)
        self._create_schema8_source()
        self.backup = self._copy_fake_verified_backup()
        backup_connection = sqlite3.connect(
            self.backup.path / self.backup.manifest.sqlite_relative_path
        )
        backup_connection.row_factory = sqlite3.Row
        try:
            backup_metadata = backup_connection.execute(
                "SELECT canonical_authority_json, canonical_authority_digest "
                "FROM workspace_metadata WHERE singleton = 1"
            ).fetchone()
            self.legacy_authority_json = str(backup_metadata["canonical_authority_json"])
            self.legacy_authority_digest = str(
                backup_metadata["canonical_authority_digest"]
            )
        finally:
            backup_connection.close()

    def _insert_owner_revision(
        self,
        connection: sqlite3.Connection,
        *,
        kind: str,
        object_id: str,
        payload: dict[str, object],
    ) -> None:
        payload_value = canonical_payload(payload)
        values = {
            "object_id": object_id,
            "revision": 1,
            "payload_json": payload_value.text,
            "payload_digest": payload_value.sha256,
            "predecessor_revision": None,
            "created_actor": "test.dot6.source",
            "created_session_id": None,
            "created_evidence_id": None,
            "authorization_json": "{}",
            "terminal_history_json": "{}",
            "created_at": CREATED_AT,
        }
        table = f"{kind}_revision"
        connection.execute(
            f"INSERT INTO {table}("
            + ", ".join(_REVISION_DIGEST_COLUMNS)
            + ", row_digest) VALUES ("
            + ", ".join("?" for _ in range(len(_REVISION_DIGEST_COLUMNS) + 1))
            + ")",
            (
                *(values[column] for column in _REVISION_DIGEST_COLUMNS),
                _row_digest(table, values),
            ),
        )
        connection.execute(
            f"INSERT INTO {kind}_head(object_id, revision, payload_digest, "
            "project_commit_no) VALUES (?, 1, ?, 0)",
            (object_id, payload_value.sha256),
        )

    def _create_schema8_source(
        self,
        *,
        paths: WorkspacePaths | None = None,
        direct: bool = False,
    ) -> None:
        paths = self.paths if paths is None else paths
        source_schema_version = 8 if direct else 6
        source_root_digest_version = 4 if direct else 3
        connection = _connect_workspace(paths.database)
        try:
            connection.execute("PRAGMA foreign_keys = OFF")
            for migration in load_migrations()[:source_schema_version]:
                for statement in _iter_statements(migration.sql):
                    connection.execute(statement)
                connection.execute(
                    "INSERT INTO schema_migration(version, name, digest_sha256, applied_at) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        migration.version,
                        migration.name,
                        migration.digest_sha256,
                        CREATED_AT,
                    ),
                )
            authority_value = canonical_payload(
                {
                    "source_class": "live_canonical",
                    "canonical_state_path": "legacy/research_state.json",
                    "canonical_state_sha256": "1" * 64,
                    "canonical_schema_version": 2,
                    "validation_contract_sha256": "2" * 64,
                    "campaign_path": None,
                    "campaign_sha256": None,
                    "protocol_path": None,
                    "protocol_sha256": None,
                    "state_schema_path": "legacy/research_state.schema.json",
                    "state_schema_sha256": "3" * 64,
                    "workbench_schema_path": None,
                    "workbench_schema_sha256": None,
                    "architecture_sha256": "4" * 64,
                    "contracts_sha256": "5" * 64,
                    "status_sha256": "6" * 64,
                    "testing_sha256": "7" * 64,
                    "workbench_sha256": None,
                    "workbench_record_revisions": [],
                    "renderer_contract_version": None,
                    "source_commit": None,
                }
            )
            authority_digest = authority_value.sha256
            connection.execute(
                "INSERT INTO workspace_metadata(singleton, project_id, "
                "application_version, schema_version, root_identity, lifecycle, "
                "canonical_authority_json, canonical_authority_digest, "
                "current_writer_epoch, current_project_commit, current_root_digest, "
                "transition_head_digest, created_at, updated_at, operating_mode, "
                "root_digest_version) VALUES (1, ?, ?, ?, ?, 'quiesced', ?, ?, "
                "NULL, 0, ?, NULL, ?, ?, 'mission_runtime', ?)",
                (
                    DOT6_PROJECT_ID,
                    LEGACY_MISSION_RUNTIME_APPLICATION_VERSION,
                    source_schema_version,
                    paths.root_identity,
                    authority_value.text,
                    authority_digest,
                    "0" * 64,
                    CREATED_AT,
                    CREATED_AT,
                    source_root_digest_version,
                ),
            )
            # This source deliberately lacks successor purpose/policy fields.
            # Their target meaning belongs to the converter's shared Mission
            # contract builder, never to this storage path.
            self._insert_owner_revision(
                connection,
                kind="mission",
                object_id=DOT6_MISSION_ID,
                payload={
                    "mission_id": DOT6_MISSION_ID,
                    "revision": 1,
                    "project_id": DOT6_PROJECT_ID,
                    "coordination_epoch": "epoch.rh.autonomous.6",
                    "authorization_id": "authorization.rh.runtime.6",
                    "control_revision": 2,
                    "lifecycle": "active",
                    "fence_reason": None,
                    "fenced_at": None,
                    "autonomous": True,
                    "effective": True,
                    "strategy_ids": [DOT6_OBSOLETE_STRATEGY_ID],
                    "unresolved_decision_bundle_ceiling": 16,
                },
            )
            self._insert_owner_revision(
                connection,
                kind="branch",
                object_id=DOT6_OBSOLETE_BRANCH_ID,
                payload={
                    "branch_id": DOT6_OBSOLETE_BRANCH_ID,
                    "mission_id": DOT6_MISSION_ID,
                    "revision": 1,
                    "placeholder": True,
                },
            )
            self._insert_owner_revision(
                connection,
                kind="strategy",
                object_id=DOT6_OBSOLETE_STRATEGY_ID,
                payload={
                    "strategy_id": DOT6_OBSOLETE_STRATEGY_ID,
                    "mission_id": DOT6_MISSION_ID,
                    "revision": 1,
                    "placeholder": True,
                },
            )
            root = _workspace_root_digest_for_connection(
                connection,
                project_id=DOT6_PROJECT_ID,
                canonical_authority_digest=authority_digest,
                root_digest_version=source_root_digest_version,
                operating_mode="mission_runtime",
            )
            connection.execute(
                "UPDATE workspace_metadata SET current_root_digest = ? WHERE singleton = 1",
                (root,),
            )
            connection.execute(
                "INSERT INTO project_commit(commit_no, project_id, root_digest, "
                "canonical_authority_digest, transition_head_digest, command_id, "
                "created_by, created_at) VALUES (0, ?, ?, ?, NULL, NULL, ?, ?)",
                (DOT6_PROJECT_ID, root, authority_digest, "test.dot6.source", CREATED_AT),
            )
            connection.execute(f"PRAGMA user_version = {source_schema_version}")
            connection.execute("PRAGMA foreign_keys = ON")

            if not direct:
                self._migrate_one(connection, source=6, target=7)
                self._migrate_one(connection, source=7, target=8)
        finally:
            connection.close()

    def _migrate_one(
        self,
        connection: sqlite3.Connection,
        *,
        source: int,
        target: int,
    ) -> None:
        migration = load_migrations()[target - 1]
        execution = _OfflineMigrationExecution(
            execution_id=f"migration.dot6-fixture.{source}-to-{target}",
            attempt_id=f"dot6-fixture.{source}-to-{target}.attempt.1",
            source_schema_version=source,
            target_schema_version=target,
            verified_backup_manifest_sha256=_digest(
                f"backup.{source}".encode("utf-8")
            ),
            applied_history_sha256=_history_digest(connection),
            plan_sha256=_digest(f"plan.{source}-to-{target}".encode("utf-8")),
            started_at=CREATED_AT,
            completed_at=CREATED_AT,
        )
        capability = _offline_migration_capability(
            self.paths.database,
            root_identity=self.paths.root_identity,
        )
        _apply_offline_migration_plan(
            connection,
            pending_migrations=(
                (migration.version, migration.name, migration.digest_sha256),
            ),
            execution=execution,
            capability=capability,
        )

    def _append_schema8_blob_journal(
        self,
        *,
        paths: WorkspacePaths | None = None,
    ) -> BlobRecord:
        paths = self.paths if paths is None else paths
        payload = b"faithful schema8 root4 historical blob\n"
        sha256 = _digest(payload)
        logical_path = cas_relative_path(sha256)
        blob_path = paths.root / logical_path
        blob_path.parent.mkdir(parents=True, exist_ok=True)
        blob_path.write_bytes(payload)
        record = BlobRecord(
            sha256=sha256,
            length=len(payload),
            media_type="text/plain",
            encoding="utf-8",
            logical_path=logical_path,
            availability_state="verified_available",
            first_verified_at=CREATED_AT,
            last_verified_at=CREATED_AT,
        )
        command_id = "test.schema8-root4.blob-commit"
        command_kind = "commit_historical_blob"
        actor = "test.dot6.source"
        request = canonical_payload(
            {"command_id": command_id, "blob_sha256": sha256}
        )
        empty = canonical_payload([])
        authorization = canonical_payload({})
        blob_values = {
            "sha256": record.sha256,
            "byte_length": record.length,
            "media_type": record.media_type,
            "encoding": record.encoding,
            "integrity_state": record.integrity_state,
            "availability_state": record.availability_state,
            "logical_cas_path": record.logical_path,
            "first_verified_at": record.first_verified_at,
            "last_verified_at": record.last_verified_at,
            "quarantine_state": record.quarantine_state,
        }
        auxiliary = canonical_payload(
            [
                {
                    "table": "blob",
                    "primary_key": {"sha256": sha256},
                    "row_digest": _row_digest("blob", blob_values),
                }
            ]
        )
        connection = _connect_workspace(paths.database)
        try:
            connection.execute("BEGIN IMMEDIATE")
            metadata = connection.execute(
                "SELECT * FROM workspace_metadata WHERE singleton = 1"
            ).fetchone()
            assert metadata is not None
            if (
                int(metadata["schema_version"]) != 8
                or int(metadata["root_digest_version"]) != 4
            ):
                raise AssertionError("historical Blob fixture requires schema8/root4")
            project_commit = int(metadata["current_project_commit"]) + 1
            writer_predecessor = int(
                connection.execute(
                    "SELECT COALESCE(MAX(epoch), 0) FROM writer_epoch"
                ).fetchone()[0]
            )
            writer_epoch = writer_predecessor + 1
            sequence_no = int(
                connection.execute(
                    "SELECT COALESCE(MAX(sequence_no), 0) + 1 FROM transition_journal"
                ).fetchone()[0]
            )
            writer_values = {
                "epoch": writer_epoch,
                "project_id": DOT6_PROJECT_ID,
                "owner": actor,
                "lifecycle": "quiesced",
                "creation_basis": command_id,
                "predecessor_epoch": writer_predecessor or None,
                "takeover_evidence_json": None,
                "created_at": CREATED_AT,
                "closed_at": CREATED_AT,
            }
            connection.execute(
                "INSERT INTO writer_epoch(epoch, project_id, owner, lifecycle, "
                "creation_basis, predecessor_epoch, takeover_evidence_json, "
                "created_at, closed_at, row_digest) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*writer_values.values(), _row_digest("writer_epoch", writer_values)),
            )
            connection.execute(
                "INSERT INTO blob(sha256, byte_length, media_type, encoding, "
                "integrity_state, availability_state, logical_cas_path, "
                "first_verified_at, last_verified_at, quarantine_state) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                tuple(blob_values.values()),
            )
            root_digest = _workspace_root_digest_for_connection(
                connection,
                project_id=DOT6_PROJECT_ID,
                canonical_authority_digest=str(
                    metadata["canonical_authority_digest"]
                ),
                root_digest_version=4,
                operating_mode="mission_runtime",
            )
            transition_body = {
                "sequence_no": sequence_no,
                "project_id": DOT6_PROJECT_ID,
                "project_commit_no": project_commit,
                "command_id": command_id,
                "command_kind": command_kind,
                "request_digest": request.sha256,
                "actor": actor,
                "writer_epoch": writer_epoch,
                "changed_heads": [],
                "auxiliary_writes_digest": auxiliary.sha256,
                "evidence_head_advances_digest": empty.sha256,
                "authorization_digest": authorization.sha256,
                "canonical_effect": "none",
                "predecessor_digest": metadata["transition_head_digest"],
                "created_at": CREATED_AT,
            }
            transition_digest = canonical_payload(transition_body).sha256
            connection.execute(
                "INSERT INTO project_commit(commit_no, project_id, root_digest, "
                "canonical_authority_digest, transition_head_digest, command_id, "
                "created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    project_commit,
                    DOT6_PROJECT_ID,
                    root_digest,
                    str(metadata["canonical_authority_digest"]),
                    transition_digest,
                    command_id,
                    actor,
                    CREATED_AT,
                ),
            )
            connection.execute(
                "INSERT INTO transition_journal(sequence_no, project_id, "
                "project_commit_no, command_id, command_kind, request_digest, actor, "
                "writer_epoch, changed_heads_json, auxiliary_writes_json, "
                "auxiliary_writes_digest, evidence_head_advances_json, "
                "evidence_head_advances_digest, authorization_json, canonical_effect, "
                "predecessor_digest, digest_sha256, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'none', ?, ?, ?)",
                (
                    sequence_no,
                    DOT6_PROJECT_ID,
                    project_commit,
                    command_id,
                    command_kind,
                    request.sha256,
                    actor,
                    writer_epoch,
                    empty.text,
                    auxiliary.text,
                    auxiliary.sha256,
                    empty.text,
                    empty.sha256,
                    authorization.text,
                    metadata["transition_head_digest"],
                    transition_digest,
                    CREATED_AT,
                ),
            )
            result = canonical_payload(
                {
                    "result": {"blob_sha256": sha256},
                    "project_commit": project_commit,
                    "root_digest": root_digest,
                    "transition_digest": transition_digest,
                    "changed_heads": [],
                    "auxiliary_writes_digest": auxiliary.sha256,
                    "evidence_head_advances_digest": empty.sha256,
                    "auxiliary_write_count": 1,
                    "canonical_effect": "none",
                }
            )
            connection.execute(
                "INSERT INTO command_result(command_id, actor, request_digest, "
                "writer_epoch, result_digest, result_json, project_commit_no, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    command_id,
                    actor,
                    request.sha256,
                    writer_epoch,
                    result.sha256,
                    result.text,
                    project_commit,
                    CREATED_AT,
                ),
            )
            connection.execute(
                "UPDATE workspace_metadata SET current_project_commit = ?, "
                "current_root_digest = ?, transition_head_digest = ?, updated_at = ? "
                "WHERE singleton = 1",
                (project_commit, root_digest, transition_digest, CREATED_AT),
            )
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()
        return record

    def _append_schema8_headless_strategy_revision(self) -> str:
        strategy_id = "strategy.rh.retained-headless-history"
        connection = _connect_workspace(self.paths.database)
        try:
            connection.execute("BEGIN IMMEDIATE")
            metadata = connection.execute(
                "SELECT schema_version, root_digest_version FROM workspace_metadata "
                "WHERE singleton = 1"
            ).fetchone()
            predecessor = connection.execute(
                "SELECT * FROM strategy_revision WHERE object_id = ? AND revision = 1",
                (DOT6_OBSOLETE_STRATEGY_ID,),
            ).fetchone()
            assert metadata is not None and predecessor is not None
            if (
                int(metadata["schema_version"]) != 8
                or int(metadata["root_digest_version"]) != 4
            ):
                raise AssertionError("retained Strategy fixture requires schema8/root4")
            payload_document = upgrade_module.loads_strict_json_object(
                str(predecessor["payload_json"])
            )
            payload_document["strategy_id"] = strategy_id
            payload = canonical_payload(payload_document)
            revision_values = {
                column: predecessor[column] for column in _REVISION_DIGEST_COLUMNS
            }
            revision_values.update(
                {
                    "object_id": strategy_id,
                    "payload_json": payload.text,
                    "payload_digest": payload.sha256,
                    "created_actor": "test.retained-headless-history",
                }
            )
            connection.execute(
                "INSERT INTO strategy_revision("
                + ", ".join(_REVISION_DIGEST_COLUMNS)
                + ", row_digest) VALUES ("
                + ", ".join(
                    "?" for _ in range(len(_REVISION_DIGEST_COLUMNS) + 1)
                )
                + ")",
                (
                    *(
                        revision_values[column]
                        for column in _REVISION_DIGEST_COLUMNS
                    ),
                    _row_digest("strategy_revision", revision_values),
                ),
            )
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()
        return strategy_id

    def _copy_fake_verified_backup(
        self,
        *,
        paths: WorkspacePaths | None = None,
        backup_name: str = "dot6-source",
        evidence_inventory: tuple[BlobRecord, ...] = (),
    ) -> BackupSet:
        paths = self.paths if paths is None else paths
        backup_path = paths.backups / backup_name
        backup_path.mkdir()
        backup_database = backup_path / "workspace.sqlite3"
        source = sqlite3.connect(paths.database)
        target = sqlite3.connect(backup_database)
        try:
            source.backup(target)
            target.execute("PRAGMA journal_mode = DELETE")
        finally:
            target.close()
            source.close()
        connection = sqlite3.connect(paths.database)
        connection.row_factory = sqlite3.Row
        try:
            metadata = connection.execute(
                "SELECT * FROM workspace_metadata WHERE singleton = 1"
            ).fetchone()
            assert metadata is not None
            binding = SimpleNamespace(
                project_id=str(metadata["project_id"]),
                root_identity=str(metadata["root_identity"]),
                schema_version=int(metadata["schema_version"]),
                operating_mode=str(metadata["operating_mode"]),
                root_digest_version=int(metadata["root_digest_version"]),
                current_writer_epoch=metadata["current_writer_epoch"],
                writer_lifecycle=str(metadata["lifecycle"]),
                project_commit_id=int(metadata["current_project_commit"]),
                project_root_digest=str(metadata["current_root_digest"]),
                transition_head=(
                    None
                    if metadata["transition_head_digest"] is None
                    else str(metadata["transition_head_digest"])
                ),
                canonical_authority_digest=str(metadata["canonical_authority_digest"]),
            )
        finally:
            connection.close()
        manifest = SimpleNamespace(
            sqlite_relative_path="workspace.sqlite3",
            store=binding,
            canonical=SimpleNamespace(source_commit=SOURCE_RELEASE),
            manifest_sha256=_digest(b"dot6-source-backup"),
            evidence_inventory=evidence_inventory,
        )
        return BackupSet(path=backup_path, manifest=manifest)

    def _append_schema9_laundered_context_journal(self) -> str:
        """Forge revision 1, then cite revision 2 from a complete later journal."""

        context_id = "context.forged-legacy-prefix"
        command_id = "test.schema9-laundered-context-revision"
        command_kind = "commit_context_revision"
        actor = "test.forged-prefix"
        request = canonical_payload(
            {"command_id": command_id, "context_id": context_id}
        )
        changed_heads = canonical_payload([f"context:{context_id}@2"])
        empty = canonical_payload([])
        authorization = canonical_payload({})
        connection = _connect_workspace(self.paths.database)
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("PRAGMA defer_foreign_keys = ON")
            metadata = connection.execute(
                "SELECT * FROM workspace_metadata WHERE singleton = 1"
            ).fetchone()
            assert metadata is not None
            if (
                int(metadata["schema_version"]) != 9
                or int(metadata["root_digest_version"]) != 5
            ):
                raise AssertionError("laundered Context fixture requires schema9/root5")
            project_commit = int(metadata["current_project_commit"]) + 1
            for revision in (1, 2):
                payload = canonical_payload(
                    {
                        "schema_version": 1,
                        "kind": "context_manifest",
                        "project_id": DOT6_PROJECT_ID,
                        "mission_id": DOT6_MISSION_ID,
                        "context_id": context_id,
                        "fixture_revision": revision,
                    }
                )
                revision_values = {
                    "object_id": context_id,
                    "revision": revision,
                    "payload_json": payload.text,
                    "payload_digest": payload.sha256,
                    "predecessor_revision": None if revision == 1 else 1,
                    "created_actor": actor,
                    "created_session_id": None,
                    "created_evidence_id": None,
                    "authorization_json": "{}",
                    "terminal_history_json": "{}",
                    "created_at": CREATED_AT,
                }
                connection.execute(
                    "INSERT INTO context_revision("
                    + ", ".join(_REVISION_DIGEST_COLUMNS)
                    + ", row_digest) VALUES ("
                    + ", ".join(
                        "?" for _ in range(len(_REVISION_DIGEST_COLUMNS) + 1)
                    )
                    + ")",
                    (
                        *(
                            revision_values[column]
                            for column in _REVISION_DIGEST_COLUMNS
                        ),
                        _row_digest("context_revision", revision_values),
                    ),
                )
            latest_payload_digest = str(
                connection.execute(
                    "SELECT payload_digest FROM context_revision "
                    "WHERE object_id = ? AND revision = 2",
                    (context_id,),
                ).fetchone()[0]
            )
            connection.execute(
                "INSERT INTO context_head(object_id, revision, payload_digest, "
                "project_commit_no) VALUES (?, 2, ?, ?)",
                (context_id, latest_payload_digest, project_commit),
            )

            writer_predecessor = int(
                connection.execute(
                    "SELECT COALESCE(MAX(epoch), 0) FROM writer_epoch"
                ).fetchone()[0]
            )
            writer_epoch = writer_predecessor + 1
            writer_values = {
                "epoch": writer_epoch,
                "project_id": DOT6_PROJECT_ID,
                "owner": actor,
                "lifecycle": "quiesced",
                "creation_basis": command_id,
                "predecessor_epoch": writer_predecessor or None,
                "takeover_evidence_json": None,
                "created_at": CREATED_AT,
                "closed_at": CREATED_AT,
            }
            connection.execute(
                "INSERT INTO writer_epoch(epoch, project_id, owner, lifecycle, "
                "creation_basis, predecessor_epoch, takeover_evidence_json, "
                "created_at, closed_at, row_digest) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*writer_values.values(), _row_digest("writer_epoch", writer_values)),
            )
            sequence_no = int(
                connection.execute(
                    "SELECT COALESCE(MAX(sequence_no), 0) + 1 FROM transition_journal"
                ).fetchone()[0]
            )
            root_digest = _workspace_root_digest_for_connection(
                connection,
                project_id=DOT6_PROJECT_ID,
                canonical_authority_digest=str(
                    metadata["canonical_authority_digest"]
                ),
                root_digest_version=5,
                operating_mode="mission_runtime",
            )
            transition_body = {
                "sequence_no": sequence_no,
                "project_id": DOT6_PROJECT_ID,
                "project_commit_no": project_commit,
                "command_id": command_id,
                "command_kind": command_kind,
                "request_digest": request.sha256,
                "actor": actor,
                "writer_epoch": writer_epoch,
                "changed_heads": [f"context:{context_id}@2"],
                "auxiliary_writes_digest": empty.sha256,
                "evidence_head_advances_digest": empty.sha256,
                "authorization_digest": authorization.sha256,
                "canonical_effect": "none",
                "predecessor_digest": metadata["transition_head_digest"],
                "created_at": CREATED_AT,
            }
            transition_digest = canonical_payload(transition_body).sha256
            connection.execute(
                "INSERT INTO project_commit(commit_no, project_id, root_digest, "
                "canonical_authority_digest, transition_head_digest, command_id, "
                "created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    project_commit,
                    DOT6_PROJECT_ID,
                    root_digest,
                    str(metadata["canonical_authority_digest"]),
                    transition_digest,
                    command_id,
                    actor,
                    CREATED_AT,
                ),
            )
            connection.execute(
                "INSERT INTO transition_journal(sequence_no, project_id, "
                "project_commit_no, command_id, command_kind, request_digest, actor, "
                "writer_epoch, changed_heads_json, auxiliary_writes_json, "
                "auxiliary_writes_digest, evidence_head_advances_json, "
                "evidence_head_advances_digest, authorization_json, canonical_effect, "
                "predecessor_digest, digest_sha256, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'none', ?, ?, ?)",
                (
                    sequence_no,
                    DOT6_PROJECT_ID,
                    project_commit,
                    command_id,
                    command_kind,
                    request.sha256,
                    actor,
                    writer_epoch,
                    changed_heads.text,
                    empty.text,
                    empty.sha256,
                    empty.text,
                    empty.sha256,
                    authorization.text,
                    metadata["transition_head_digest"],
                    transition_digest,
                    CREATED_AT,
                ),
            )
            result = canonical_payload(
                {
                    "result": {"context_id": context_id, "revision": 2},
                    "project_commit": project_commit,
                    "root_digest": root_digest,
                    "transition_digest": transition_digest,
                    "changed_heads": [f"context:{context_id}@2"],
                    "auxiliary_writes_digest": empty.sha256,
                    "evidence_head_advances_digest": empty.sha256,
                    "auxiliary_write_count": 0,
                    "canonical_effect": "none",
                }
            )
            connection.execute(
                "INSERT INTO command_result(command_id, actor, request_digest, "
                "writer_epoch, result_digest, result_json, project_commit_no, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    command_id,
                    actor,
                    request.sha256,
                    writer_epoch,
                    result.sha256,
                    result.text,
                    project_commit,
                    CREATED_AT,
                ),
            )
            connection.execute(
                "UPDATE workspace_metadata SET current_project_commit = ?, "
                "current_root_digest = ?, transition_head_digest = ?, updated_at = ? "
                "WHERE singleton = 1",
                (project_commit, root_digest, transition_digest, CREATED_AT),
            )
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()
        return context_id

    def _upgrade(
        self,
        *,
        backup: BackupSet | None = None,
        target_release: str = TARGET_RELEASE,
        fault_hook=None,
    ):
        backup = self.backup if backup is None else backup
        loaded = load_canonical_snapshot(
            REPO_ROOT,
            source_commit=target_release,
        )
        if not loaded.ok or loaded.value is None:
            raise AssertionError(loaded.failure)
        with patch.object(
            upgrade_module,
            "_verify_backup_for_trust_transition",
            side_effect=lambda backup: backup,
        ):
            return upgrade_module.upgrade_dot6_successor_in_place(
                backup=backup,
                source_release=SOURCE_RELEASE,
                target_release=target_release,
                target_canonical_snapshot=loaded.value,
                _clock=lambda: "2026-08-24T01:00:00Z",
                _fault_hook=fault_hook,
            )

    def test_read_only_source_inspection_returns_only_an_exact_live_match(
        self,
    ) -> None:
        with (
            patch.object(
                upgrade_module,
                "_verify_backup_for_trust_transition",
                side_effect=lambda backup: backup,
            ),
            patch.object(
                upgrade_module,
                "_acquire_migration_lease",
                side_effect=AssertionError("inspection must not acquire a lease"),
            ),
        ):
            result = upgrade_module.inspect_exact_live_dot6_successor_source(
                backup=self.backup,
                source_release=SOURCE_RELEASE,
            )

        self.assertEqual(result["match"], "exact_live_schema8_source")
        self.assertEqual(result["mission_id"], DOT6_MISSION_ID)
        self.assertEqual(result["source_release"], SOURCE_RELEASE)
        self.assertEqual(
            result["backup_manifest_sha256"],
            self.backup.manifest.manifest_sha256,
        )
        self.assertEqual(result["schema_version"], 8)
        self.assertEqual(result["root_digest_version"], 4)
        self.assertEqual(
            result["project_root_digest"],
            self.backup.manifest.store.project_root_digest,
        )

    def test_receipt_free_schema8_source_inspects_and_upgrades(
        self,
    ) -> None:
        direct_paths = WorkspacePaths.from_root(
            Path(self.temporary.name) / "direct-workspace"
        )
        direct_paths.root.mkdir()
        for directory in (
            direct_paths.cas_sha256,
            direct_paths.staging,
            direct_paths.backups,
            direct_paths.recovery,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        direct_paths = WorkspacePaths.from_root(direct_paths.root)
        self._create_schema8_source(paths=direct_paths, direct=True)
        backup = self._copy_fake_verified_backup(
            paths=direct_paths,
            backup_name="direct-schema8-source",
        )
        backup_connection = open_snapshot_connection(
            backup.path / backup.manifest.sqlite_relative_path
        )
        try:
            self.assertEqual(
                _verify_historical_schema8_snapshot(backup_connection).schema_version,
                8,
            )
        finally:
            backup_connection.close()

        connection = sqlite3.connect(direct_paths.database)
        connection.row_factory = sqlite3.Row
        try:
            self.assertEqual(
                tuple(
                    (int(row["version"]), str(row["applied_at"]))
                    for row in connection.execute(
                        "SELECT version, applied_at FROM schema_migration ORDER BY version"
                    )
                ),
                tuple((version, CREATED_AT) for version in range(1, 9)),
            )
            self.assertEqual(
                tuple(
                    connection.execute(
                        "SELECT "
                        "(SELECT COUNT(*) FROM migration_execution), "
                        "(SELECT COUNT(*) FROM writer_epoch), "
                        "(SELECT COUNT(*) FROM transition_journal)"
                    ).fetchone()
                ),
                (0, 0, 0),
            )
        finally:
            connection.close()

        with patch.object(
            upgrade_module,
            "_verify_backup_for_trust_transition",
            side_effect=lambda candidate: candidate,
        ):
            inspection = upgrade_module.inspect_exact_live_dot6_successor_source(
                backup=backup,
                source_release=SOURCE_RELEASE,
            )
        self.assertEqual(inspection["match"], "exact_live_schema8_source")
        self.assertEqual(inspection["project_commit"], 0)

        result = self._upgrade(backup=backup)
        self.assertEqual(result.command_id, upgrade_module.UPGRADE_COMMAND_ID)
        self.assertEqual(result.mission_id, DOT6_MISSION_ID)
        connection = sqlite3.connect(direct_paths.database)
        try:
            metadata = connection.execute(
                "SELECT schema_version, root_digest_version "
                "FROM workspace_metadata WHERE singleton = 1"
            ).fetchone()
            self.assertEqual(tuple(metadata), (9, 5))
            self.assertEqual(
                int(
                    connection.execute(
                        "SELECT COUNT(*) FROM migration_execution "
                        "WHERE target_schema_version = 8"
                    ).fetchone()[0]
                ),
                0,
            )
        finally:
            connection.close()

    def test_read_only_source_inspection_rejects_live_database_drift(self) -> None:
        connection = sqlite3.connect(self.paths.database)
        try:
            connection.execute(
                "UPDATE workspace_metadata SET current_project_commit = "
                "current_project_commit + 1 WHERE singleton = 1"
            )
            connection.commit()
        finally:
            connection.close()

        with (
            patch.object(
                upgrade_module,
                "_verify_backup_for_trust_transition",
                side_effect=lambda backup: backup,
            ),
            self.assertRaises(upgrade_module.Dot6SuccessorUpgradeError) as raised,
        ):
            upgrade_module.inspect_exact_live_dot6_successor_source(
                backup=self.backup,
                source_release=SOURCE_RELEASE,
            )
        self.assertEqual(raised.exception.code, "source_stale")

    def test_read_only_source_inspection_rejects_live_cas_drift(self) -> None:
        missing_digest = hashlib.sha256(b"missing-live-cas").hexdigest()
        missing_record = BlobRecord(
            sha256=missing_digest,
            length=len(b"missing-live-cas"),
            media_type="application/octet-stream",
            encoding=None,
            logical_path=cas_relative_path(missing_digest),
            availability_state="verified_available",
        )
        manifest_values = vars(self.backup.manifest).copy()
        manifest_values["evidence_inventory"] = (missing_record,)
        missing_cas_backup = BackupSet(
            path=self.backup.path,
            manifest=SimpleNamespace(**manifest_values),
        )

        with (
            patch.object(
                upgrade_module,
                "_verify_backup_for_trust_transition",
                side_effect=lambda backup: backup,
            ),
            self.assertRaises(upgrade_module.Dot6SuccessorUpgradeError) as raised,
        ):
            upgrade_module.inspect_exact_live_dot6_successor_source(
                backup=missing_cas_backup,
                source_release=SOURCE_RELEASE,
            )
        self.assertEqual(raised.exception.code, "source_cas_changed")

    def test_atomic_upgrade_preserves_history_and_replays_exact_result(self) -> None:
        result = self._upgrade()
        replay = self._upgrade()
        self.assertEqual(replay, result)

        connection = sqlite3.connect(self.paths.database)
        connection.row_factory = sqlite3.Row
        try:
            metadata = connection.execute(
                "SELECT * FROM workspace_metadata WHERE singleton = 1"
            ).fetchone()
            self.assertEqual(int(connection.execute("PRAGMA user_version").fetchone()[0]), 9)
            self.assertEqual(int(metadata["schema_version"]), 9)
            self.assertEqual(int(metadata["root_digest_version"]), 5)
            self.assertIsNone(metadata["current_writer_epoch"])
            self.assertEqual(int(metadata["current_project_commit"]), result.project_commit)
            current_authority = upgrade_module.loads_strict_json_object(
                str(metadata["canonical_authority_json"])
            )
            self.assertEqual(
                current_authority,
                {
                    "binding_version": 2,
                    "source_class": "live_canonical",
                    "canonical_state_path": (
                        "systems/mathematical_research/projects/riemann_hypothesis/"
                        "research_state.json"
                    ),
                    "canonical_state_sha256": hashlib.sha256(
                        (
                            REPO_ROOT
                            / "systems/mathematical_research/projects/"
                            "riemann_hypothesis/research_state.json"
                        ).read_bytes()
                    ).hexdigest(),
                    "source_commit": TARGET_RELEASE,
                },
            )
            self.assertEqual(
                str(metadata["canonical_authority_digest"]),
                _digest(str(metadata["canonical_authority_json"]).encode("utf-8")),
            )

            journal = connection.execute(
                "SELECT changed_heads_json, authorization_json FROM transition_journal "
                "WHERE command_id = ?",
                (upgrade_module.UPGRADE_COMMAND_ID,),
            ).fetchone()
            authorization = upgrade_module.loads_strict_json_object(
                str(journal["authorization_json"])
            )
            self.assertEqual(authorization["source_contract"], DOT6_SOURCE_CONTRACT)
            self.assertEqual(authorization["target_contract"], DOT6_TARGET_CONTRACT)
            self.assertEqual(
                {
                    (item["kind"], item["object_id"])
                    for item in authorization["retired_heads"]
                },
                {
                    ("branch", DOT6_OBSOLETE_BRANCH_ID),
                    ("strategy", DOT6_OBSOLETE_STRATEGY_ID),
                },
            )
            changed_heads = upgrade_module.loads_strict_json_object(
                '{"items":' + str(journal["changed_heads_json"]) + "}"
            )["items"]
            self.assertEqual(
                changed_heads,
                [
                    f"mission:{DOT6_MISSION_ID}@2",
                    f"strategy:{DOT6_SUCCESSOR_STRATEGY_ID}@1",
                ],
            )

            mission_rows = tuple(
                connection.execute(
                    "SELECT revision, payload_json FROM mission_revision "
                    "WHERE object_id = ? ORDER BY revision",
                    (DOT6_MISSION_ID,),
                )
            )
            self.assertEqual(tuple(int(row["revision"]) for row in mission_rows), (1, 2))
            self.assertNotIn("purpose", upgrade_module.loads_strict_json_object(mission_rows[0]["payload_json"]))
            strategy_rows = tuple(
                connection.execute(
                    "SELECT object_id, revision, payload_json FROM strategy_revision "
                    "ORDER BY object_id, revision"
                )
            )
            self.assertEqual(
                {(str(row["object_id"]), int(row["revision"])) for row in strategy_rows},
                {
                    (DOT6_OBSOLETE_STRATEGY_ID, 1),
                    (DOT6_SUCCESSOR_STRATEGY_ID, 1),
                },
            )
            successor = next(
                row for row in strategy_rows if row["object_id"] == DOT6_SUCCESSOR_STRATEGY_ID
            )
            successor_payload = upgrade_module.loads_strict_json_object(
                str(successor["payload_json"])
            )
            StrategyRevision(successor_payload, canonical_payload(successor_payload).sha256)
            self.assertEqual(successor_payload["mission_continuation"], "continue")
            self.assertEqual(
                successor_payload["selected_bets"],
                [
                    {
                        "bet": OPENING_SMOKE_SELECTED_BET,
                        "discriminator": OPENING_SMOKE_DISCRIMINATOR,
                        "owner_refs": [],
                    }
                ],
            )
            self.assertEqual(
                successor_payload["reconsideration_conditions"],
                [
                    {
                        "condition": OPENING_RESEARCH_HANDOFF_CONDITION,
                        "owner_refs": [],
                    }
                ],
            )
            persisted_handoff_condition = successor_payload["reconsideration_conditions"][0][
                "condition"
            ]
            self.assertIn("collaboration wait timeout", persisted_handoff_condition)
            self.assertIn("currently unfinished worker", persisted_handoff_condition)
            self.assertIn(
                "changes neither the mathematical bet nor Strategy",
                persisted_handoff_condition,
            )
            self.assertIn(
                "they do not control runtime pause or suspension",
                persisted_handoff_condition,
            )
            self.assertNotIn("opening smoke", persisted_handoff_condition)
            self.assertNotIn("cannot be completed", persisted_handoff_condition)
            self.assertEqual(
                tuple(
                    connection.execute(
                        "SELECT object_id FROM branch_head ORDER BY object_id"
                    )
                ),
                (),
            )
            self.assertEqual(
                tuple(
                    str(row[0])
                    for row in connection.execute(
                        "SELECT object_id FROM strategy_head ORDER BY object_id"
                    )
                ),
                (DOT6_SUCCESSOR_STRATEGY_ID,),
            )
            self.assertEqual(
                int(
                    connection.execute(
                        "SELECT COUNT(*) FROM branch_revision WHERE object_id = ?",
                        (DOT6_OBSOLETE_BRANCH_ID,),
                    ).fetchone()[0]
                ),
                1,
            )
            for table in (
                "executive_epoch_event",
                "continuation_checkpoint",
                "raw_capture",
                "capture_scope_annotation_revision",
                "context_revision",
                "candidate_revision",
            ):
                self.assertEqual(
                    int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]),
                    0,
                    table,
                )
            self.assertEqual(
                int(
                    connection.execute(
                        "SELECT COUNT(*) FROM migration_execution "
                        "WHERE target_schema_version = 9"
                    ).fetchone()[0]
                ),
                0,
            )
        finally:
            connection.close()

        backup_connection = sqlite3.connect(
            self.backup.path / self.backup.manifest.sqlite_relative_path
        )
        backup_connection.row_factory = sqlite3.Row
        try:
            backup_metadata = backup_connection.execute(
                "SELECT canonical_authority_json, canonical_authority_digest "
                "FROM workspace_metadata WHERE singleton = 1"
            ).fetchone()
            self.assertEqual(
                str(backup_metadata["canonical_authority_json"]),
                self.legacy_authority_json,
            )
            self.assertEqual(
                str(backup_metadata["canonical_authority_digest"]),
                self.legacy_authority_digest,
            )
        finally:
            backup_connection.close()

    def test_retained_mission_history_survives_fence_terminal_grant_and_astra(self) -> None:
        historical_contract = deep_thaw(successor_mission_contract())
        historical_contract["execution_policy"]["model"] = "gpt-5.6-sol"
        # Construct the historical Sol conversion through its existing owner
        # route; never patch a stored revision or embed the live Mission body.
        with patch.object(
            upgrade_module._successor_conversion,
            "successor_mission_contract",
            return_value=historical_contract,
        ):
            self._upgrade()
        interface = MissionInterface.open(self.paths.root, DOT6_PROJECT_ID, DOT6_MISSION_ID)
        store = interface._store
        mission_id = TypedWorkspaceId(IdentityKind.MISSION, DOT6_MISSION_ID)
        strategy_id = TypedWorkspaceId(IdentityKind.STRATEGY, DOT6_SUCCESSOR_STRATEGY_ID)
        original = store.get_head(mission_id)
        strategy = store.get_head(strategy_id)
        authority = store.read_metadata()["canonical_authority_digest"]
        self.assertEqual(original.payload["unresolved_decision_bundle_ceiling"], 16)
        epoch_id = interface.authorize_executive_epoch_from_owner(
            {"expected_cut": interface.host_snapshot()["authorization_cut"]}
        )["executive_epoch_id"]
        root_thread_id = "goal-thread:retained-mission-history"
        goal_workspace = Path(self.temporary.name) / "retained-history-goal"
        goal_workspace.mkdir()
        interface.bind_executive_epoch_from_owner({
            "executiveEpochId": epoch_id,
            "rootThreadId": root_thread_id,
            "workspaceRoot": str(goal_workspace.resolve()),
        })
        interface.fence_mission_from_owner({
            "threadId": root_thread_id,
            "reason": "mission_consistency_failure",
            "containmentScope": "mission_fence",
        }, executive_epoch_id=epoch_id)
        fenced = store.get_head(mission_id)
        terminal = interface.record_direct_failed_executive_epoch_from_owner({
            "executiveEpochId": epoch_id,
            "reconciliation": {
                "stage": "goal_runtime",
                "failure_reason": "mission_consistency_failure",
            },
        })
        self.assertEqual(terminal["state"], "failed_before_checkpoint")
        events = store.read_executive_epoch_events(executive_epoch_id=epoch_id)
        request = {
            "expected_mission_revision": fenced.reference.revision,
            "expected_mission_payload_sha256": fenced.payload_digest,
            "executive_epoch_id": epoch_id,
            "root_thread_id": root_thread_id,
            "expected_terminal_event_sha256": events[-1]["row_digest"],
            "expected_canonical_authority_digest": authority,
        }
        before_rejection = store.read_metadata()
        for change in (
            {"expected_mission_payload_sha256": "f" * 64},
            {"expected_terminal_event_sha256": "f" * 64},
        ):
            with self.subTest(change=tuple(change)), self.assertRaises(StaleCommandError):
                interface.reauthorize_mission_from_owner(**{**request, **change})
            self.assertEqual(store.read_metadata(), before_rejection)
        grant = interface.reauthorize_mission_from_owner(**request)
        granted = store.get_head(mission_id)
        migration = interface.migrate_model_policy_from_owner(
            expected_mission_revision=granted.reference.revision,
            expected_mission_payload_sha256=granted.payload_digest,
            expected_canonical_authority_digest=authority,
        )
        migrated = store.get_head(mission_id)
        self.assertEqual(migration["target_mission_ref"]["revision"], migrated.reference.revision)
        self.assertEqual(migrated.reference.revision, original.reference.revision + 3)
        expected = deep_thaw(original.payload)
        expected["execution_policy"]["model"] = "gpt-6-astra"
        expected["control_revision"] += 3
        self.assertEqual(deep_thaw(migrated.payload), expected)
        for record in (original, fenced, granted, migrated):
            self.assertEqual(record.payload["unresolved_decision_bundle_ceiling"], 16)
            self.assertEqual(store.get_revision(record.reference), record)
        before_replay = store.read_metadata()
        self.assertEqual(
            interface.reauthorize_mission_from_owner(**request),
            {**grant, "idempotent": True},
        )
        self.assertEqual(store.read_metadata(), before_replay)
        self.assertEqual(store.read_executive_epoch_events(executive_epoch_id=epoch_id), events)
        self.assertEqual(store.get_head(strategy_id), strategy)
        self.assertEqual(store.read_metadata()["canonical_authority_digest"], authority)
        store.verify_integrity()

    def test_first_explicit_epoch_authorization_reactivates_upgraded_workspace(
        self,
    ) -> None:
        upgrade = self._upgrade()
        interface = MissionInterface.open(
            self.paths.root,
            DOT6_PROJECT_ID,
            DOT6_MISSION_ID,
        )
        before = interface._store.read_metadata()
        self.assertEqual(before["lifecycle"], "quiesced")
        self.assertIsNone(before["current_writer_epoch"])
        self.assertEqual(
            int(before["current_project_commit"]),
            upgrade.project_commit,
        )

        authorization_cut = interface.host_snapshot()["authorization_cut"]
        authorized = interface.authorize_executive_epoch_from_owner(
            {"expected_cut": authorization_cut}
        )

        self.assertEqual(authorized["state"], "authorized")
        after = interface._store.read_metadata()
        self.assertEqual(after["lifecycle"], "active")
        self.assertIsNotNone(after["current_writer_epoch"])
        self.assertEqual(
            int(after["current_project_commit"]),
            upgrade.project_commit + 1,
        )
        with interface._store.snapshot_connection() as connection:
            writer = connection.execute(
                "SELECT owner, lifecycle, creation_basis FROM writer_epoch WHERE epoch = ?",
                (int(after["current_writer_epoch"]),),
            ).fetchone()
        self.assertEqual(
            writer["owner"],
            stable_principal_owner_binding(attest_current_principal()),
        )
        self.assertEqual(writer["lifecycle"], "active")
        self.assertTrue(
            str(writer["creation_basis"]).startswith(
                "owner-authorized-rh-mission-start:"
            )
        )
        self.assertEqual(interface.current_epoch()["state"], "authorized")

        replay = interface.authorize_executive_epoch_from_owner(
            {"expected_cut": authorization_cut}
        )
        self.assertEqual(replay, authorized)
        self.assertEqual(
            int(interface._store.read_metadata()["current_writer_epoch"]),
            int(after["current_writer_epoch"]),
        )
        with self.assertRaises(MissionInterfaceError) as stale:
            interface.authorize_executive_epoch_from_owner(
                {"expected_cut": interface.host_snapshot()["authorization_cut"]}
            )
        self.assertEqual(stale.exception.code, "mission_host_store_cut_stale")

    def test_historical_root4_blob_journal_survives_upgrade_and_exact_replay(
        self,
    ) -> None:
        headless_strategy_id = self._append_schema8_headless_strategy_revision()
        record = self._append_schema8_blob_journal()
        self.backup = self._copy_fake_verified_backup(
            backup_name="dot6-source-with-root4-blob-journal",
            evidence_inventory=(record,),
        )
        source_connection = sqlite3.connect(self.paths.database)
        try:
            source_project_commit = int(
                source_connection.execute(
                    "SELECT current_project_commit FROM workspace_metadata "
                    "WHERE singleton = 1"
                ).fetchone()[0]
            )
        finally:
            source_connection.close()

        result = self._upgrade()
        store = WorkspaceStore(self.paths, DOT6_PROJECT_ID)
        integrity = store.verify_integrity()
        replay = self._upgrade()
        with store.direct_recovery_read_scope():
            recovery = store.read_direct_recovery_facts(
                cut_project_commit=source_project_commit
            )
            retained_index = store.read_retained_history_index(
                cut_project_commit=result.project_commit
            )

        self.assertEqual(integrity.schema_version, 9)
        self.assertEqual(result.project_commit, source_project_commit + 1)
        self.assertEqual(replay, result)
        self.assertEqual(recovery["observed_project_commit"], result.project_commit)
        self.assertEqual(recovery["cut_project_commit"], source_project_commit)
        histories = {
            (item["kind"], item["identity"]): item
            for item in recovery["head_history"]
        }
        self.assertEqual(
            histories[("mission", DOT6_MISSION_ID)]["revisions"],
            (
                {"revision": 1, "project_commit": 0},
                {"revision": 2, "project_commit": result.project_commit},
            ),
        )
        self.assertNotIn(("branch", DOT6_OBSOLETE_BRANCH_ID), histories)
        self.assertNotIn(("strategy", DOT6_OBSOLETE_STRATEGY_ID), histories)
        self.assertNotIn(("strategy", headless_strategy_id), histories)
        headless_history = [
            item
            for item in retained_index["records"]
            if item["source_family"] == "strategies"
            and item["identity"] == headless_strategy_id
        ]
        self.assertEqual(len(headless_history), 1)
        self.assertEqual(headless_history[0]["revision"], 1)
        self.assertEqual(headless_history[0]["project_commit"], 0)
        self.assertRegex(headless_history[0]["payload_digest"], r"^[0-9a-f]{64}$")
        self.assertEqual(len(recovery["post_cut_transitions"]), 1)
        self.assertEqual(
            {
                (item["kind"], item["object_id"], item["revision"])
                for item in recovery["post_cut_transitions"][0]["retired_heads"]
            },
            {
                ("branch", DOT6_OBSOLETE_BRANCH_ID, 1),
                ("strategy", DOT6_OBSOLETE_STRATEGY_ID, 1),
            },
        )
        reconstruction = MissionInterface.open(
            self.paths.root,
            DOT6_PROJECT_ID,
            DOT6_MISSION_ID,
        ).reconstruct()
        self.assertEqual(
            reconstruction["schema_version"],
            "mathematical_research.direct_mission_reconstruction.v4",
        )
        opening = reconstruction["recovery_opening"]
        self.assertEqual(
            {
                (
                    item["current_reference"]["kind"],
                    item["current_reference"]["identity"],
                )
                for item in opening["owner_deltas"]
            },
            {
                ("mission", DOT6_MISSION_ID),
                ("strategy", DOT6_SUCCESSOR_STRATEGY_ID),
            },
        )
        cutover_transition = next(
            item
            for item in opening["post_cut_transitions"]
            if item["command_kind"] == upgrade_module.UPGRADE_COMMAND_KIND
        )
        self.assertEqual(
            cutover_transition["retired_owner_refs"],
            [
                {
                    "kind": item["kind"],
                    "identity": item["object_id"],
                    "revision": item["revision"],
                    "payload_sha256": item["payload_digest"],
                }
                for item in recovery["post_cut_transitions"][0]["retired_heads"]
            ],
        )
        self.assertEqual(len(cutover_transition["retired_owner_refs"]), 2)
        self.assertTrue(
            all(
                not item["retired_owner_refs"]
                for item in opening["post_cut_transitions"]
                if item is not cutover_transition
            )
        )
        retained_connection = sqlite3.connect(self.paths.database)
        try:
            self.assertEqual(
                retained_connection.execute(
                    "SELECT revision FROM strategy_revision WHERE object_id = ?",
                    (headless_strategy_id,),
                ).fetchone()[0],
                1,
            )
            self.assertIsNone(
                retained_connection.execute(
                    "SELECT revision FROM strategy_head WHERE object_id = ?",
                    (headless_strategy_id,),
                ).fetchone()
            )
        finally:
            retained_connection.close()

        connection = sqlite3.connect(self.paths.database)
        connection.row_factory = sqlite3.Row
        try:
            predecessor = connection.execute(
                "SELECT * FROM mission_revision WHERE object_id = ? AND revision = 2",
                (DOT6_MISSION_ID,),
            ).fetchone()
            assert predecessor is not None
            payload_document = upgrade_module.loads_strict_json_object(
                str(predecessor["payload_json"])
            )
            payload_document["revision"] = 3
            payload = canonical_payload(payload_document)
            values = {
                column: predecessor[column] for column in _REVISION_DIGEST_COLUMNS
            }
            values.update(
                {
                    "revision": 3,
                    "payload_json": payload.text,
                    "payload_digest": payload.sha256,
                    "predecessor_revision": 2,
                    "created_actor": "test.unjournaled-post-genesis",
                }
            )
            connection.execute(
                "INSERT INTO mission_revision("
                + ", ".join(_REVISION_DIGEST_COLUMNS)
                + ", row_digest) VALUES ("
                + ", ".join("?" for _ in range(len(_REVISION_DIGEST_COLUMNS) + 1))
                + ")",
                (
                    *(values[column] for column in _REVISION_DIGEST_COLUMNS),
                    _row_digest("mission_revision", values),
                ),
            )
            connection.execute(
                "UPDATE mission_head SET revision = 3, payload_digest = ? "
                "WHERE object_id = ?",
                (payload.sha256, DOT6_MISSION_ID),
            )
            connection.commit()
        finally:
            connection.close()
        with self.assertRaisesRegex(
            upgrade_module.WorkspaceIntegrityError,
            "journal-derived|absent from authoritative journal history",
        ):
            with store.direct_recovery_read_scope():
                store.read_direct_recovery_facts(
                    cut_project_commit=source_project_commit
                )

    def test_schema9_exact_replay_is_read_only_and_lease_free(self) -> None:
        result = self._upgrade()

        with (
            patch.object(
                upgrade_module,
                "_acquire_migration_lease",
                side_effect=AssertionError("replay must not acquire a migration lease"),
            ),
            patch.object(
                upgrade_module,
                "_connect_workspace",
                side_effect=AssertionError("replay must not open a write connection"),
            ),
            patch.object(
                upgrade_module,
                "_apply_transaction",
                side_effect=AssertionError("replay must not enter the migration path"),
            ),
        ):
            replay = self._upgrade()

        self.assertEqual(replay, result)

    def test_direct_recovery_rejects_laundered_forged_genesis_prefix(
        self,
    ) -> None:
        record = self._append_schema8_blob_journal()
        self.backup = self._copy_fake_verified_backup(
            backup_name="dot6-source-for-forged-genesis-prefix",
            evidence_inventory=(record,),
        )
        result = self._upgrade()
        context_id = self._append_schema9_laundered_context_journal()
        store = WorkspaceStore(self.paths, DOT6_PROJECT_ID)

        with self.assertRaisesRegex(
            upgrade_module.WorkspaceIntegrityError,
            "inferred legacy owners differ from the exact cutover source",
        ):
            with store.direct_recovery_read_scope():
                store.read_direct_recovery_facts(
                    cut_project_commit=result.project_commit
                )
        connection = sqlite3.connect(self.paths.database)
        try:
            self.assertEqual(
                connection.execute(
                    "SELECT revision FROM context_head WHERE object_id = ?",
                    (context_id,),
                ).fetchone()[0],
                2,
            )
            self.assertEqual(
                tuple(
                    row[0]
                    for row in connection.execute(
                        "SELECT revision FROM context_revision WHERE object_id = ? "
                        "ORDER BY revision",
                        (context_id,),
                    )
                ),
                (1, 2),
            )
        finally:
            connection.close()

    def test_fault_before_commit_restores_exact_schema8_source(self) -> None:
        before = upgrade_module._read_only_logical_digest(self.paths.database)

        def fail(point, _details):
            if point == "before_upgrade_commit":
                raise RuntimeError("injected pre-commit failure")

        with self.assertRaisesRegex(RuntimeError, "injected pre-commit failure"):
            self._upgrade(fault_hook=fail)
        self.assertEqual(upgrade_module._read_only_logical_digest(self.paths.database), before)
        connection = sqlite3.connect(self.paths.database)
        try:
            self.assertEqual(int(connection.execute("PRAGMA user_version").fetchone()[0]), 8)
            self.assertEqual(
                int(
                    connection.execute(
                        "SELECT COUNT(*) FROM command_result WHERE command_id = ?",
                        (upgrade_module.UPGRADE_COMMAND_ID,),
                    ).fetchone()[0]
                ),
                0,
            )
        finally:
            connection.close()
        self._upgrade()

    def test_changed_target_release_conflicts_with_stable_command(self) -> None:
        self._upgrade()
        with self.assertRaises(upgrade_module.Dot6SuccessorUpgradeError) as error:
            self._upgrade(target_release=OTHER_TARGET_RELEASE)
        self.assertEqual(error.exception.code, "command_conflict")

    def test_live_source_change_after_backup_is_stale(self) -> None:
        connection = sqlite3.connect(self.paths.database, isolation_level=None)
        try:
            connection.execute(
                "UPDATE workspace_metadata SET updated_at = ? WHERE singleton = 1",
                ("2026-08-24T00:30:00Z",),
            )
        finally:
            connection.close()
        with self.assertRaises(upgrade_module.Dot6SuccessorUpgradeError) as error:
            self._upgrade()
        self.assertEqual(error.exception.code, "source_stale")
        connection = sqlite3.connect(self.paths.database)
        try:
            self.assertEqual(int(connection.execute("PRAGMA user_version").fetchone()[0]), 8)
        finally:
            connection.close()


if __name__ == "__main__":
    unittest.main()
