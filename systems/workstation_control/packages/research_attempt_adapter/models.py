"""Strict, content-safe contracts for concrete research Attempts."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, Sequence

from .errors import ContractError


_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,191}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40,64}$")
_SAFE_CODE_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,127}$")


def canonical_json_bytes(payload: Mapping[str, Any]) -> bytes:
    return (
        json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def require_id(value: str, field: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ContractError("invalid_identifier", f"{field} is not a valid identifier.")
    return value


def require_digest(value: str, field: str) -> str:
    if not isinstance(value, str) or not _DIGEST_RE.fullmatch(value):
        raise ContractError("invalid_digest", f"{field} must be a lowercase SHA-256 digest.")
    return value


def require_commit(value: str) -> str:
    if not isinstance(value, str) or not _COMMIT_RE.fullmatch(value):
        raise ContractError(
            "invalid_source_commit",
            "source_commit must be a resolved hexadecimal commit identity.",
        )
    return value


def require_safe_code(value: str, field: str) -> str:
    if not isinstance(value, str) or not _SAFE_CODE_RE.fullmatch(value):
        raise ContractError("invalid_safe_code", f"{field} is not a safe diagnostic code.")
    return value


def require_absolute_path(value: str | Path, field: str) -> str:
    if not isinstance(value, (str, Path)):
        raise ContractError("invalid_path", f"{field} must be an absolute path.")
    raw = str(value)
    if not raw or "\x00" in raw or "\r" in raw or "\n" in raw:
        raise ContractError("invalid_path", f"{field} contains forbidden content.")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ContractError("invalid_path", f"{field} must be absolute.")
    return str(path.resolve(strict=False))


class AttemptState(str, Enum):
    PREPARED = "prepared"
    LAUNCH_REQUESTED = "launch_requested"
    RUNNING = "running"
    CANCEL_REQUESTED = "cancel_requested"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"
    FENCED = "fenced"


TERMINAL_STATES = {
    AttemptState.SUCCEEDED,
    AttemptState.FAILED,
    AttemptState.CANCELLED,
    AttemptState.UNKNOWN,
    AttemptState.FENCED,
}


class ProviderState(str, Enum):
    NOT_FOUND = "not_found"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class AttemptIntent:
    """Exact semantic and operational binding supplied by the coordinator."""

    intent_id: str
    intent_digest: str
    configuration_digest: str
    manifest_digest: str
    case_id: str
    case_digest: str
    arm_id: str
    arm_digest: str
    coordination_epoch: str
    coordination_epoch_digest: str
    authorization_epoch: str
    authorization_digest: str
    source_commit: str
    source_digest: str
    provider_id: str
    working_directory: str
    prompt_path: str
    prompt_digest: str
    output_root: str
    timeout_seconds: int

    def __post_init__(self) -> None:
        for field in (
            "intent_id",
            "case_id",
            "arm_id",
            "coordination_epoch",
            "authorization_epoch",
            "provider_id",
        ):
            require_id(getattr(self, field), field)
        for field in (
            "intent_digest",
            "configuration_digest",
            "manifest_digest",
            "case_digest",
            "arm_digest",
            "coordination_epoch_digest",
            "authorization_digest",
            "source_digest",
            "prompt_digest",
        ):
            require_digest(getattr(self, field), field)
        require_commit(self.source_commit)
        object.__setattr__(
            self,
            "working_directory",
            require_absolute_path(self.working_directory, "working_directory"),
        )
        object.__setattr__(
            self,
            "prompt_path",
            require_absolute_path(self.prompt_path, "prompt_path"),
        )
        object.__setattr__(
            self,
            "output_root",
            require_absolute_path(self.output_root, "output_root"),
        )
        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, int)
            or self.timeout_seconds <= 0
        ):
            raise ContractError(
                "invalid_timeout",
                "timeout_seconds must be a positive integer.",
            )

    def binding_payload(self) -> dict[str, Any]:
        return {
            "schema": "wc.research_attempt_intent_binding.v1",
            **self.__dict__,
        }

    @property
    def binding_digest(self) -> str:
        return sha256_bytes(canonical_json_bytes(self.binding_payload()))


@dataclass(frozen=True)
class ExecutionFence:
    fence_id: str
    provider_id: str
    coordination_epoch: str
    coordination_epoch_digest: str
    authorization_epoch: str
    authorization_digest: str
    source_commit: str
    source_digest: str

    def __post_init__(self) -> None:
        for field in (
            "fence_id",
            "provider_id",
            "coordination_epoch",
            "authorization_epoch",
        ):
            require_id(getattr(self, field), field)
        for field in (
            "coordination_epoch_digest",
            "authorization_digest",
            "source_digest",
        ):
            require_digest(getattr(self, field), field)
        require_commit(self.source_commit)

    @property
    def binding_digest(self) -> str:
        return sha256_bytes(
            canonical_json_bytes(
                {"schema": "wc.research_attempt_provider_fence.v1", **self.__dict__}
            )
        )

    def matches(self, intent: AttemptIntent) -> bool:
        return all(
            (
                self.provider_id == intent.provider_id,
                self.coordination_epoch == intent.coordination_epoch,
                self.coordination_epoch_digest == intent.coordination_epoch_digest,
                self.authorization_epoch == intent.authorization_epoch,
                self.authorization_digest == intent.authorization_digest,
                self.source_commit == intent.source_commit,
                self.source_digest == intent.source_digest,
            )
        )


@dataclass(frozen=True)
class OutputArtifact:
    name: str
    path: str
    sha256: str
    size_bytes: int

    def __post_init__(self) -> None:
        require_safe_code(self.name, "artifact.name")
        object.__setattr__(self, "path", require_absolute_path(self.path, "artifact.path"))
        require_digest(self.sha256, "artifact.sha256")
        if (
            isinstance(self.size_bytes, bool)
            or not isinstance(self.size_bytes, int)
            or self.size_bytes < 0
        ):
            raise ContractError("invalid_artifact_size", "artifact.size_bytes is invalid.")

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "path": self.path,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
        }


@dataclass(frozen=True)
class ProviderObservation:
    provider_id: str
    provider_ref: str
    state: ProviderState
    detail_code: str
    exit_code: int | None = None
    artifacts: tuple[OutputArtifact, ...] = ()

    def __post_init__(self) -> None:
        require_id(self.provider_id, "provider_id")
        require_id(self.provider_ref, "provider_ref")
        require_safe_code(self.detail_code, "detail_code")
        if self.exit_code is not None and (
            isinstance(self.exit_code, bool) or not isinstance(self.exit_code, int)
        ):
            raise ContractError("invalid_exit_code", "exit_code must be an integer.")
        object.__setattr__(self, "artifacts", tuple(self.artifacts))


@dataclass(frozen=True)
class AttemptRecord:
    attempt_id: str
    chain_id: str
    attempt_sequence: int
    previous_attempt_id: str | None
    fence_id: str
    intent: AttemptIntent
    state: AttemptState
    provider_ref: str | None
    created_at: str
    last_event_at: str


@dataclass(frozen=True)
class AttemptEvent:
    sequence: int
    attempt_id: str
    operation_key: str
    event_type: str
    state: AttemptState
    recorded_at: str
    provider_ref: str | None
    provider_state: ProviderState | None
    detail_code: str
    evidence_only: bool
    exit_code: int | None
    artifacts: tuple[OutputArtifact, ...]


def artifacts_json(artifacts: Sequence[OutputArtifact]) -> str:
    return canonical_json_bytes(
        {"schema": "wc.research_attempt_artifacts.v1", "artifacts": [a.as_dict() for a in artifacts]}
    ).decode("utf-8").strip()


def parse_artifacts_json(value: str) -> tuple[OutputArtifact, ...]:
    parsed = json.loads(value)
    if parsed.get("schema") != "wc.research_attempt_artifacts.v1":
        raise ContractError("invalid_artifact_manifest", "Artifact manifest schema is invalid.")
    raw = parsed.get("artifacts")
    if not isinstance(raw, list):
        raise ContractError("invalid_artifact_manifest", "Artifact manifest is invalid.")
    return tuple(OutputArtifact(**item) for item in raw)
