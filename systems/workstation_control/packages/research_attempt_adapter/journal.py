"""Append-only SQLite authority for concrete Attempt operational state."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, Sequence

from .errors import AttemptBlockedError, ContractError, JournalConflictError
from .models import (
    AttemptEvent,
    AttemptIntent,
    AttemptRecord,
    AttemptState,
    CancellationPolicy,
    ExecutionPolicyRequirements,
    ExecutionFence,
    OutputArtifact,
    NetworkPolicy,
    ProviderState,
    ResourceRequest,
    SandboxPolicy,
    SourceAttachment,
    StagedInputAttachment,
    artifacts_json,
    canonical_json_bytes,
    parse_artifacts_json,
    require_absolute_path,
    require_lexical_absolute_path,
    require_safe_code,
    sha256_bytes,
    staged_attachment_path,
)


SCHEMA_VERSION = 6
RETRYABLE_STATES = {AttemptState.FAILED, AttemptState.CANCELLED}
RECOVERABLE_STATES = {
    AttemptState.LAUNCH_REQUESTED,
    AttemptState.RUNNING,
    AttemptState.CANCEL_REQUESTED,
    AttemptState.UNKNOWN,
}


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS journal_meta (
    schema_version INTEGER NOT NULL CHECK (schema_version = 6),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS provider_fence_events (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    fence_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('installed', 'revoked')),
    provider_id TEXT NOT NULL,
    coordination_id TEXT NOT NULL,
    coordination_digest TEXT NOT NULL,
    authorization_id TEXT NOT NULL,
    authorization_digest TEXT NOT NULL,
    source_commit TEXT NOT NULL,
    source_digest TEXT NOT NULL,
    binding_digest TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_provider_fence_events_current
    ON provider_fence_events(fence_id, sequence DESC);

CREATE TABLE IF NOT EXISTS attempts (
    attempt_id TEXT PRIMARY KEY,
    chain_id TEXT NOT NULL,
    attempt_sequence INTEGER NOT NULL CHECK (attempt_sequence > 0),
    previous_attempt_id TEXT UNIQUE REFERENCES attempts(attempt_id),
    fence_id TEXT NOT NULL,
    intent_id TEXT NOT NULL,
    binding_digest TEXT NOT NULL,
    intent_digest TEXT NOT NULL,
    project_id TEXT NOT NULL,
    project_digest TEXT NOT NULL,
    mission_id TEXT NOT NULL,
    mission_digest TEXT NOT NULL,
    branch_id TEXT,
    branch_digest TEXT,
    strategy_id TEXT,
    strategy_digest TEXT,
    session_id TEXT NOT NULL,
    session_digest TEXT NOT NULL,
    context_id TEXT NOT NULL,
    context_digest TEXT NOT NULL,
    semantic_work_unit_id TEXT NOT NULL,
    semantic_work_unit_digest TEXT NOT NULL,
    configuration_id TEXT NOT NULL,
    configuration_digest TEXT NOT NULL,
    coordination_id TEXT NOT NULL,
    coordination_digest TEXT NOT NULL,
    authorization_id TEXT NOT NULL,
    authorization_digest TEXT NOT NULL,
    source_commit TEXT NOT NULL,
    source_digest TEXT NOT NULL,
    provider_id TEXT NOT NULL,
    provider_profile TEXT NOT NULL,
    model_profile TEXT NOT NULL,
    reasoning_effort TEXT NOT NULL,
    sandbox_policy TEXT NOT NULL CHECK (sandbox_policy IN ('read-only', 'workspace-write')),
    resource_vcpu INTEGER NOT NULL CHECK (resource_vcpu > 0),
    resource_memory_mb INTEGER NOT NULL CHECK (resource_memory_mb > 0),
    resource_disk_mb INTEGER NOT NULL CHECK (resource_disk_mb > 0),
    resource_max_output_bytes INTEGER NOT NULL CHECK (resource_max_output_bytes > 0),
    execution_policy_json TEXT NOT NULL,
    execution_policy_sha256 TEXT NOT NULL,
    context_composition_policy_sha256 TEXT NOT NULL,
    provider_input_capability_sha256 TEXT NOT NULL,
    input_attachments_json TEXT NOT NULL,
    working_directory TEXT NOT NULL,
    prompt_path TEXT NOT NULL,
    prompt_digest TEXT NOT NULL,
    output_root TEXT NOT NULL,
    timeout_seconds INTEGER NOT NULL CHECK (timeout_seconds > 0),
    created_at TEXT NOT NULL,
    CHECK (
        (branch_id IS NULL AND branch_digest IS NULL AND strategy_id IS NULL AND strategy_digest IS NULL)
        OR
        (branch_id IS NOT NULL AND branch_digest IS NOT NULL AND strategy_id IS NOT NULL AND strategy_digest IS NOT NULL)
    ),
    UNIQUE(chain_id, attempt_sequence)
);
CREATE INDEX IF NOT EXISTS idx_attempts_intent ON attempts(intent_id);
CREATE INDEX IF NOT EXISTS idx_attempts_fence ON attempts(fence_id);

CREATE TABLE IF NOT EXISTS attempt_events (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
    operation_key TEXT NOT NULL,
    event_digest TEXT NOT NULL,
    event_type TEXT NOT NULL,
    lifecycle_state TEXT NOT NULL CHECK (
        lifecycle_state IN (
            'prepared', 'launch_requested', 'running', 'cancel_requested',
            'succeeded', 'failed', 'cancelled', 'unknown', 'fenced'
        )
    ),
    provider_ref TEXT,
    provider_state TEXT CHECK (
        provider_state IS NULL OR provider_state IN (
            'not_found', 'running', 'succeeded', 'failed', 'cancelled', 'unknown'
        )
    ),
    detail_code TEXT NOT NULL,
    evidence_only INTEGER NOT NULL CHECK (evidence_only IN (0, 1)),
    exit_code INTEGER,
    artifacts_json TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    UNIQUE(attempt_id, operation_key)
);
CREATE INDEX IF NOT EXISTS idx_attempt_events_current
    ON attempt_events(attempt_id, sequence DESC);

CREATE TRIGGER IF NOT EXISTS attempts_no_update
BEFORE UPDATE ON attempts BEGIN
    SELECT RAISE(ABORT, 'attempts are append-only');
END;
CREATE TRIGGER IF NOT EXISTS attempts_no_delete
BEFORE DELETE ON attempts BEGIN
    SELECT RAISE(ABORT, 'attempts are append-only');
END;
CREATE TRIGGER IF NOT EXISTS attempt_events_no_update
BEFORE UPDATE ON attempt_events BEGIN
    SELECT RAISE(ABORT, 'attempt events are append-only');
END;
CREATE TRIGGER IF NOT EXISTS attempt_events_no_delete
BEFORE DELETE ON attempt_events BEGIN
    SELECT RAISE(ABORT, 'attempt events are append-only');
END;
CREATE TRIGGER IF NOT EXISTS provider_fence_events_no_update
BEFORE UPDATE ON provider_fence_events BEGIN
    SELECT RAISE(ABORT, 'provider fence events are append-only');
END;
CREATE TRIGGER IF NOT EXISTS provider_fence_events_no_delete
BEFORE DELETE ON provider_fence_events BEGIN
    SELECT RAISE(ABORT, 'provider fence events are append-only');
END;
"""


def _input_attachments_json(
    *,
    input_staging_root: str,
    source_attachments: Sequence[SourceAttachment],
    staged_attachments: Sequence[StagedInputAttachment],
) -> str:
    return canonical_json_bytes(
        {
            "schema": "wc.research_attempt_input_attachments.v1",
            "input_staging_root": input_staging_root,
            "source_attachments": [item.as_dict() for item in source_attachments],
            "staged_attachments": [item.as_dict() for item in staged_attachments],
        }
    ).decode("utf-8").strip()


def _parse_input_attachments_json(
    value: str,
) -> tuple[str, tuple[SourceAttachment, ...], tuple[StagedInputAttachment, ...]]:
    try:
        parsed = json.loads(value)
        if not isinstance(parsed, dict) or set(parsed) != {
            "schema",
            "input_staging_root",
            "source_attachments",
            "staged_attachments",
        }:
            raise ValueError("input attachment manifest has the wrong closed shape")
        if parsed["schema"] != "wc.research_attempt_input_attachments.v1":
            raise ValueError("input attachment manifest schema mismatch")
        if not isinstance(parsed["source_attachments"], list) or not isinstance(
            parsed["staged_attachments"], list
        ):
            raise ValueError("input attachment inventories must be arrays")
        sources = tuple(
            SourceAttachment(**item) for item in parsed["source_attachments"]
        )
        staged = tuple(
            StagedInputAttachment(**item) for item in parsed["staged_attachments"]
        )
        root = require_lexical_absolute_path(
            parsed["input_staging_root"],
            "input_staging_root",
        )
    except (
        ContractError,
        TypeError,
        ValueError,
        json.JSONDecodeError,
    ) as exc:
        raise JournalConflictError(
            "journal_input_attachments_invalid",
            "The persisted input attachment layout is invalid.",
        ) from exc
    return root, sources, staged


class AttemptJournal:
    def __init__(
        self,
        path: str | Path,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.path = Path(require_absolute_path(path, "journal_path"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        self._initialize()

    def _now(self) -> str:
        value = self._clock()
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.path), timeout=30.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    @contextmanager
    def _read_connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                yield connection
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
            finally:
                connection.close()

    def _initialize(self) -> None:
        with self._lock:
            connection = self._connect()
            try:
                existing_tables = {
                    str(row["name"])
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master "
                        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                    )
                }
                if existing_tables:
                    if "journal_meta" not in existing_tables:
                        raise JournalConflictError(
                            "journal_schema_conflict",
                            "The existing Attempt journal has no schema authority.",
                        )
                    existing_rows = connection.execute(
                        "SELECT schema_version FROM journal_meta"
                    ).fetchall()
                    if (
                        len(existing_rows) != 1
                        or existing_rows[0]["schema_version"] != SCHEMA_VERSION
                    ):
                        raise JournalConflictError(
                            "journal_schema_conflict",
                            "The Attempt journal schema version is incompatible.",
                        )
                connection.executescript(_SCHEMA_SQL)
                rows = connection.execute(
                    "SELECT schema_version FROM journal_meta"
                ).fetchall()
                if not rows:
                    connection.execute(
                        "INSERT INTO journal_meta(schema_version, created_at) VALUES (?, ?)",
                        (SCHEMA_VERSION, self._now()),
                    )
                connection.commit()
            finally:
                connection.close()

    def install_fence(self, fence: ExecutionFence) -> ExecutionFence:
        with self._transaction() as connection:
            rows = connection.execute(
                "SELECT * FROM provider_fence_events WHERE fence_id = ? ORDER BY sequence",
                (fence.fence_id,),
            ).fetchall()
            if rows:
                first = rows[0]
                if first["binding_digest"] != fence.binding_digest:
                    raise JournalConflictError(
                        "fence_identity_conflict",
                        "The provider fence ID is already bound to different content.",
                    )
                if rows[-1]["action"] == "revoked":
                    raise AttemptBlockedError(
                        "fence_revoked",
                        "A revoked provider fence cannot be reinstalled.",
                    )
                return fence
            self._insert_fence_event(connection, fence, "installed")
        return fence

    def revoke_fence(self, fence_id: str) -> bool:
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT * FROM provider_fence_events WHERE fence_id = ? ORDER BY sequence DESC LIMIT 1",
                (fence_id,),
            ).fetchone()
            if row is None:
                raise ContractError("unknown_fence", "The provider fence does not exist.")
            if row["action"] == "revoked":
                return False
            fence = self._fence_from_row(row)
            self._insert_fence_event(connection, fence, "revoked")
            return True

    def _insert_fence_event(
        self,
        connection: sqlite3.Connection,
        fence: ExecutionFence,
        action: str,
    ) -> None:
        event_id = "rfe-" + sha256_bytes(
            canonical_json_bytes(
                {
                    "fence_id": fence.fence_id,
                    "binding_digest": fence.binding_digest,
                    "action": action,
                }
            )
        )[:24]
        connection.execute(
            """
            INSERT INTO provider_fence_events(
                event_id, fence_id, action, provider_id, coordination_id,
                coordination_digest, authorization_id,
                authorization_digest, source_commit, source_digest,
                binding_digest, recorded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                fence.fence_id,
                action,
                fence.provider_id,
                fence.coordination_id,
                fence.coordination_digest,
                fence.authorization_id,
                fence.authorization_digest,
                fence.source_commit,
                fence.source_digest,
                fence.binding_digest,
                self._now(),
            ),
        )

    def _fence_from_row(self, row: sqlite3.Row) -> ExecutionFence:
        return ExecutionFence(
            fence_id=row["fence_id"],
            provider_id=row["provider_id"],
            coordination_id=row["coordination_id"],
            coordination_digest=row["coordination_digest"],
            authorization_id=row["authorization_id"],
            authorization_digest=row["authorization_digest"],
            source_commit=row["source_commit"],
            source_digest=row["source_digest"],
        )

    def get_fence(self, fence_id: str) -> tuple[ExecutionFence, bool]:
        with self._read_connection() as connection:
            row = connection.execute(
                "SELECT * FROM provider_fence_events WHERE fence_id = ? ORDER BY sequence DESC LIMIT 1",
                (fence_id,),
            ).fetchone()
        if row is None:
            raise ContractError("unknown_fence", "The provider fence does not exist.")
        return self._fence_from_row(row), row["action"] == "installed"

    def require_active_fence(self, fence_id: str, intent: AttemptIntent) -> ExecutionFence:
        fence, active = self.get_fence(fence_id)
        if not active:
            raise AttemptBlockedError("fence_revoked", "The provider fence is revoked.")
        if not fence.matches(intent):
            raise AttemptBlockedError(
                "fence_binding_mismatch",
                "The provider fence does not match the exact Attempt binding.",
            )
        return fence

    @staticmethod
    def _chain_id(intent: AttemptIntent) -> str:
        return "rac-" + sha256_bytes(
            canonical_json_bytes(
                {"intent_id": intent.intent_id, "binding_digest": intent.binding_digest}
            )
        )[:24]

    @staticmethod
    def _attempt_id(chain_id: str, sequence: int) -> str:
        return "rat-" + sha256_bytes(
            canonical_json_bytes({"chain_id": chain_id, "sequence": sequence})
        )[:24]

    @staticmethod
    def _staged_inventory(
        intent: AttemptIntent,
        input_staging_root: str,
    ) -> tuple[StagedInputAttachment, ...]:
        return tuple(
            StagedInputAttachment(
                logical_name=source.logical_name,
                staged_path=staged_attachment_path(
                    input_staging_root,
                    source.logical_name,
                ),
                sha256=source.sha256,
                byte_length=source.byte_length,
                media_type=source.media_type,
                encoding=source.encoding,
            )
            for source in intent.source_attachments
        )

    def prepare(
        self,
        intent: AttemptIntent,
        fence_id: str,
        *,
        input_staging_base: str | Path,
    ) -> AttemptRecord:
        staging_base = require_lexical_absolute_path(
            input_staging_base,
            "input_staging_base",
        )
        with self._transaction() as connection:
            rows = connection.execute(
                "SELECT * FROM attempts WHERE intent_id = ? ORDER BY attempt_sequence",
                (intent.intent_id,),
            ).fetchall()
            if rows:
                if any(row["binding_digest"] != intent.binding_digest for row in rows):
                    raise JournalConflictError(
                        "intent_identity_conflict",
                        "The intent ID is already bound to different semantic content.",
                    )
                if rows[0]["fence_id"] != fence_id:
                    raise JournalConflictError(
                        "intent_fence_conflict",
                        "The intent ID is already bound to another provider fence.",
                    )
                attempt_id = rows[0]["attempt_id"]
                persisted_root, _sources, _staged = _parse_input_attachments_json(
                    rows[0]["input_attachments_json"]
                )
                if Path(persisted_root).parent != Path(staging_base):
                    raise JournalConflictError(
                        "intent_staging_root_conflict",
                        "The intent ID is already bound to another input staging root.",
                    )
            else:
                chain_id = self._chain_id(intent)
                attempt_id = self._attempt_id(chain_id, 1)
                self._insert_attempt(
                    connection,
                    attempt_id=attempt_id,
                    chain_id=chain_id,
                    sequence=1,
                    previous_attempt_id=None,
                    fence_id=fence_id,
                    intent=intent,
                    input_staging_base=staging_base,
                )
                self._append_event_in_transaction(
                    connection,
                    attempt_id=attempt_id,
                    operation_key="prepared",
                    event_type="prepared",
                    state=AttemptState.PREPARED,
                    detail_code="attempt_prepared",
                )
        return self.get_attempt(attempt_id)

    def _insert_attempt(
        self,
        connection: sqlite3.Connection,
        *,
        attempt_id: str,
        chain_id: str,
        sequence: int,
        previous_attempt_id: str | None,
        fence_id: str,
        intent: AttemptIntent,
        input_staging_base: str | Path,
    ) -> None:
        staging_root = require_lexical_absolute_path(
            Path(input_staging_base) / attempt_id,
            "input_staging_root",
        )
        staged_attachments = self._staged_inventory(intent, staging_root)
        input_attachments = _input_attachments_json(
            input_staging_root=staging_root,
            source_attachments=intent.source_attachments,
            staged_attachments=staged_attachments,
        )
        connection.execute(
            """
            INSERT INTO attempts(
                attempt_id, chain_id, attempt_sequence, previous_attempt_id,
                fence_id, intent_id, binding_digest, intent_digest,
                project_id, project_digest, mission_id, mission_digest,
                branch_id, branch_digest, strategy_id, strategy_digest,
                session_id, session_digest, context_id, context_digest,
                semantic_work_unit_id, semantic_work_unit_digest,
                configuration_id, configuration_digest,
                coordination_id, coordination_digest, authorization_id,
                authorization_digest, source_commit, source_digest, provider_id,
                provider_profile, model_profile, reasoning_effort, sandbox_policy,
                resource_vcpu, resource_memory_mb, resource_disk_mb,
                resource_max_output_bytes, working_directory, execution_policy_json,
                execution_policy_sha256, context_composition_policy_sha256,
                provider_input_capability_sha256, input_attachments_json,
                prompt_path, prompt_digest, output_root, timeout_seconds, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                attempt_id,
                chain_id,
                sequence,
                previous_attempt_id,
                fence_id,
                intent.intent_id,
                intent.binding_digest,
                intent.intent_digest,
                intent.project_id,
                intent.project_digest,
                intent.mission_id,
                intent.mission_digest,
                intent.branch_id,
                intent.branch_digest,
                intent.strategy_id,
                intent.strategy_digest,
                intent.session_id,
                intent.session_digest,
                intent.context_id,
                intent.context_digest,
                intent.semantic_work_unit_id,
                intent.semantic_work_unit_digest,
                intent.configuration_id,
                intent.configuration_digest,
                intent.coordination_id,
                intent.coordination_digest,
                intent.authorization_id,
                intent.authorization_digest,
                intent.source_commit,
                intent.source_digest,
                intent.provider_id,
                intent.provider_profile,
                intent.model_profile,
                intent.reasoning_effort,
                intent.sandbox_policy.value,
                intent.resource_request.vcpu,
                intent.resource_request.memory_mb,
                intent.resource_request.disk_mb,
                intent.resource_request.max_output_bytes,
                intent.working_directory,
                json.dumps(
                    {
                        "schema": "wc.research_attempt_execution_policy.v3",
                        "reasoning_effort": intent.reasoning_effort,
                        "allowed_tools": list(intent.allowed_tools),
                        "network_policy": intent.network_policy.value,
                        "network_allowlist": list(intent.network_allowlist),
                        "cancellation_policy": intent.cancellation_policy.as_dict(),
                        "requirements": intent.execution_policy_requirements.as_dict(),
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                ),
                intent.execution_policy_sha256,
                intent.context_composition_policy_sha256,
                intent.provider_input_capability_sha256,
                input_attachments,
                intent.prompt_path,
                intent.prompt_digest,
                intent.output_root,
                intent.resource_request.timeout_seconds,
                self._now(),
            ),
        )

    def retry(self, previous_attempt_id: str) -> AttemptRecord:
        previous = self.get_attempt(previous_attempt_id)
        if previous.state not in RETRYABLE_STATES:
            raise AttemptBlockedError(
                "retry_not_permitted",
                "Only a known failed or cancelled Attempt may be retried.",
            )
        with self._transaction() as connection:
            existing = connection.execute(
                "SELECT attempt_id FROM attempts WHERE previous_attempt_id = ?",
                (previous_attempt_id,),
            ).fetchone()
            if existing is not None:
                return self.get_attempt(existing["attempt_id"])
            sequence = previous.attempt_sequence + 1
            attempt_id = self._attempt_id(previous.chain_id, sequence)
            self._insert_attempt(
                connection,
                attempt_id=attempt_id,
                chain_id=previous.chain_id,
                sequence=sequence,
                previous_attempt_id=previous_attempt_id,
                fence_id=previous.fence_id,
                intent=previous.intent,
                input_staging_base=Path(previous.input_staging_root).parent,
            )
            self._append_event_in_transaction(
                connection,
                attempt_id=attempt_id,
                operation_key="prepared",
                event_type="prepared",
                state=AttemptState.PREPARED,
                detail_code="retry_prepared",
            )
        return self.get_attempt(attempt_id)

    def append_event(
        self,
        *,
        attempt_id: str,
        operation_key: str,
        event_type: str,
        state: AttemptState,
        detail_code: str,
        provider_ref: str | None = None,
        provider_state: ProviderState | None = None,
        evidence_only: bool = False,
        exit_code: int | None = None,
        artifacts: Sequence[OutputArtifact] = (),
    ) -> AttemptEvent:
        with self._transaction() as connection:
            return self._append_event_in_transaction(
                connection,
                attempt_id=attempt_id,
                operation_key=operation_key,
                event_type=event_type,
                state=state,
                detail_code=detail_code,
                provider_ref=provider_ref,
                provider_state=provider_state,
                evidence_only=evidence_only,
                exit_code=exit_code,
                artifacts=artifacts,
            )

    def _append_event_in_transaction(
        self,
        connection: sqlite3.Connection,
        *,
        attempt_id: str,
        operation_key: str,
        event_type: str,
        state: AttemptState,
        detail_code: str,
        provider_ref: str | None = None,
        provider_state: ProviderState | None = None,
        evidence_only: bool = False,
        exit_code: int | None = None,
        artifacts: Sequence[OutputArtifact] = (),
    ) -> AttemptEvent:
        require_safe_code(operation_key, "operation_key")
        require_safe_code(event_type, "event_type")
        require_safe_code(detail_code, "detail_code")
        if provider_ref is not None:
            # Provider references are opaque bounded identifiers, never messages.
            if not provider_ref or len(provider_ref) > 256 or any(
                ch in provider_ref for ch in "\x00\r\n"
            ):
                raise ContractError("invalid_provider_ref", "provider_ref is invalid.")
        artifact_tuple = tuple(artifacts)
        artifact_payload = artifacts_json(artifact_tuple)
        payload = {
            "attempt_id": attempt_id,
            "operation_key": operation_key,
            "event_type": event_type,
            "state": state.value,
            "provider_ref": provider_ref,
            "provider_state": provider_state.value if provider_state else None,
            "detail_code": detail_code,
            "evidence_only": bool(evidence_only),
            "exit_code": exit_code,
            "artifacts": json.loads(artifact_payload),
        }
        event_digest = sha256_bytes(canonical_json_bytes(payload))
        existing = connection.execute(
            "SELECT * FROM attempt_events WHERE attempt_id = ? AND operation_key = ?",
            (attempt_id, operation_key),
        ).fetchone()
        if existing is not None:
            if existing["event_digest"] != event_digest:
                raise JournalConflictError(
                    "attempt_event_conflict",
                    "The Attempt operation key is already bound to different content.",
                )
            return self._event_from_row(existing)
        event_id = "rae-" + sha256_bytes(
            canonical_json_bytes(
                {
                    "attempt_id": attempt_id,
                    "operation_key": operation_key,
                    "event_digest": event_digest,
                }
            )
        )[:24]
        recorded_at = self._now()
        connection.execute(
            """
            INSERT INTO attempt_events(
                event_id, attempt_id, operation_key, event_digest, event_type,
                lifecycle_state, provider_ref, provider_state, detail_code,
                evidence_only, exit_code, artifacts_json, recorded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                attempt_id,
                operation_key,
                event_digest,
                event_type,
                state.value,
                provider_ref,
                provider_state.value if provider_state else None,
                detail_code,
                int(evidence_only),
                exit_code,
                artifact_payload,
                recorded_at,
            ),
        )
        row = connection.execute(
            "SELECT * FROM attempt_events WHERE event_id = ?", (event_id,)
        ).fetchone()
        assert row is not None
        return self._event_from_row(row)

    def _intent_from_row(self, row: sqlite3.Row) -> AttemptIntent:
        try:
            execution_policy = json.loads(row["execution_policy_json"])
            cancellation_policy = CancellationPolicy(
                **execution_policy["cancellation_policy"]
            )
            if execution_policy.get("schema") != "wc.research_attempt_execution_policy.v3":
                raise ValueError("execution policy schema mismatch")
            if execution_policy.get("reasoning_effort") != row["reasoning_effort"]:
                raise ValueError("reasoning effort mismatch")
            requirements = ExecutionPolicyRequirements(**execution_policy["requirements"])
            _staging_root, source_attachments, _staged_attachments = (
                _parse_input_attachments_json(row["input_attachments_json"])
            )
        except (ContractError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise JournalConflictError(
                "journal_execution_policy_invalid",
                "The persisted execution policy is invalid.",
            ) from exc
        return AttemptIntent(
            intent_id=row["intent_id"],
            intent_digest=row["intent_digest"],
            project_id=row["project_id"],
            project_digest=row["project_digest"],
            mission_id=row["mission_id"],
            mission_digest=row["mission_digest"],
            branch_id=row["branch_id"],
            branch_digest=row["branch_digest"],
            strategy_id=row["strategy_id"],
            strategy_digest=row["strategy_digest"],
            session_id=row["session_id"],
            session_digest=row["session_digest"],
            context_id=row["context_id"],
            context_digest=row["context_digest"],
            semantic_work_unit_id=row["semantic_work_unit_id"],
            semantic_work_unit_digest=row["semantic_work_unit_digest"],
            configuration_id=row["configuration_id"],
            configuration_digest=row["configuration_digest"],
            coordination_id=row["coordination_id"],
            coordination_digest=row["coordination_digest"],
            authorization_id=row["authorization_id"],
            authorization_digest=row["authorization_digest"],
            source_commit=row["source_commit"],
            source_digest=row["source_digest"],
            provider_id=row["provider_id"],
            provider_profile=row["provider_profile"],
            model_profile=row["model_profile"],
            reasoning_effort=row["reasoning_effort"],
            sandbox_policy=SandboxPolicy(row["sandbox_policy"]),
            resource_request=ResourceRequest(
                vcpu=row["resource_vcpu"],
                memory_mb=row["resource_memory_mb"],
                disk_mb=row["resource_disk_mb"],
                timeout_seconds=row["timeout_seconds"],
                max_output_bytes=row["resource_max_output_bytes"],
            ),
            allowed_tools=tuple(execution_policy["allowed_tools"]),
            network_policy=NetworkPolicy(execution_policy["network_policy"]),
            network_allowlist=tuple(execution_policy["network_allowlist"]),
            cancellation_policy=cancellation_policy,
            execution_policy_requirements=requirements,
            execution_policy_sha256=row["execution_policy_sha256"],
            context_composition_policy_sha256=row[
                "context_composition_policy_sha256"
            ],
            provider_input_capability_sha256=row[
                "provider_input_capability_sha256"
            ],
            source_attachments=source_attachments,
            working_directory=row["working_directory"],
            prompt_path=row["prompt_path"],
            prompt_digest=row["prompt_digest"],
            output_root=row["output_root"],
        )

    def get_attempt(self, attempt_id: str) -> AttemptRecord:
        with self._read_connection() as connection:
            attempt = connection.execute(
                "SELECT * FROM attempts WHERE attempt_id = ?", (attempt_id,)
            ).fetchone()
            event = connection.execute(
                "SELECT * FROM attempt_events WHERE attempt_id = ? ORDER BY sequence DESC LIMIT 1",
                (attempt_id,),
            ).fetchone()
        if attempt is None or event is None:
            raise ContractError("unknown_attempt", "The Attempt does not exist.")
        intent = self._intent_from_row(attempt)
        if intent.binding_digest != attempt["binding_digest"]:
            raise JournalConflictError(
                "attempt_binding_corrupt",
                "The persisted Attempt binding digest does not match its fields.",
            )
        input_staging_root, sources, staged_attachments = (
            _parse_input_attachments_json(attempt["input_attachments_json"])
        )
        if sources != intent.source_attachments:
            raise JournalConflictError(
                "attempt_input_binding_corrupt",
                "The persisted source attachment inventory conflicts with the Attempt.",
            )
        return AttemptRecord(
            attempt_id=attempt["attempt_id"],
            chain_id=attempt["chain_id"],
            attempt_sequence=attempt["attempt_sequence"],
            previous_attempt_id=attempt["previous_attempt_id"],
            fence_id=attempt["fence_id"],
            intent=intent,
            input_staging_root=input_staging_root,
            staged_attachments=staged_attachments,
            state=AttemptState(event["lifecycle_state"]),
            provider_ref=event["provider_ref"],
            created_at=attempt["created_at"],
            last_event_at=event["recorded_at"],
        )

    def list_attempts(self, *, states: set[AttemptState] | None = None) -> list[AttemptRecord]:
        with self._read_connection() as connection:
            ids = [row["attempt_id"] for row in connection.execute(
                "SELECT attempt_id FROM attempts ORDER BY created_at, attempt_sequence"
            )]
        records = [self.get_attempt(attempt_id) for attempt_id in ids]
        if states is not None:
            records = [record for record in records if record.state in states]
        return records

    def list_recoverable(self) -> list[AttemptRecord]:
        return self.list_attempts(states=RECOVERABLE_STATES)

    def list_for_fence(self, fence_id: str) -> list[AttemptRecord]:
        with self._read_connection() as connection:
            ids = [row["attempt_id"] for row in connection.execute(
                "SELECT attempt_id FROM attempts WHERE fence_id = ? ORDER BY attempt_sequence",
                (fence_id,),
            )]
        return [self.get_attempt(attempt_id) for attempt_id in ids]

    def events(self, attempt_id: str) -> list[AttemptEvent]:
        with self._read_connection() as connection:
            rows = connection.execute(
                "SELECT * FROM attempt_events WHERE attempt_id = ? ORDER BY sequence",
                (attempt_id,),
            ).fetchall()
        return [self._event_from_row(row) for row in rows]

    def _event_from_row(self, row: sqlite3.Row) -> AttemptEvent:
        return AttemptEvent(
            sequence=row["sequence"],
            attempt_id=row["attempt_id"],
            operation_key=row["operation_key"],
            event_type=row["event_type"],
            state=AttemptState(row["lifecycle_state"]),
            recorded_at=row["recorded_at"],
            provider_ref=row["provider_ref"],
            provider_state=(
                ProviderState(row["provider_state"])
                if row["provider_state"] is not None
                else None
            ),
            detail_code=row["detail_code"],
            evidence_only=bool(row["evidence_only"]),
            exit_code=row["exit_code"],
            artifacts=parse_artifacts_json(row["artifacts_json"]),
        )

    def raw_connection_for_tests(self) -> sqlite3.Connection:
        """Return a guarded connection for append-only trigger verification."""
        return self._connect()
