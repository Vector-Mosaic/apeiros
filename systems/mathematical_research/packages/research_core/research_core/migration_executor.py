"""Exclusive, side-by-side execution for a verified offline migration plan.

This module owns no startup hook and cannot select a live workspace root.  It
copies the SQLite image from an already verified :class:`BackupSet` into the
owning workspace's recovery directory, applies only the suffix named by the
``OfflineMigrationPlan``, and leaves an operator-inspectable recovery artifact.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import sqlite3
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

from .json_support import canonical_json_bytes, loads_strict_json_bytes
from .observability import (
    NOOP_WORKSPACE_OBSERVER,
    EventKind,
    ObservationEnvironment,
    ObservationLevel,
    WorkspaceObserver,
    emit_event_safely,
)
from .workspace_paths import WorkspacePathError, WorkspacePaths
from .workspace_operation_lease import (
    HeldKernelLease,
    KernelLeaseError,
    acquire_kernel_lease,
)
from .workspace_recovery import (
    BackupSet,
    OfflineMigrationPlan,
    RecoveryError,
    RecoveryLifecycle,
    verify_backup_set,
)
from .workspace_schema import (
    SCHEMA_VERSION,
    SchemaVerification,
    WorkspaceSchemaError,
    _OfflineMigrationExecution,
    _applied_migrations,
    _apply_offline_migration_plan,
    _connect_workspace,
    _iter_statements,
    _offline_migration_capability,
    load_migrations,
    migration_set_digest,
    schema_object_digest,
    verify_connection_profile,
    verify_schema,
)


_MIGRATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_ATTEMPT_FILE_RE = re.compile(r"^attempt-(?P<number>[0-9]{4})\.started\.json$")
_OUTCOME_FILE_RE = re.compile(r"^attempt-(?P<number>[0-9]{4})\.outcome\.json$")


class MigrationExecutionError(RuntimeError):
    """Closed failure from one inactive migration execution attempt."""

    def __init__(
        self, code: str, message: str, *, artifact: Path | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.artifact = artifact


@dataclass(frozen=True, slots=True)
class OfflineMigrationResult:
    migration_id: str
    artifact: Path
    database: Path
    attempt_id: str
    source_schema_version: int
    target_schema_version: int
    plan_sha256: str
    backup_manifest_sha256: str
    pre_logical_sha256: str
    post_logical_sha256: str
    migration_history_count: int
    lifecycle: RecoveryLifecycle = RecoveryLifecycle.VERIFIED_READ_ONLY
    selected_live_root: bool = False
    mission_auto_resume: bool = False
    canonical_effect: str = "none"


def _now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    length = 0
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
            length += len(chunk)
    return digest.hexdigest(), length


def _fsync_directory(path: Path) -> None:
    """Persist directory entry changes where the platform exposes that primitive."""

    if os.name == "nt":
        return
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _plan_payload(plan: OfflineMigrationPlan) -> dict[str, Any]:
    return {
        "current_schema_version": plan.current_schema_version,
        "target_schema_version": plan.target_schema_version,
        "verified_backup_manifest_sha256": plan.verified_backup_manifest_sha256,
        "applied_history_sha256": plan.applied_history_sha256,
        "pending_migrations": [list(item) for item in plan.pending_migrations],
        "lifecycle": RecoveryLifecycle(plan.lifecycle).value,
        "automatic": plan.automatic,
        "downgrade": plan.downgrade,
    }


def _write_exclusive(path: Path, payload: Mapping[str, Any]) -> None:
    raw = canonical_json_bytes(payload)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb", closefd=True) as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        _fsync_directory(path.parent)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def _replace_state(path: Path, payload: Mapping[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    raw = canonical_json_bytes(payload)
    try:
        with temporary.open("xb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _read_object(path: Path, *, code: str) -> dict[str, Any]:
    try:
        value = loads_strict_json_bytes(path.read_bytes())
    except Exception as exc:
        raise MigrationExecutionError(
            code, f"migration state is unreadable: {exc}", artifact=path.parent
        ) from exc
    if not isinstance(value, dict):
        raise MigrationExecutionError(
            code, "migration state is not an object", artifact=path.parent
        )
    return value


@contextmanager
def _acquire_migration_lease(
    paths: WorkspacePaths,
    *,
    migration_id: str,
    actor: str,
    fault_hook: Callable[[str, Mapping[str, Any]], None] | None,
) -> Iterator[HeldKernelLease]:
    """Hold one kernel-released lease without treating file existence as authority."""

    lock_path = paths.recovery / f".migration-{migration_id}.executor.lock"
    try:
        with acquire_kernel_lease(
            lock_path,
            format_name="research-workspace-migration-lock-v1",
            scope={"migration_id": migration_id, "actor": actor},
        ) as lease:
            if fault_hook is not None:
                fault_hook("after_lock_acquired", {"lease_id": lease.lease_id})
            yield lease
    except KernelLeaseError as exc:
        if exc.code == "kernel_lease_unsafe":
            raise MigrationExecutionError(
                "migration_lock_unsafe",
                "migration lease path is a symlink",
                artifact=lock_path,
            ) from exc
        if exc.code == "kernel_lease_busy":
            raise MigrationExecutionError(
                "migration_executor_busy",
                "migration artifact is already owned by another executor",
                artifact=paths.recovery / f"migration-{migration_id}",
            ) from exc
        raise


def _logical_database_digest(connection: sqlite3.Connection) -> str:
    """Bind schema, user version, and every application row independent of pages."""

    tables = tuple(
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    )
    payload: list[dict[str, Any]] = []
    for table in tables:
        if '"' in table:
            raise MigrationExecutionError(
                "migration_source_invalid", "unsafe table identity"
            )
        rows = [
            [repr(value) for value in tuple(row)]
            for row in connection.execute(f'SELECT * FROM "{table}"')
        ]
        rows.sort()
        payload.append({"table": table, "rows": rows})
    return _digest(
        canonical_json_bytes(
            {
                "user_version": int(
                    connection.execute("PRAGMA user_version").fetchone()[0]
                ),
                "schema_object_sha256": schema_object_digest(connection),
                "tables": payload,
            }
        )
    )


def _read_only_logical_digest(database: Path) -> str:
    uri = f"{database.resolve().as_uri()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True, isolation_level=None)
    try:
        connection.row_factory = sqlite3.Row
        return _logical_database_digest(connection)
    finally:
        connection.close()


def _validate_plan(
    plan: OfflineMigrationPlan, backup: BackupSet
) -> tuple[BackupSet, str]:
    if not isinstance(plan, OfflineMigrationPlan):
        raise MigrationExecutionError(
            "migration_plan_required", "executor requires OfflineMigrationPlan"
        )
    if not isinstance(backup, BackupSet):
        raise MigrationExecutionError(
            "verified_backup_required", "executor requires BackupSet"
        )
    try:
        verified = verify_backup_set(backup.path)
    except RecoveryError as exc:
        raise MigrationExecutionError(exc.code, str(exc), artifact=backup.path) from exc
    if verified.manifest.manifest_sha256 != backup.manifest.manifest_sha256:
        raise MigrationExecutionError(
            "verified_backup_required", "BackupSet object is stale"
        )
    if plan.automatic or plan.downgrade:
        raise MigrationExecutionError(
            "automatic_migration_forbidden",
            "migration must be explicit and forward-only",
        )
    if RecoveryLifecycle(plan.lifecycle) not in {
        RecoveryLifecycle.OFFLINE,
        RecoveryLifecycle.QUIESCED,
    }:
        raise MigrationExecutionError(
            "migration_requires_offline", "migration requires exclusive pre-start state"
        )
    store = verified.manifest.store
    if store.writer_lifecycle not in {
        RecoveryLifecycle.OFFLINE.value,
        RecoveryLifecycle.QUIESCED.value,
    }:
        raise MigrationExecutionError(
            "migration_requires_offline", "verified source was not quiescent"
        )
    if store.current_writer_epoch is not None:
        raise MigrationExecutionError(
            "migration_requires_offline", "verified source retains a writer epoch"
        )
    if (
        plan.verified_backup_manifest_sha256 != verified.manifest.manifest_sha256
        or plan.current_schema_version != store.schema_version
        or plan.applied_history_sha256 != store.migration_history_sha256
    ):
        raise MigrationExecutionError(
            "migration_plan_stale", "plan differs from its verified backup"
        )
    if (
        plan.target_schema_version > SCHEMA_VERSION
        or plan.target_schema_version <= plan.current_schema_version
    ):
        raise MigrationExecutionError(
            "migration_target_invalid",
            "plan target is outside registered forward authority",
        )
    registered = {item.version: item for item in load_migrations()}
    expected_pending = tuple(
        (version, registered[version].name, registered[version].digest_sha256)
        for version in range(
            plan.current_schema_version + 1, plan.target_schema_version + 1
        )
        if version in registered
    )
    if plan.pending_migrations != expected_pending:
        raise MigrationExecutionError(
            "migration_plan_stale", "pending suffix differs from package authority"
        )
    plan_sha256 = _digest(canonical_json_bytes(_plan_payload(plan)))
    return verified, plan_sha256


def _artifact_paths(
    verified: BackupSet, migration_id: str
) -> tuple[WorkspacePaths, Path]:
    if not _MIGRATION_ID_RE.fullmatch(migration_id):
        raise MigrationExecutionError(
            "migration_id_invalid", "migration ID is not portable"
        )
    workspace_root = verified.path.resolve(strict=True).parent.parent
    try:
        paths = WorkspacePaths.from_root(workspace_root)
        paths.revalidate_physical(require_root=True)
    except WorkspacePathError as exc:
        raise MigrationExecutionError("migration_path_invalid", str(exc)) from exc
    if paths.backups.resolve(strict=True) != verified.path.resolve(strict=True).parent:
        raise MigrationExecutionError(
            "migration_path_invalid", "backup is outside the owning workspace"
        )
    paths.recovery.mkdir(mode=0o700, exist_ok=True)
    artifact = (paths.recovery / f"migration-{migration_id}").resolve(strict=False)
    if artifact.parent != paths.recovery.resolve(strict=True):
        raise MigrationExecutionError(
            "migration_path_invalid", "migration artifact escaped recovery"
        )
    return paths, artifact


def _prepare_artifact(
    *,
    paths: WorkspacePaths,
    artifact: Path,
    verified: BackupSet,
    plan: OfflineMigrationPlan,
    plan_sha256: str,
    lease_id: str,
    fault_hook: Callable[[str, Mapping[str, Any]], None] | None,
) -> tuple[Path, dict[str, Any]]:
    database = artifact / "workspace.sqlite3"
    state_path = artifact / "migration_state.json"
    source = verified.path / "workspace.sqlite3"
    source_sha256, source_length = _sha256_file(source)
    if (source_sha256, source_length) != (
        verified.manifest.sqlite_sha256,
        verified.manifest.sqlite_length,
    ):
        raise MigrationExecutionError(
            "backup_sqlite_corrupt", "verified source bytes changed"
        )
    source_logical_sha256 = _read_only_logical_digest(source)
    if not artifact.exists():
        stage_prefix = f".stage-{artifact.name}-"
        for candidate in paths.recovery.iterdir():
            if not candidate.name.startswith(stage_prefix):
                continue
            if candidate.is_symlink() or not candidate.is_dir():
                raise MigrationExecutionError(
                    "migration_artifact_invalid",
                    "staged migration artifact is not a plain directory",
                    artifact=candidate,
                )
            shutil.rmtree(candidate)
        stage = paths.recovery / f"{stage_prefix}{lease_id}"
        stage_database = stage / database.name
        stage_state = stage / state_path.name
        published = False
        try:
            stage.mkdir(mode=0o700)
            if fault_hook is not None:
                fault_hook("after_artifact_stage_created", {"stage": stage.name})
            shutil.copyfile(source, stage_database)
            os.chmod(
                stage_database,
                stat.S_IREAD | stat.S_IWRITE if os.name == "nt" else 0o600,
            )
            with stage_database.open("r+b") as handle:
                os.fsync(handle.fileno())
            staged_logical_sha256 = _read_only_logical_digest(stage_database)
            if staged_logical_sha256 != source_logical_sha256:
                raise MigrationExecutionError(
                    "migration_artifact_invalid",
                    "staged database differs from the verified logical source",
                    artifact=stage,
                )
            state = {
                "format": "research-workspace-offline-migration-v2",
                "migration_id": artifact.name.removeprefix("migration-"),
                "plan_sha256": plan_sha256,
                "backup_manifest_sha256": verified.manifest.manifest_sha256,
                "source_sqlite_sha256": source_sha256,
                "source_sqlite_length": source_length,
                "source_logical_sha256": source_logical_sha256,
                "source_schema_version": plan.current_schema_version,
                "target_schema_version": plan.target_schema_version,
                "attempt_count": 0,
                "active_attempt_id": None,
                "status": "ready",
                "selected_live_root": False,
                "mission_auto_resume": False,
                "canonical_effect": "none",
            }
            _write_exclusive(stage_state, state)
            _fsync_directory(stage)
            if fault_hook is not None:
                fault_hook(
                    "after_initial_state_fsynced",
                    {
                        "stage": stage.name,
                        "source_logical_sha256": source_logical_sha256,
                    },
                )
            os.rename(stage, artifact)
            published = True
            _fsync_directory(paths.recovery)
            if fault_hook is not None:
                fault_hook("after_artifact_published", {"artifact": artifact.name})
            return database, state
        finally:
            if not published and stage.exists():
                shutil.rmtree(stage, ignore_errors=True)
    if (
        artifact.is_symlink()
        or not artifact.is_dir()
        or database.is_symlink()
        or not database.is_file()
    ):
        raise MigrationExecutionError(
            "migration_artifact_invalid",
            "migration artifact is not a plain recovery tree",
            artifact=artifact,
        )
    state = _read_object(state_path, code="migration_artifact_invalid")
    expected = {
        "format": "research-workspace-offline-migration-v2",
        "migration_id": artifact.name.removeprefix("migration-"),
        "plan_sha256": plan_sha256,
        "backup_manifest_sha256": verified.manifest.manifest_sha256,
        "source_sqlite_sha256": source_sha256,
        "source_sqlite_length": source_length,
        "source_logical_sha256": source_logical_sha256,
        "source_schema_version": plan.current_schema_version,
        "target_schema_version": plan.target_schema_version,
        "selected_live_root": False,
        "mission_auto_resume": False,
        "canonical_effect": "none",
    }
    if any(state.get(key) != value for key, value in expected.items()):
        raise MigrationExecutionError(
            "migration_artifact_stale",
            "artifact differs from plan or backup",
            artifact=artifact,
        )
    if not isinstance(state.get("source_logical_sha256"), str):
        raise MigrationExecutionError(
            "migration_artifact_invalid",
            "artifact lacks its exact source logical digest",
            artifact=artifact,
        )
    if state.get("status") == "passed":
        raise MigrationExecutionError(
            "migration_already_succeeded",
            "migration artifact already passed",
            artifact=artifact,
        )
    if state.get("status") not in {
        "ready",
        "running",
        "retryable",
        "reconciliation_required",
    }:
        raise MigrationExecutionError(
            "migration_reconciliation_required",
            "migration artifact is not safely retryable",
            artifact=artifact,
        )
    return database, state


def _expected_histories(
    verified: BackupSet,
    plan: OfflineMigrationPlan,
) -> tuple[dict[int, tuple[str, str]], dict[int, tuple[str, str]]]:
    source = {
        item.version: (item.name, item.digest_sha256)
        for item in verified.manifest.store.migration_history
    }
    target = dict(source)
    target.update(
        {
            version: (name, digest_sha256)
            for version, name, digest_sha256 in plan.pending_migrations
        }
    )
    return source, target


def _attempt_receipts(
    *,
    artifact: Path,
    migration_id: str,
    state: Mapping[str, Any],
    plan: OfflineMigrationPlan,
    verified: BackupSet,
    plan_sha256: str,
) -> tuple[dict[int, dict[str, Any]], dict[int, dict[str, Any]]]:
    started: dict[int, dict[str, Any]] = {}
    outcomes: dict[int, dict[str, Any]] = {}
    for path in artifact.glob("attempt-*.json"):
        started_match = _ATTEMPT_FILE_RE.fullmatch(path.name)
        outcome_match = _OUTCOME_FILE_RE.fullmatch(path.name)
        if started_match is None and outcome_match is None:
            raise MigrationExecutionError(
                "migration_reconciliation_required",
                "migration artifact contains an unknown attempt receipt",
                artifact=artifact,
            )
        number = int((started_match or outcome_match).group("number"))
        payload = _read_object(path, code="migration_reconciliation_required")
        expected = {
            "format": "research-workspace-migration-attempt-v1",
            "attempt_id": f"{migration_id}.attempt.{number:04d}",
            "plan_sha256": plan_sha256,
            "backup_manifest_sha256": verified.manifest.manifest_sha256,
            "source_schema_version": plan.current_schema_version,
            "target_schema_version": plan.target_schema_version,
            "selected_live_root": False,
            "mission_auto_resume": False,
            "canonical_effect": "none",
        }
        if any(payload.get(key) != value for key, value in expected.items()):
            raise MigrationExecutionError(
                "migration_reconciliation_required",
                "attempt receipt differs from the exact plan or no-effect boundary",
                artifact=artifact,
            )
        if started_match is not None and (
            payload.get("status") != "started"
            or not isinstance(payload.get("actor"), str)
            or not payload.get("actor")
            or not isinstance(payload.get("started_at"), str)
            or not payload.get("started_at")
        ):
            raise MigrationExecutionError(
                "migration_reconciliation_required",
                "started receipt is not a complete immutable attempt witness",
                artifact=artifact,
            )
        target = started if started_match is not None else outcomes
        target[number] = payload
    if tuple(sorted(started)) != tuple(range(1, len(started) + 1)):
        raise MigrationExecutionError(
            "migration_reconciliation_required",
            "migration attempt sequence is not contiguous",
            artifact=artifact,
        )
    if any(number not in started for number in outcomes):
        raise MigrationExecutionError(
            "migration_reconciliation_required",
            "migration outcome lacks its started receipt",
            artifact=artifact,
        )
    attempt_count = state.get("attempt_count")
    if (
        isinstance(attempt_count, bool)
        or not isinstance(attempt_count, int)
        or attempt_count < 0
        or attempt_count > len(started)
    ):
        raise MigrationExecutionError(
            "migration_artifact_invalid",
            "migration state attempt count is invalid",
            artifact=artifact,
        )
    return started, outcomes


@dataclass(frozen=True, slots=True)
class _DatabaseReconciliation:
    classification: str
    logical_sha256: str
    history_count: int
    verification: Any | None = None
    execution: Mapping[str, Any] | None = None


@lru_cache(maxsize=None)
def _expected_target_schema_object_digest(target_schema_version: int) -> str:
    """Build the exact registered schema prefix for one historical target."""

    migrations = tuple(
        item for item in load_migrations() if item.version <= target_schema_version
    )
    if not migrations or migrations[-1].version != target_schema_version:
        raise WorkspaceSchemaError("migration target is not registered")
    connection = sqlite3.connect(":memory:", isolation_level=None)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        for migration in migrations:
            for statement in _iter_statements(migration.sql):
                connection.execute(statement)
        return schema_object_digest(connection)
    finally:
        connection.close()


def _verify_target_schema(
    connection: sqlite3.Connection,
    *,
    target_schema_version: int,
) -> SchemaVerification:
    """Verify an exact registered migration target, including historical ones."""

    if target_schema_version == SCHEMA_VERSION:
        return verify_schema(connection)
    migrations = tuple(
        item for item in load_migrations() if item.version <= target_schema_version
    )
    if not migrations or migrations[-1].version != target_schema_version:
        raise WorkspaceSchemaError("migration target is not registered")
    expected_history = {
        item.version: (item.name, item.digest_sha256) for item in migrations
    }
    if _applied_migrations(connection) != expected_history:
        raise WorkspaceSchemaError(
            "applied migration set does not match target package authority"
        )
    version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    if version != target_schema_version:
        raise WorkspaceSchemaError("workspace user_version does not match migration target")
    profile = verify_connection_profile(connection)
    actual_object_digest = schema_object_digest(connection)
    if actual_object_digest != _expected_target_schema_object_digest(
        target_schema_version
    ):
        raise WorkspaceSchemaError("workspace target schema object digest mismatch")
    integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
    if integrity != "ok":
        raise WorkspaceSchemaError(f"SQLite integrity_check failed: {integrity}")
    violations = tuple(
        tuple(row) for row in connection.execute("PRAGMA foreign_key_check")
    )
    if violations:
        raise WorkspaceSchemaError("workspace contains foreign key violations")
    return SchemaVerification(
        schema_version=version,
        migration_digest=migration_set_digest(migrations),
        schema_object_digest=actual_object_digest,
        integrity_check=integrity,
        foreign_key_violations=violations,
        connection_profile=profile,
    )


def _inspect_database(
    connection: sqlite3.Connection,
    *,
    state: Mapping[str, Any],
    plan: OfflineMigrationPlan,
    verified: BackupSet,
    plan_sha256: str,
) -> _DatabaseReconciliation:
    integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
    violations = tuple(connection.execute("PRAGMA foreign_key_check"))
    if integrity != "ok" or violations:
        return _DatabaseReconciliation("ambiguous", "", 0)
    logical_sha256 = _logical_database_digest(connection)
    user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    metadata_row = connection.execute(
        "SELECT schema_version FROM workspace_metadata WHERE singleton = 1"
    ).fetchone()
    metadata_version = int(metadata_row[0]) if metadata_row is not None else -1
    history = _applied_migrations(connection)
    source_history, target_history = _expected_histories(verified, plan)
    execution_rows: tuple[sqlite3.Row, ...] = ()
    marker_table = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='migration_execution'"
    ).fetchone()
    if marker_table is not None:
        execution_rows = tuple(
            connection.execute(
                "SELECT * FROM migration_execution WHERE execution_id = ?",
                (f"migration.{state['migration_id']}",),
            )
        )
    if (
        user_version == plan.current_schema_version
        and metadata_version == plan.current_schema_version
        and history == source_history
        and not execution_rows
        and logical_sha256 == state["source_logical_sha256"]
    ):
        return _DatabaseReconciliation("exact_source", logical_sha256, len(history))
    if (
        user_version == plan.target_schema_version
        and metadata_version == plan.target_schema_version
        and history == target_history
        and len(execution_rows) == 1
    ):
        row = dict(execution_rows[0])
        expected = {
            "execution_id": f"migration.{state['migration_id']}",
            "source_schema_version": plan.current_schema_version,
            "target_schema_version": plan.target_schema_version,
            "verified_backup_manifest_sha256": verified.manifest.manifest_sha256,
            "applied_history_sha256": plan.applied_history_sha256,
            "plan_sha256": plan_sha256,
            "status": "applied",
            "canonical_effect": "none",
        }
        if any(row.get(key) != value for key, value in expected.items()):
            return _DatabaseReconciliation("ambiguous", logical_sha256, len(history))
        try:
            verification = _verify_target_schema(
                connection,
                target_schema_version=plan.target_schema_version,
            )
        except Exception:
            return _DatabaseReconciliation("ambiguous", logical_sha256, len(history))
        return _DatabaseReconciliation(
            "exact_commit",
            logical_sha256,
            len(history),
            verification,
            row,
        )
    return _DatabaseReconciliation("ambiguous", logical_sha256, len(history))


def _seal_database(connection: sqlite3.Connection, *, artifact: Path) -> None:
    connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    mode = str(
        connection.execute("PRAGMA journal_mode = DELETE").fetchone()[0]
    ).casefold()
    if mode != "delete":
        raise MigrationExecutionError(
            "migration_verification_failed",
            "side-by-side image did not seal",
            artifact=artifact,
        )


def _result_from_values(
    *,
    migration_id: str,
    artifact: Path,
    database: Path,
    attempt_id: str,
    plan: OfflineMigrationPlan,
    plan_sha256: str,
    verified: BackupSet,
    pre_logical_sha256: str,
    post_logical_sha256: str,
    history_count: int,
) -> OfflineMigrationResult:
    return OfflineMigrationResult(
        migration_id=migration_id,
        artifact=artifact,
        database=database,
        attempt_id=attempt_id,
        source_schema_version=plan.current_schema_version,
        target_schema_version=plan.target_schema_version,
        plan_sha256=plan_sha256,
        backup_manifest_sha256=verified.manifest.manifest_sha256,
        pre_logical_sha256=pre_logical_sha256,
        post_logical_sha256=post_logical_sha256,
        migration_history_count=history_count,
    )


def _protect_artifact(artifact: Path) -> None:
    for item in sorted(
        artifact.rglob("*"), key=lambda value: len(value.parts), reverse=True
    ):
        if item.is_file():
            os.chmod(item, stat.S_IREAD if os.name == "nt" else 0o400)
        elif item.is_dir():
            os.chmod(item, stat.S_IREAD | stat.S_IEXEC if os.name == "nt" else 0o500)
    os.chmod(artifact, stat.S_IREAD | stat.S_IEXEC if os.name == "nt" else 0o500)


def execute_offline_migration(
    *,
    plan: OfflineMigrationPlan,
    backup: BackupSet,
    migration_id: str,
    actor: str,
    fault_hook: Callable[[str, Mapping[str, Any]], None] | None = None,
    observer: WorkspaceObserver = NOOP_WORKSPACE_OBSERVER,
    observation_environment: ObservationEnvironment = ObservationEnvironment.LOCAL,
) -> OfflineMigrationResult:
    """Execute one explicit migration in an inactive side-by-side artifact."""

    if not isinstance(actor, str) or not actor.strip():
        raise MigrationExecutionError(
            "migration_actor_required", "migration actor is required"
        )
    observation_environment = ObservationEnvironment(observation_environment)
    verified, plan_sha256 = _validate_plan(plan, backup)
    paths, artifact = _artifact_paths(verified, migration_id)
    with _acquire_migration_lease(
        paths,
        migration_id=migration_id,
        actor=actor.strip(),
        fault_hook=fault_hook,
    ) as lease:
        database, state = _prepare_artifact(
            paths=paths,
            artifact=artifact,
            verified=verified,
            plan=plan,
            plan_sha256=plan_sha256,
            lease_id=lease.lease_id,
            fault_hook=fault_hook,
        )
        started_receipts, outcome_receipts = _attempt_receipts(
            artifact=artifact,
            migration_id=migration_id,
            state=state,
            plan=plan,
            verified=verified,
            plan_sha256=plan_sha256,
        )
        connection = _connect_workspace(database)
        inspection = _inspect_database(
            connection,
            state=state,
            plan=plan,
            verified=verified,
            plan_sha256=plan_sha256,
        )

        if inspection.classification == "exact_commit":
            marker = dict(inspection.execution or {})
            attempt_id = str(marker.get("attempt_id", ""))
            attempt_match = re.fullmatch(
                re.escape(migration_id) + r"\.attempt\.(?P<number>[0-9]{4})",
                attempt_id,
            )
            attempt_number = int(attempt_match.group("number")) if attempt_match else -1
            started = started_receipts.get(attempt_number)
            exact_receipt = bool(
                started is not None
                and attempt_number == len(started_receipts)
                and started.get("started_at") == marker.get("started_at")
            )
            exact_receipt = exact_receipt and all(
                number in outcome_receipts
                and outcome_receipts[number].get("status")
                in {"failed", "interrupted_before_commit"}
                and outcome_receipts[number].get("rollback_exact") is True
                and outcome_receipts[number].get("pre_logical_sha256")
                == state["source_logical_sha256"]
                and outcome_receipts[number].get("post_logical_sha256")
                == state["source_logical_sha256"]
                and outcome_receipts[number].get("schema_version")
                == plan.current_schema_version
                for number in range(1, attempt_number)
            )
            existing_outcome = outcome_receipts.get(attempt_number)
            if existing_outcome is not None:
                exact_receipt = exact_receipt and all(
                    (
                        existing_outcome.get("status") == "passed",
                        existing_outcome.get("completed_at")
                        == marker.get("completed_at"),
                        existing_outcome.get("pre_logical_sha256")
                        == state["source_logical_sha256"],
                        existing_outcome.get("post_logical_sha256")
                        == inspection.logical_sha256,
                        existing_outcome.get("schema_version")
                        == plan.target_schema_version,
                    )
                )
            if not exact_receipt:
                connection.close()
                _replace_state(
                    artifact / "migration_state.json",
                    {
                        **state,
                        "status": "reconciliation_required",
                        "active_attempt_id": None,
                        "selected_live_root": False,
                        "mission_auto_resume": False,
                        "canonical_effect": "none",
                    },
                )
                raise MigrationExecutionError(
                    "migration_reconciliation_required",
                    "committed database lacks one exact matching attempt witness",
                    artifact=artifact,
                )
            assert started is not None
            assert inspection.verification is not None
            _seal_database(connection, artifact=artifact)
            connection.close()
            if existing_outcome is None:
                existing_outcome = {
                    **started,
                    "completed_at": marker["completed_at"],
                    "status": "passed",
                    "pre_logical_sha256": state["source_logical_sha256"],
                    "post_logical_sha256": inspection.logical_sha256,
                    "schema_version": inspection.verification.schema_version,
                    "schema_object_sha256": inspection.verification.schema_object_digest,
                    "migration_history_count": inspection.history_count,
                }
                _write_exclusive(
                    artifact / f"attempt-{attempt_number:04d}.outcome.json",
                    existing_outcome,
                )
            _replace_state(
                artifact / "migration_state.json",
                {
                    **state,
                    "attempt_count": attempt_number,
                    "active_attempt_id": None,
                    "status": "passed",
                    "successful_attempt_id": attempt_id,
                    "pre_logical_sha256": state["source_logical_sha256"],
                    "post_logical_sha256": inspection.logical_sha256,
                    "selected_live_root": False,
                    "mission_auto_resume": False,
                    "canonical_effect": "none",
                },
            )
            _protect_artifact(artifact)
            result = _result_from_values(
                migration_id=migration_id,
                artifact=artifact,
                database=database,
                attempt_id=attempt_id,
                plan=plan,
                plan_sha256=plan_sha256,
                verified=verified,
                pre_logical_sha256=state["source_logical_sha256"],
                post_logical_sha256=inspection.logical_sha256,
                history_count=inspection.history_count,
            )
            emit_event_safely(
                observer,
                kind=EventKind.MIGRATION_CHANGED,
                occurred_at=_now(),
                environment=observation_environment,
                attributes={
                    "migration_id": migration_id,
                    "attempt_id": attempt_id,
                    "stage": "verification",
                    "status": "passed",
                },
            )
            return result

        if inspection.classification != "exact_source":
            connection.close()
            _replace_state(
                artifact / "migration_state.json",
                {
                    **state,
                    "status": "reconciliation_required",
                    "active_attempt_id": None,
                    "selected_live_root": False,
                    "mission_auto_resume": False,
                    "canonical_effect": "none",
                },
            )
            raise MigrationExecutionError(
                "migration_reconciliation_required",
                "side-by-side image is neither the exact source nor the exact committed target",
                artifact=artifact,
            )

        _seal_database(connection, artifact=artifact)
        connection.close()
        source_logical_sha256 = inspection.logical_sha256
        invalid_outcome = any(
            not (
                outcome.get("status") in {"failed", "interrupted_before_commit"}
                and outcome.get("rollback_exact") is True
                and outcome.get("pre_logical_sha256") == source_logical_sha256
                and outcome.get("post_logical_sha256") == source_logical_sha256
                and outcome.get("schema_version") == plan.current_schema_version
            )
            for outcome in outcome_receipts.values()
        )
        missing_outcomes = tuple(
            number for number in started_receipts if number not in outcome_receipts
        )
        if invalid_outcome or (
            missing_outcomes and missing_outcomes != (len(started_receipts),)
        ):
            _replace_state(
                artifact / "migration_state.json",
                {
                    **state,
                    "status": "reconciliation_required",
                    "active_attempt_id": None,
                    "selected_live_root": False,
                    "mission_auto_resume": False,
                    "canonical_effect": "none",
                },
            )
            raise MigrationExecutionError(
                "migration_reconciliation_required",
                "attempt receipts do not agree with the exact source image",
                artifact=artifact,
            )
        if missing_outcomes:
            interrupted_number = missing_outcomes[0]
            interrupted = started_receipts[interrupted_number]
            _write_exclusive(
                artifact / f"attempt-{interrupted_number:04d}.outcome.json",
                {
                    **interrupted,
                    "completed_at": _now(),
                    "status": "interrupted_before_commit",
                    "error_code": "migration_process_interrupted",
                    "error_type": "ProcessExit",
                    "rollback_exact": True,
                    "pre_logical_sha256": source_logical_sha256,
                    "post_logical_sha256": source_logical_sha256,
                    "schema_version": plan.current_schema_version,
                },
            )
            state = {
                **state,
                "attempt_count": interrupted_number,
                "active_attempt_id": None,
                "status": "retryable",
                "last_attempt_id": interrupted["attempt_id"],
                "pre_logical_sha256": source_logical_sha256,
                "post_logical_sha256": source_logical_sha256,
                "selected_live_root": False,
                "mission_auto_resume": False,
                "canonical_effect": "none",
            }
            _replace_state(artifact / "migration_state.json", state)

        attempt_number = len(started_receipts) + 1
        attempt_id = f"{migration_id}.attempt.{attempt_number:04d}"
        started_at = _now()
        started_path = artifact / f"attempt-{attempt_number:04d}.started.json"
        outcome_path = artifact / f"attempt-{attempt_number:04d}.outcome.json"
        started = {
            "format": "research-workspace-migration-attempt-v1",
            "attempt_id": attempt_id,
            "actor": actor.strip(),
            "started_at": started_at,
            "plan_sha256": plan_sha256,
            "backup_manifest_sha256": verified.manifest.manifest_sha256,
            "source_schema_version": plan.current_schema_version,
            "target_schema_version": plan.target_schema_version,
            "status": "started",
            "selected_live_root": False,
            "mission_auto_resume": False,
            "canonical_effect": "none",
        }
        _write_exclusive(started_path, started)
        _replace_state(
            artifact / "migration_state.json",
            {
                **state,
                "attempt_count": attempt_number,
                "active_attempt_id": attempt_id,
                "status": "running",
                "selected_live_root": False,
                "mission_auto_resume": False,
                "canonical_effect": "none",
            },
        )
        emit_event_safely(
            observer,
            kind=EventKind.MIGRATION_CHANGED,
            occurred_at=_now(),
            environment=observation_environment,
            attributes={
                "migration_id": migration_id,
                "attempt_id": attempt_id,
                "stage": "execution",
                "status": "started",
            },
        )

        connection = None
        migration_committed = False
        pre_logical_sha256 = source_logical_sha256
        try:
            connection = _connect_workspace(database)
            current = _inspect_database(
                connection,
                state=state,
                plan=plan,
                verified=verified,
                plan_sha256=plan_sha256,
            )
            if current.classification != "exact_source":
                raise MigrationExecutionError(
                    "migration_reconciliation_required",
                    "side-by-side image changed before execution",
                    artifact=artifact,
                )
            pre_logical_sha256 = current.logical_sha256
            execution = _OfflineMigrationExecution(
                execution_id=f"migration.{migration_id}",
                attempt_id=attempt_id,
                source_schema_version=plan.current_schema_version,
                target_schema_version=plan.target_schema_version,
                verified_backup_manifest_sha256=verified.manifest.manifest_sha256,
                applied_history_sha256=plan.applied_history_sha256,
                plan_sha256=plan_sha256,
                started_at=started_at,
                completed_at=_now(),
            )
            capability = _offline_migration_capability(
                database,
                root_identity=paths.root_identity,
            )
            _apply_offline_migration_plan(
                connection,
                pending_migrations=plan.pending_migrations,
                execution=execution,
                capability=capability,
                fault_hook=fault_hook,
            )
            migration_committed = True
            if fault_hook is not None:
                fault_hook(
                    "after_migration_commit",
                    {
                        "attempt_id": attempt_id,
                        "target_schema_version": plan.target_schema_version,
                    },
                )
            committed = _inspect_database(
                connection,
                state=state,
                plan=plan,
                verified=verified,
                plan_sha256=plan_sha256,
            )
            if (
                committed.classification != "exact_commit"
                or committed.verification is None
            ):
                raise MigrationExecutionError(
                    "migration_verification_failed",
                    "committed migration did not match its exact witness",
                    artifact=artifact,
                )
            _seal_database(connection, artifact=artifact)
            connection.close()
            connection = None
            outcome = {
                **started,
                "completed_at": execution.completed_at,
                "status": "passed",
                "pre_logical_sha256": pre_logical_sha256,
                "post_logical_sha256": committed.logical_sha256,
                "schema_version": committed.verification.schema_version,
                "schema_object_sha256": committed.verification.schema_object_digest,
                "migration_history_count": committed.history_count,
            }
            _write_exclusive(outcome_path, outcome)
            if fault_hook is not None:
                fault_hook("after_migration_outcome", {"attempt_id": attempt_id})
            _replace_state(
                artifact / "migration_state.json",
                {
                    **state,
                    "attempt_count": attempt_number,
                    "active_attempt_id": None,
                    "status": "passed",
                    "successful_attempt_id": attempt_id,
                    "pre_logical_sha256": pre_logical_sha256,
                    "post_logical_sha256": committed.logical_sha256,
                    "selected_live_root": False,
                    "mission_auto_resume": False,
                    "canonical_effect": "none",
                },
            )
            _protect_artifact(artifact)
            result = _result_from_values(
                migration_id=migration_id,
                artifact=artifact,
                database=database,
                attempt_id=attempt_id,
                plan=plan,
                plan_sha256=plan_sha256,
                verified=verified,
                pre_logical_sha256=pre_logical_sha256,
                post_logical_sha256=committed.logical_sha256,
                history_count=committed.history_count,
            )
            emit_event_safely(
                observer,
                kind=EventKind.MIGRATION_CHANGED,
                occurred_at=_now(),
                environment=observation_environment,
                attributes={
                    "migration_id": migration_id,
                    "attempt_id": attempt_id,
                    "stage": "verification",
                    "status": "passed",
                },
            )
            return result
        except BaseException as exc:
            error_code = (
                exc.code
                if isinstance(exc, MigrationExecutionError)
                else "migration_execution_failed"
            )
            if migration_committed:
                if connection is not None:
                    try:
                        _seal_database(connection, artifact=artifact)
                    finally:
                        connection.close()
                        connection = None
                _replace_state(
                    artifact / "migration_state.json",
                    {
                        **state,
                        "attempt_count": attempt_number,
                        "active_attempt_id": None,
                        "status": "reconciliation_required",
                        "last_attempt_id": attempt_id,
                        "selected_live_root": False,
                        "mission_auto_resume": False,
                        "canonical_effect": "none",
                    },
                )
                emit_event_safely(
                    observer,
                    kind=EventKind.MIGRATION_CHANGED,
                    occurred_at=_now(),
                    level=ObservationLevel.ERROR,
                    environment=observation_environment,
                    attributes={
                        "migration_id": migration_id,
                        "attempt_id": attempt_id,
                        "stage": "execution",
                        "status": "reconciliation_required",
                        "reason_code": error_code,
                    },
                )
                raise MigrationExecutionError(
                    "migration_reconciliation_required",
                    "migration committed but post-commit finalization did not complete",
                    artifact=artifact,
                ) from exc

            current_logical = ""
            current_version = -1
            rollback_exact = False
            if connection is not None:
                try:
                    if connection.in_transaction:
                        connection.execute("ROLLBACK")
                    rolled_back = _inspect_database(
                        connection,
                        state=state,
                        plan=plan,
                        verified=verified,
                        plan_sha256=plan_sha256,
                    )
                    current_logical = rolled_back.logical_sha256
                    current_version = int(
                        connection.execute("PRAGMA user_version").fetchone()[0]
                    )
                    rollback_exact = rolled_back.classification == "exact_source"
                    _seal_database(connection, artifact=artifact)
                finally:
                    connection.close()
                    connection = None
            outcome = {
                **started,
                "completed_at": _now(),
                "status": "failed" if rollback_exact else "reconciliation_required",
                "error_code": error_code,
                "error_type": type(exc).__name__,
                "rollback_exact": rollback_exact,
                "pre_logical_sha256": pre_logical_sha256,
                "post_logical_sha256": current_logical,
                "schema_version": current_version,
            }
            if not outcome_path.exists():
                _write_exclusive(outcome_path, outcome)
            _replace_state(
                artifact / "migration_state.json",
                {
                    **state,
                    "attempt_count": attempt_number,
                    "active_attempt_id": None,
                    "status": "retryable"
                    if rollback_exact
                    else "reconciliation_required",
                    "last_attempt_id": attempt_id,
                    "pre_logical_sha256": pre_logical_sha256,
                    "post_logical_sha256": current_logical,
                    "selected_live_root": False,
                    "mission_auto_resume": False,
                    "canonical_effect": "none",
                },
            )
            emit_event_safely(
                observer,
                kind=EventKind.MIGRATION_CHANGED,
                occurred_at=_now(),
                level=ObservationLevel.ERROR,
                environment=observation_environment,
                attributes={
                    "migration_id": migration_id,
                    "attempt_id": attempt_id,
                    "stage": "execution",
                    "status": "failed" if rollback_exact else "reconciliation_required",
                    "reason_code": error_code,
                },
            )
            if not rollback_exact:
                raise MigrationExecutionError(
                    "migration_rollback_unverified",
                    "failed migration did not restore the exact source logical state",
                    artifact=artifact,
                ) from exc
            raise MigrationExecutionError(
                error_code, str(exc), artifact=artifact
            ) from exc
