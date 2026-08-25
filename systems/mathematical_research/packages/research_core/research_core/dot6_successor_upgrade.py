"""Specialized inactive in-place upgrade for ``mission.example.rh.fixture6``.

This is deliberately not the generic side-by-side migration executor.  It
consumes one already complete, strongly verified schema8/root4 BackupSet and
uses the existing kernel lease plus one SQLite exclusive transaction to apply
the schema9/root5 owner cut in place.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from . import dot6_successor_conversion as _successor_conversion
from .dot6_successor_conversion import (
    DOT6_MISSION_ID,
    DOT6_OBSOLETE_BRANCH_ID,
    DOT6_OBSOLETE_STRATEGY_ID,
    DOT6_PROJECT_ID,
    DOT6_SOURCE_CONTRACT,
    DOT6_SUCCESSOR_STRATEGY_ID,
    DOT6_TARGET_CONTRACT,
)
from .evidence_store import EvidenceCAS, EvidenceStoreError
from .json_support import loads_strict_json_object
from .migration_executor import (
    MigrationExecutionError,
    _acquire_migration_lease,
    _logical_database_digest,
    _read_only_logical_digest,
)
from .mission_frontier import StrategyRevision
from .mission_owner import successor_mission_contract
from .research_model import CanonicalStateSnapshot
from .workspace_paths import WorkspacePathError, WorkspacePaths
from .workspace_recovery import (
    BackupSet,
    RecoveryError,
    RecoveryLifecycle,
    _derive_external_reconciliation_v7,
    _verify_backup_for_trust_transition,
)
from .workspace_schema import (
    APPLICATION_VERSION,
    IdentityKind,
    WorkspaceSchemaError,
    _connect_workspace,
    _expected_schema_object_digest_for_version,
    _iter_statements,
    canonical_payload,
    load_migrations,
    open_snapshot_connection,
    schema_object_digest,
)
from .workspace_store import (
    WorkspaceIntegrityError,
    WorkspaceStore,
    _REVISION_DIGEST_COLUMNS,
    _REVISION_TABLES,
    _WRITER_DIGEST_COLUMNS,
    _row_digest,
    _validated_transition_journal_chain,
    _validated_writer_epoch_chain,
    _verified_live_canonical_authority,
    _workspace_root_digest_for_connection,
    _writer_digest,
)


UPGRADE_CONTRACT = "mathematical_research.dot6_successor_upgrade.v1"
UPGRADE_COMMAND_ID = "dot6-successor-upgrade.mission.example.rh.fixture6.v1"
UPGRADE_COMMAND_KIND = "upgrade_dot6_successor"
UPGRADE_ACTOR = "research_core.dot6_successor_upgrade"
UPGRADE_LEASE_ID = "dot6-successor-upgrade-v1"

_GIT_SHA_RE = re.compile(r"[0-9a-f]{40}")


class Dot6SuccessorUpgradeError(RuntimeError):
    """Fail-closed local upgrader error with one stable disposition code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class Dot6SuccessorUpgradeResult:
    """Minimal durable command result returned identically on replay."""

    command_id: str
    source_digest: str
    target_digest: str
    conversion_digest: str
    mission_id: str
    mission_revision: int
    strategy_id: str
    strategy_revision: int
    project_commit: int
    root_digest: str
    transition_digest: str

    def to_payload(self) -> dict[str, object]:
        return {
            "command_id": self.command_id,
            "source_digest": self.source_digest,
            "target_digest": self.target_digest,
            "conversion_digest": self.conversion_digest,
            "mission_id": self.mission_id,
            "mission_revision": self.mission_revision,
            "strategy_id": self.strategy_id,
            "strategy_revision": self.strategy_revision,
            "project_commit": self.project_commit,
            "root_digest": self.root_digest,
            "transition_digest": self.transition_digest,
        }


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _reject(code: str, message: str) -> Dot6SuccessorUpgradeError:
    return Dot6SuccessorUpgradeError(code, message)


def _owning_paths(backup: BackupSet) -> WorkspacePaths:
    try:
        backup_path = backup.path.resolve(strict=True)
        if backup_path.parent.name != "backups":
            raise WorkspacePathError("BackupSet is outside an owning backups root")
        paths = WorkspacePaths.from_root(backup_path.parent.parent)
        paths.revalidate_physical(require_root=True, require_database=True)
        if backup_path.parent != paths.backups.resolve(strict=True):
            raise WorkspacePathError("BackupSet parent differs from WorkspacePaths")
        return paths
    except (OSError, WorkspacePathError) as exc:
        raise _reject("upgrade_path_invalid", str(exc)) from exc


def _owner_heads(
    connection: sqlite3.Connection,
) -> tuple[_successor_conversion.OwnerRevisionRef, ...]:
    heads: list[_successor_conversion.OwnerRevisionRef] = []
    for kind, (_revision_table, head_table) in _REVISION_TABLES.items():
        for row in connection.execute(
            f"SELECT object_id, revision, payload_digest FROM {head_table}"
        ):
            heads.append(
                _successor_conversion.OwnerRevisionRef(
                    kind.value,
                    str(row["object_id"]),
                    int(row["revision"]),
                    str(row["payload_digest"]),
                )
            )
    for row in connection.execute(
        "SELECT evidence_id, revision, payload_digest FROM evidence_item_head"
    ):
        heads.append(
            _successor_conversion.OwnerRevisionRef(
                "evidence",
                str(row["evidence_id"]),
                int(row["revision"]),
                str(row["payload_digest"]),
            )
        )
    return tuple(sorted(heads))


def _source_state_from_connection(
    connection: sqlite3.Connection,
    *,
    source_release: str,
) -> _successor_conversion.SuccessorSourceState:
    metadata = connection.execute(
        "SELECT project_id, current_root_digest FROM workspace_metadata "
        "WHERE singleton = 1"
    ).fetchone()
    mission_head = connection.execute(
        "SELECT h.revision, h.payload_digest, r.payload_json "
        "FROM mission_head h JOIN mission_revision r "
        "ON r.object_id = h.object_id AND r.revision = h.revision "
        "WHERE h.object_id = ?",
        (DOT6_MISSION_ID,),
    ).fetchone()
    if metadata is None or mission_head is None:
        raise _reject(
            "source_state_invalid",
            "schema8 source lacks the exact .6 project or Mission head",
        )
    try:
        mission_payload = loads_strict_json_object(str(mission_head["payload_json"]))
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise _reject("source_state_invalid", "source Mission payload is invalid") from exc
    if canonical_payload(mission_payload).sha256 != str(mission_head["payload_digest"]):
        raise _reject(
            "source_state_invalid",
            "source Mission payload differs from its persisted digest",
        )
    occupied_strategy_ids = tuple(
        str(row["object_id"])
        for row in connection.execute(
            "SELECT DISTINCT object_id FROM strategy_revision ORDER BY object_id"
        )
    )
    try:
        return _successor_conversion.SuccessorSourceState(
            source_contract=DOT6_SOURCE_CONTRACT,
            source_release=source_release,
            project_id=str(metadata["project_id"]),
            mission_id=DOT6_MISSION_ID,
            source_root_digest=str(metadata["current_root_digest"]),
            owner_heads=_owner_heads(connection),
            occupied_strategy_ids=occupied_strategy_ids,
            mission_payload=mission_payload,
        )
    except (TypeError, ValueError) as exc:
        raise _reject("source_state_invalid", str(exc)) from exc


def _conversion_from_backup(
    backup: BackupSet,
    *,
    source_release: str,
    target_release: str,
) -> tuple[
    _successor_conversion.SuccessorSourceState,
    _successor_conversion.SuccessorConversionResult,
]:
    source = _source_from_backup(backup, source_release=source_release)
    by_identity = {item.identity: item for item in source.owner_heads}
    try:
        target = _successor_conversion.SuccessorTargetSpec(
            target_release=target_release,
            expected_source_digest=source.digest_sha256,
            obsolete_heads=(
                by_identity[("branch", DOT6_OBSOLETE_BRANCH_ID)],
                by_identity[("strategy", DOT6_OBSOLETE_STRATEGY_ID)],
            ),
        )
        conversion = _successor_conversion.convert_dot6_successor(source, target)
        appended = {
            (item.kind, item.object_id): item
            for item in conversion.appended_revisions
        }
        mission = appended[("mission", DOT6_MISSION_ID)]
        strategy = appended[("strategy", DOT6_SUCCESSOR_STRATEGY_ID)]
        successor_mission_contract(
            {
                "purpose": mission.payload["purpose"],
                "execution_policy": mission.payload["execution_policy"],
            }
        )
        # The converter owns target content.  The Strategy owner, not this
        # write path, owns and validates its semantic schema.
        StrategyRevision(strategy.payload, strategy.payload_digest)
        return source, conversion
    except (KeyError, TypeError, ValueError) as exc:
        raise _reject("target_state_invalid", str(exc)) from exc


def _source_from_backup(
    backup: BackupSet,
    *,
    source_release: str,
) -> _successor_conversion.SuccessorSourceState:
    """Read the exact predecessor owner state from one verified BackupSet."""

    database = backup.path / backup.manifest.sqlite_relative_path
    uri = f"{database.resolve(strict=True).as_uri()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=0)
    connection.row_factory = sqlite3.Row
    try:
        source = _source_state_from_connection(
            connection,
            source_release=source_release,
        )
    finally:
        connection.close()
    return source


def _request_payload(
    *,
    backup: BackupSet,
    source_release: str,
    target_release: str,
    source: _successor_conversion.SuccessorSourceState,
    conversion: _successor_conversion.SuccessorConversionResult,
    target_canonical_authority_digest: str,
) -> dict[str, object]:
    return {
        "contract": UPGRADE_CONTRACT,
        "command_id": UPGRADE_COMMAND_ID,
        "project_id": DOT6_PROJECT_ID,
        "mission_id": DOT6_MISSION_ID,
        "source_contract": DOT6_SOURCE_CONTRACT,
        "target_contract": DOT6_TARGET_CONTRACT,
        "root_identity": backup.manifest.store.root_identity,
        "backup_manifest_sha256": backup.manifest.manifest_sha256,
        "source_release": source_release,
        "target_release": target_release,
        "source_digest": source.digest_sha256,
        "target_digest": conversion.target_digest,
        "conversion_digest": conversion.digest_sha256,
        "target_canonical_authority_digest": target_canonical_authority_digest,
    }


def _verify_live_cas(paths: WorkspacePaths, backup: BackupSet) -> None:
    cas = EvidenceCAS(paths)
    try:
        for record in backup.manifest.evidence_inventory:
            cas.verify_record(record)
    except EvidenceStoreError as exc:
        raise _reject("source_cas_changed", str(exc)) from exc


def _require_exact_source_envelope(
    connection: sqlite3.Connection,
    *,
    backup: BackupSet,
    source: _successor_conversion.SuccessorSourceState,
) -> None:
    metadata = connection.execute(
        "SELECT * FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    binding = backup.manifest.store
    if metadata is None or (
        int(connection.execute("PRAGMA user_version").fetchone()[0]) != 8
        or int(metadata["schema_version"]) != 8
        or str(metadata["project_id"]) != DOT6_PROJECT_ID
        or str(metadata["root_identity"]) != binding.root_identity
        or str(metadata["lifecycle"])
        not in {RecoveryLifecycle.OFFLINE.value, RecoveryLifecycle.QUIESCED.value}
        or metadata["current_writer_epoch"] is not None
        or str(metadata["operating_mode"]) != "mission_runtime"
        or int(metadata["root_digest_version"]) != 4
        or int(metadata["current_project_commit"]) != binding.project_commit_id
        or str(metadata["current_root_digest"]) != binding.project_root_digest
        or metadata["transition_head_digest"] != binding.transition_head
        or str(metadata["canonical_authority_digest"])
        != binding.canonical_authority_digest
        or _owner_heads(connection) != source.owner_heads
    ):
        raise _reject(
            "source_stale",
            "live Workspace no longer equals the exact quiesced schema8/root4 source",
        )
    # Strong BackupSet Store integrity already validates a schema7-to8 refresh
    # when that migration exists. Direct schema8 genesis has no such event.
    _validated_writer_epoch_chain(
        connection,
        project_id=DOT6_PROJECT_ID,
        current_writer_epoch=None,
    )
    _validated_transition_journal_chain(connection, project_id=DOT6_PROJECT_ID)
    reconciliation = _derive_external_reconciliation_v7(connection)
    if reconciliation.blocks_takeover:
        raise _reject(
            "external_effects_unresolved",
            "schema8 source retains an unresolved external effect or reservation",
        )


def inspect_exact_live_dot6_successor_source(
    *,
    backup: BackupSet,
    source_release: str,
) -> Mapping[str, object]:
    """Prove one verified predecessor BackupSet still equals its live source.

    This inspection is read-only.  It acquires no migration lease, changes no
    Workspace or CAS bytes, and returns only after the exact inactive schema8
    envelope, logical database, source release, and referenced CAS custody all
    match.
    """

    if type(backup) is not BackupSet:
        raise _reject(
            "verified_backup_required",
            "source inspection requires an exact BackupSet",
        )
    if not isinstance(source_release, str) or _GIT_SHA_RE.fullmatch(
        source_release
    ) is None:
        raise _reject(
            "source_release_invalid",
            "source release must be an exact Git SHA",
        )
    try:
        verified = _verify_backup_for_trust_transition(backup)
    except RecoveryError as exc:
        raise _reject(exc.code, str(exc)) from exc
    if verified != backup:
        raise _reject(
            "stale_backup",
            "BackupSet differs from current verified bytes",
        )
    binding = verified.manifest.store
    if (
        binding.project_id != DOT6_PROJECT_ID
        or binding.schema_version != 8
        or binding.operating_mode != "mission_runtime"
        or binding.root_digest_version != 4
        or binding.current_writer_epoch is not None
        or binding.writer_lifecycle
        not in {RecoveryLifecycle.OFFLINE.value, RecoveryLifecycle.QUIESCED.value}
        or verified.manifest.canonical.source_commit != source_release
    ):
        raise _reject(
            "source_envelope_invalid",
            "BackupSet is not the exact quiesced .6 schema8/root4 source release",
        )
    paths = _owning_paths(verified)
    if paths.root_identity != binding.root_identity:
        raise _reject(
            "source_envelope_invalid",
            "BackupSet names another Workspace root",
        )

    source = _source_from_backup(verified, source_release=source_release)
    backup_database = verified.path / verified.manifest.sqlite_relative_path
    backup_logical_digest = _read_only_logical_digest(backup_database)
    try:
        live_uri = f"{paths.database.resolve(strict=True).as_uri()}?mode=ro"
        connection = sqlite3.connect(
            live_uri,
            uri=True,
            isolation_level=None,
            timeout=0,
        )
        connection.row_factory = sqlite3.Row
        try:
            _require_exact_source_envelope(
                connection,
                backup=verified,
                source=source,
            )
            if _logical_database_digest(connection) != backup_logical_digest:
                raise _reject(
                    "source_stale",
                    "live Workspace rows or schema differ from the verified BackupSet",
                )
        finally:
            connection.close()
    except Dot6SuccessorUpgradeError:
        raise
    except (OSError, sqlite3.Error, WorkspaceIntegrityError) as exc:
        raise _reject("source_inspection_failed", str(exc)) from exc
    _verify_live_cas(paths, verified)
    return {
        "match": "exact_live_schema8_source",
        "mission_id": DOT6_MISSION_ID,
        "source_release": source_release,
        "backup_manifest_sha256": verified.manifest.manifest_sha256,
        "source_digest": source.digest_sha256,
        "schema_version": binding.schema_version,
        "root_digest_version": binding.root_digest_version,
        "project_commit": binding.project_commit_id,
        "project_root_digest": binding.project_root_digest,
    }


def _insert_revision(
    connection: sqlite3.Connection,
    *,
    kind: str,
    object_id: str,
    revision: int,
    predecessor_revision: int | None,
    payload: Mapping[str, Any],
    authorization_json: str,
    created_at: str,
) -> None:
    identity_kind = IdentityKind(kind)
    revision_table, _head_table = _REVISION_TABLES[identity_kind]
    payload_value = canonical_payload(payload)
    values = {
        "object_id": object_id,
        "revision": revision,
        "payload_json": payload_value.text,
        "payload_digest": payload_value.sha256,
        "predecessor_revision": predecessor_revision,
        "created_actor": UPGRADE_ACTOR,
        "created_session_id": None,
        "created_evidence_id": None,
        "authorization_json": authorization_json,
        "terminal_history_json": "{}",
        "created_at": created_at,
    }
    connection.execute(
        f"INSERT INTO {revision_table}("
        + ", ".join(_REVISION_DIGEST_COLUMNS)
        + ", row_digest) VALUES ("
        + ", ".join("?" for _ in range(len(_REVISION_DIGEST_COLUMNS) + 1))
        + ")",
        (
            *(values[column] for column in _REVISION_DIGEST_COLUMNS),
            _row_digest(revision_table, values),
        ),
    )


def _require_result_shape(
    result_json: str,
    *,
    conversion: _successor_conversion.SuccessorConversionResult,
    commit_no: int,
    root_digest: str,
    transition_digest: str,
) -> Dot6SuccessorUpgradeResult:
    try:
        stored = loads_strict_json_object(result_json)
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise _reject("stored_result_invalid", "stored upgrade result is invalid") from exc
    if set(stored) != {"result", "project_commit", "root_digest", "transition_digest"}:
        raise _reject("stored_result_invalid", "stored upgrade result shape changed")
    body = stored.get("result")
    expected_body_keys = {
        "command_id",
        "source_digest",
        "target_digest",
        "conversion_digest",
        "mission_id",
        "mission_revision",
        "strategy_id",
        "strategy_revision",
    }
    appended = {(item.kind, item.object_id): item for item in conversion.appended_revisions}
    mission = appended[("mission", DOT6_MISSION_ID)]
    strategy = appended[("strategy", DOT6_SUCCESSOR_STRATEGY_ID)]
    expected_body = {
        "command_id": UPGRADE_COMMAND_ID,
        "source_digest": conversion.source_digest,
        "target_digest": conversion.target_digest,
        "conversion_digest": conversion.digest_sha256,
        "mission_id": DOT6_MISSION_ID,
        "mission_revision": mission.revision,
        "strategy_id": DOT6_SUCCESSOR_STRATEGY_ID,
        "strategy_revision": strategy.revision,
    }
    if (
        not isinstance(body, Mapping)
        or set(body) != expected_body_keys
        or dict(body) != expected_body
        or stored["project_commit"] != commit_no
        or stored["root_digest"] != root_digest
        or stored["transition_digest"] != transition_digest
    ):
        raise _reject("stored_result_invalid", "stored upgrade result is stale or corrupt")
    return Dot6SuccessorUpgradeResult(
        **expected_body,
        project_commit=commit_no,
        root_digest=root_digest,
        transition_digest=transition_digest,
    )


def _replay_from_connection(
    connection: sqlite3.Connection,
    *,
    request_digest: str,
    conversion: _successor_conversion.SuccessorConversionResult,
) -> Dot6SuccessorUpgradeResult:
    row = connection.execute(
        "SELECT * FROM command_result WHERE command_id = ?",
        (UPGRADE_COMMAND_ID,),
    ).fetchone()
    if row is None:
        raise _reject(
            "target_ambiguous",
            "schema9 target has no stored .6 successor upgrade result",
        )
    if str(row["actor"]) != UPGRADE_ACTOR or str(row["request_digest"]) != request_digest:
        raise _reject(
            "command_conflict",
            "stable .6 upgrade command identity is bound to another source or target",
        )
    try:
        persisted_result = loads_strict_json_object(str(row["result_json"]))
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise _reject("stored_result_invalid", "stored upgrade result is invalid") from exc
    if canonical_payload(persisted_result).sha256 != str(row["result_digest"]):
        raise _reject("stored_result_invalid", "stored upgrade result digest is corrupt")
    journal = connection.execute(
        "SELECT digest_sha256 FROM transition_journal WHERE command_id = ?",
        (UPGRADE_COMMAND_ID,),
    ).fetchone()
    commit = connection.execute(
        "SELECT root_digest, transition_head_digest FROM project_commit "
        "WHERE commit_no = ? AND command_id = ?",
        (int(row["project_commit_no"]), UPGRADE_COMMAND_ID),
    ).fetchone()
    if journal is None or commit is None or str(commit["transition_head_digest"]) != str(
        journal["digest_sha256"]
    ):
        raise _reject("stored_result_invalid", "stored upgrade commit chain is incomplete")
    return _require_result_shape(
        str(row["result_json"]),
        conversion=conversion,
        commit_no=int(row["project_commit_no"]),
        root_digest=str(commit["root_digest"]),
        transition_digest=str(journal["digest_sha256"]),
    )


def _replay_verified_target_read_only(
    *,
    paths: WorkspacePaths,
    backup: BackupSet,
    request_digest: str,
    conversion: _successor_conversion.SuccessorConversionResult,
) -> Dot6SuccessorUpgradeResult:
    """Reconcile one completed upgrade without entering any writer boundary."""

    connection = open_snapshot_connection(paths.database)
    try:
        if connection.in_transaction:
            raise _reject(
                "upgrade_connection_invalid",
                "schema9 replay opened with an unexpected transaction",
            )
        connection.execute("BEGIN")
        if int(connection.execute("PRAGMA user_version").fetchone()[0]) != 9:
            raise _reject(
                "source_stale",
                "live Workspace changed while schema9 replay was opening",
            )
        result = _replay_from_connection(
            connection,
            request_digest=request_digest,
            conversion=conversion,
        )
        _verify_live_cas(paths, backup)
        WorkspaceStore(paths, DOT6_PROJECT_ID).verify_integrity(
            _connection_override=connection
        )
        connection.execute("ROLLBACK")
        return result
    finally:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        connection.close()


def _apply_transaction(
    connection: sqlite3.Connection,
    *,
    paths: WorkspacePaths,
    backup: BackupSet,
    source: _successor_conversion.SuccessorSourceState,
    conversion: _successor_conversion.SuccessorConversionResult,
    target_canonical_authority: Mapping[str, Any],
    request: Mapping[str, object],
    source_logical_digest: str,
    created_at: str,
    assert_fence_held: Callable[[], None],
    fault_hook: Callable[[str, Mapping[str, Any]], None] | None,
) -> Dot6SuccessorUpgradeResult:
    request_value = canonical_payload(request)
    target_authority_value = canonical_payload(target_canonical_authority)
    if connection.in_transaction:
        raise _reject("upgrade_connection_invalid", "upgrade requires autocommit")
    connection.execute("PRAGMA foreign_keys = OFF")
    if int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 0:
        raise _reject("upgrade_connection_invalid", "cannot suspend foreign keys for v9 DDL")
    try:
        connection.execute("BEGIN EXCLUSIVE")
        assert_fence_held()
        _require_exact_source_envelope(connection, backup=backup, source=source)
        if _logical_database_digest(connection) != source_logical_digest:
            raise _reject(
                "source_stale",
                "live Workspace rows or schema differ from the verified BackupSet",
            )
        if fault_hook is not None:
            fault_hook("after_source_revalidated", {"command_id": UPGRADE_COMMAND_ID})

        migration = load_migrations()[8]
        if migration.version != 9:
            raise _reject("target_schema_invalid", "registered successor migration is absent")
        for statement in _iter_statements(migration.sql):
            connection.execute(statement)
        connection.execute(
            "INSERT INTO schema_migration(version, name, digest_sha256, applied_at) "
            "VALUES (?, ?, ?, ?)",
            (migration.version, migration.name, migration.digest_sha256, created_at),
        )
        connection.execute("PRAGMA user_version = 9")

        authorization_value = canonical_payload(
            {
                "authority_kind": "dot6_successor_upgrade",
                "contract": UPGRADE_CONTRACT,
                "source_contract": DOT6_SOURCE_CONTRACT,
                "target_contract": DOT6_TARGET_CONTRACT,
                "backup_manifest_sha256": backup.manifest.manifest_sha256,
                "source_release": request["source_release"],
                "target_release": request["target_release"],
                "source_digest": conversion.source_digest,
                "target_digest": conversion.target_digest,
                "source_canonical_authority_digest": (
                    backup.manifest.store.canonical_authority_digest
                ),
                "target_canonical_authority_digest": target_authority_value.sha256,
                "retired_heads": [
                    item.to_payload() for item in conversion.retired_heads
                ],
            }
        )
        appended = {(item.kind, item.object_id): item for item in conversion.appended_revisions}
        mission = appended[("mission", DOT6_MISSION_ID)]
        strategy = appended[("strategy", DOT6_SUCCESSOR_STRATEGY_ID)]
        _insert_revision(
            connection,
            kind=mission.kind,
            object_id=mission.object_id,
            revision=mission.revision,
            predecessor_revision=(
                None if mission.predecessor is None else mission.predecessor.revision
            ),
            payload=mission.payload,
            authorization_json=authorization_value.text,
            created_at=created_at,
        )
        _insert_revision(
            connection,
            kind=strategy.kind,
            object_id=strategy.object_id,
            revision=strategy.revision,
            predecessor_revision=None,
            payload=strategy.payload,
            authorization_json=authorization_value.text,
            created_at=created_at,
        )

        connection.execute(
            "UPDATE mission_head SET revision = ?, payload_digest = ?, "
            "project_commit_no = ? WHERE object_id = ? AND revision = ? "
            "AND payload_digest = ?",
            (
                mission.revision,
                mission.payload_digest,
                int(backup.manifest.store.project_commit_id) + 1,
                DOT6_MISSION_ID,
                mission.predecessor.revision,
                mission.predecessor.payload_digest,
            ),
        )
        if int(connection.execute("SELECT changes()").fetchone()[0]) != 1:
            raise _reject("source_stale", "Mission head changed before successor append")
        connection.execute(
            "INSERT INTO strategy_head(object_id, revision, payload_digest, project_commit_no) "
            "VALUES (?, ?, ?, ?)",
            (
                strategy.object_id,
                strategy.revision,
                strategy.payload_digest,
                int(backup.manifest.store.project_commit_id) + 1,
            ),
        )
        for retired in conversion.retired_heads:
            head_table = _REVISION_TABLES[IdentityKind(retired.kind)][1]
            connection.execute(
                f"DELETE FROM {head_table} WHERE object_id = ? AND revision = ? "
                "AND payload_digest = ?",
                (retired.object_id, retired.revision, retired.payload_digest),
            )
            if int(connection.execute("SELECT changes()").fetchone()[0]) != 1:
                raise _reject("source_stale", "obsolete placeholder head changed")

        high_watermark = int(
            connection.execute("SELECT COALESCE(MAX(epoch), 0) FROM writer_epoch").fetchone()[0]
        )
        writer_epoch = high_watermark + 1
        writer_values = {
            "epoch": writer_epoch,
            "project_id": DOT6_PROJECT_ID,
            "owner": UPGRADE_ACTOR,
            "lifecycle": "quiesced",
            "creation_basis": UPGRADE_COMMAND_ID,
            "predecessor_epoch": high_watermark or None,
            "takeover_evidence_json": None,
            "created_at": created_at,
            "closed_at": created_at,
        }
        connection.execute(
            "INSERT INTO writer_epoch("
            + ", ".join(_WRITER_DIGEST_COLUMNS)
            + ", row_digest) VALUES ("
            + ", ".join("?" for _ in range(len(_WRITER_DIGEST_COLUMNS) + 1))
            + ")",
            (
                *(writer_values[column] for column in _WRITER_DIGEST_COLUMNS),
                _writer_digest(writer_values),
            ),
        )

        metadata = connection.execute(
            "SELECT * FROM workspace_metadata WHERE singleton = 1"
        ).fetchone()
        assert metadata is not None
        commit_no = int(metadata["current_project_commit"]) + 1
        journals = _validated_transition_journal_chain(
            connection,
            project_id=DOT6_PROJECT_ID,
        )
        sequence_no = len(journals) + 1
        empty_value = canonical_payload([])
        # ``changed_heads`` is the Store's revision-advance projection.  Exact
        # retirements are separately explicit in successor authorization so a
        # historical revision is never misreported as newly advanced here.
        changed_heads = sorted(
            f"{item.kind}:{item.object_id}@{item.revision}"
            for item in conversion.appended_revisions
        )
        changed_heads_value = canonical_payload(changed_heads)
        journal_body = {
            "sequence_no": sequence_no,
            "project_id": DOT6_PROJECT_ID,
            "project_commit_no": commit_no,
            "command_id": UPGRADE_COMMAND_ID,
            "command_kind": UPGRADE_COMMAND_KIND,
            "request_digest": request_value.sha256,
            "actor": UPGRADE_ACTOR,
            "writer_epoch": writer_epoch,
            "changed_heads": changed_heads,
            "auxiliary_writes_digest": empty_value.sha256,
            "evidence_head_advances_digest": empty_value.sha256,
            "authorization_digest": authorization_value.sha256,
            "canonical_effect": "exact_authorized_delta",
            "predecessor_digest": metadata["transition_head_digest"],
            "created_at": created_at,
        }
        transition_digest = canonical_payload(journal_body).sha256
        connection.execute(
            "INSERT INTO project_commit(commit_no, project_id, root_digest, "
            "canonical_authority_digest, transition_head_digest, command_id, "
            "created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                commit_no,
                DOT6_PROJECT_ID,
                "0" * 64,
                target_authority_value.sha256,
                transition_digest,
                UPGRADE_COMMAND_ID,
                UPGRADE_ACTOR,
                created_at,
            ),
        )
        connection.execute(
            "INSERT INTO transition_journal(sequence_no, project_id, project_commit_no, "
            "command_id, command_kind, request_digest, actor, writer_epoch, "
            "changed_heads_json, auxiliary_writes_json, auxiliary_writes_digest, "
            "evidence_head_advances_json, evidence_head_advances_digest, "
            "authorization_json, canonical_effect, predecessor_digest, digest_sha256, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', ?, '[]', ?, ?, "
            "'exact_authorized_delta', ?, ?, ?)",
            (
                sequence_no,
                DOT6_PROJECT_ID,
                commit_no,
                UPGRADE_COMMAND_ID,
                UPGRADE_COMMAND_KIND,
                request_value.sha256,
                UPGRADE_ACTOR,
                writer_epoch,
                changed_heads_value.text,
                empty_value.sha256,
                empty_value.sha256,
                authorization_value.text,
                metadata["transition_head_digest"],
                transition_digest,
                created_at,
            ),
        )
        root_digest = _workspace_root_digest_for_connection(
            connection,
            project_id=DOT6_PROJECT_ID,
            canonical_authority_digest=target_authority_value.sha256,
            root_digest_version=5,
            operating_mode="mission_runtime",
        )
        connection.execute(
            "UPDATE project_commit SET root_digest = ? WHERE commit_no = ?",
            (root_digest, commit_no),
        )
        result_body = {
            "command_id": UPGRADE_COMMAND_ID,
            "source_digest": conversion.source_digest,
            "target_digest": conversion.target_digest,
            "conversion_digest": conversion.digest_sha256,
            "mission_id": DOT6_MISSION_ID,
            "mission_revision": mission.revision,
            "strategy_id": DOT6_SUCCESSOR_STRATEGY_ID,
            "strategy_revision": strategy.revision,
        }
        result_value = canonical_payload(
            {
                "result": result_body,
                "project_commit": commit_no,
                "root_digest": root_digest,
                "transition_digest": transition_digest,
            }
        )
        connection.execute(
            "INSERT INTO command_result(command_id, actor, request_digest, writer_epoch, "
            "result_digest, result_json, project_commit_no, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                UPGRADE_COMMAND_ID,
                UPGRADE_ACTOR,
                request_value.sha256,
                writer_epoch,
                result_value.sha256,
                result_value.text,
                commit_no,
                created_at,
            ),
        )
        connection.execute(
            "UPDATE workspace_metadata SET application_version = ?, schema_version = 9, "
            "current_project_commit = ?, current_root_digest = ?, "
            "transition_head_digest = ?, updated_at = ?, operating_mode = "
            "'mission_runtime', root_digest_version = 5, canonical_authority_json = ?, "
            "canonical_authority_digest = ? WHERE singleton = 1",
            (
                APPLICATION_VERSION,
                commit_no,
                root_digest,
                transition_digest,
                created_at,
                target_authority_value.text,
                target_authority_value.sha256,
            ),
        )

        if _owner_heads(connection) != conversion.resulting_heads:
            raise _reject("target_state_invalid", "successor head projection is incomplete")
        if schema_object_digest(connection) != _expected_schema_object_digest_for_version(9):
            raise _reject("target_schema_invalid", "schema9 object contract changed")
        _validated_writer_epoch_chain(
            connection,
            project_id=DOT6_PROJECT_ID,
            current_writer_epoch=None,
        )
        _validated_transition_journal_chain(connection, project_id=DOT6_PROJECT_ID)
        assert_fence_held()
        _verify_live_cas(paths, backup)
        violations = tuple(connection.execute("PRAGMA foreign_key_check"))
        if violations:
            raise _reject("target_integrity_failed", "successor transaction has foreign-key violations")
        if fault_hook is not None:
            fault_hook("before_upgrade_commit", {"command_id": UPGRADE_COMMAND_ID})
        connection.execute("COMMIT")
        return _require_result_shape(
            result_value.text,
            conversion=conversion,
            commit_no=commit_no,
            root_digest=root_digest,
            transition_digest=transition_digest,
        )
    except BaseException:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise
    finally:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        connection.execute("PRAGMA foreign_keys = ON")
        if int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 1:
            raise _reject("upgrade_connection_invalid", "foreign keys were not restored")


def upgrade_dot6_successor_in_place(
    *,
    backup: BackupSet,
    source_release: str,
    target_release: str,
    target_canonical_snapshot: CanonicalStateSnapshot,
    _clock: Callable[[], str] = _utc_now,
    _fault_hook: Callable[[str, Mapping[str, Any]], None] | None = None,
) -> Dot6SuccessorUpgradeResult:
    """Apply or reconcile the one exact inactive ``.6`` successor command."""

    if type(backup) is not BackupSet:
        raise _reject("verified_backup_required", "upgrade requires an exact BackupSet")
    if not isinstance(source_release, str) or _GIT_SHA_RE.fullmatch(source_release) is None:
        raise _reject("source_release_invalid", "source release must be an exact Git SHA")
    if not isinstance(target_release, str) or _GIT_SHA_RE.fullmatch(target_release) is None:
        raise _reject("target_release_invalid", "target release must be an exact Git SHA")
    try:
        target_authority = _verified_live_canonical_authority(target_canonical_snapshot)
    except (TypeError, WorkspaceIntegrityError) as exc:
        raise _reject("target_canonical_authority_invalid", str(exc)) from exc
    if target_authority["source_commit"] != target_release:
        raise _reject(
            "target_canonical_authority_invalid",
            "target canonical authority is not bound to the target release",
        )
    target_authority_value = canonical_payload(target_authority)
    try:
        verified = _verify_backup_for_trust_transition(backup)
    except RecoveryError as exc:
        raise _reject(exc.code, str(exc)) from exc
    if verified != backup:
        raise _reject("stale_backup", "BackupSet differs from current verified bytes")
    binding = verified.manifest.store
    if (
        binding.project_id != DOT6_PROJECT_ID
        or binding.schema_version != 8
        or binding.operating_mode != "mission_runtime"
        or binding.root_digest_version != 4
        or binding.current_writer_epoch is not None
        or binding.writer_lifecycle
        not in {RecoveryLifecycle.OFFLINE.value, RecoveryLifecycle.QUIESCED.value}
        or verified.manifest.canonical.source_commit != source_release
    ):
        raise _reject(
            "source_envelope_invalid",
            "BackupSet is not the exact quiesced .6 schema8/root4 source release",
        )
    paths = _owning_paths(verified)
    if paths.root_identity != binding.root_identity:
        raise _reject("source_envelope_invalid", "BackupSet names another Workspace root")

    source, conversion = _conversion_from_backup(
        verified,
        source_release=source_release,
        target_release=target_release,
    )
    request = _request_payload(
        backup=verified,
        source_release=source_release,
        target_release=target_release,
        source=source,
        conversion=conversion,
        target_canonical_authority_digest=target_authority_value.sha256,
    )
    source_database = verified.path / verified.manifest.sqlite_relative_path
    source_logical_digest = _read_only_logical_digest(source_database)
    _verify_live_cas(paths, verified)

    try:
        version_connection = open_snapshot_connection(paths.database)
        try:
            live_version = int(
                version_connection.execute("PRAGMA user_version").fetchone()[0]
            )
        finally:
            version_connection.close()
        if live_version == 9:
            return _replay_verified_target_read_only(
                paths=paths,
                backup=verified,
                request_digest=canonical_payload(request).sha256,
                conversion=conversion,
            )
        if live_version != 8:
            raise _reject(
                "source_stale",
                "live Workspace is neither the exact schema8 source nor its schema9 result",
            )

        with _acquire_migration_lease(
            paths,
            migration_id=UPGRADE_LEASE_ID,
            actor=UPGRADE_ACTOR,
            fault_hook=_fault_hook,
        ) as lease:
            lease.assert_held()
            fresh = _verify_backup_for_trust_transition(verified)
            if fresh != verified:
                raise _reject("stale_backup", "BackupSet changed before upgrade fence")
            _verify_live_cas(paths, fresh)
            connection = _connect_workspace(paths.database)
            try:
                if int(connection.execute("PRAGMA user_version").fetchone()[0]) != 8:
                    raise _reject(
                        "source_stale",
                        "live Workspace changed before the schema8 migration fence",
                    )
                result = _apply_transaction(
                    connection,
                    paths=paths,
                    backup=fresh,
                    source=source,
                    conversion=conversion,
                    target_canonical_authority=target_authority,
                    request=request,
                    source_logical_digest=source_logical_digest,
                    created_at=_clock(),
                    assert_fence_held=lease.assert_held,
                    fault_hook=_fault_hook,
                )
            finally:
                connection.close()
            lease.assert_held()
            _verify_live_cas(paths, fresh)
            WorkspaceStore(paths, DOT6_PROJECT_ID).verify_integrity()
            return result
    except Dot6SuccessorUpgradeError:
        raise
    except (MigrationExecutionError, WorkspaceIntegrityError, WorkspaceSchemaError) as exc:
        raise _reject("upgrade_integrity_failed", str(exc)) from exc
    except sqlite3.Error as exc:
        raise _reject("upgrade_sqlite_failed", str(exc)) from exc


__all__ = [
    "Dot6SuccessorUpgradeError",
    "Dot6SuccessorUpgradeResult",
    "UPGRADE_COMMAND_ID",
    "UPGRADE_CONTRACT",
    "inspect_exact_live_dot6_successor_source",
    "upgrade_dot6_successor_in_place",
]
