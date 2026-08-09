"""Strict, content-safe contracts for concrete research Attempts."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, Sequence

from .errors import ContractError


_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,191}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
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


def require_bounded_text(value: str, field: str, *, maximum: int = 512) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > maximum
        or any(character in value for character in "\x00\r\n")
    ):
        raise ContractError(
            "invalid_bounded_text",
            f"{field} must be bounded nonempty text without control delimiters.",
        )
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


def require_lexical_absolute_path(value: str | Path, field: str) -> str:
    """Normalize an absolute path without following links or reparse points.

    Provider artifact paths must retain their lexical identity until the
    adapter can inspect every path component. Resolving here would erase the
    fact that a provider supplied a symlink or other reparse-point path.
    """

    if not isinstance(value, (str, Path)):
        raise ContractError("invalid_path", f"{field} must be an absolute path.")
    raw = str(value)
    if not raw or "\x00" in raw or "\r" in raw or "\n" in raw:
        raise ContractError("invalid_path", f"{field} contains forbidden content.")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ContractError("invalid_path", f"{field} must be absolute.")
    return os.path.abspath(path)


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


class SandboxPolicy(str, Enum):
    READ_ONLY = "read-only"
    WORKSPACE_WRITE = "workspace-write"


class NetworkPolicy(str, Enum):
    DENIED = "denied"
    ALLOWLISTED = "allowlisted"


class EnforcementLevel(str, Enum):
    HARD = "hard"
    BEST_EFFORT = "best_effort"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True)
class CancellationPolicy:
    authorization_bound: bool = True
    coordination_bound: bool = True
    on_pause: str = "request_cancel"
    on_revoke: str = "request_cancel"
    retry_on_unknown: bool = False

    def __post_init__(self) -> None:
        if not (
            self.authorization_bound is True
            and self.coordination_bound is True
            and self.on_pause == "request_cancel"
            and self.on_revoke == "request_cancel"
            and self.retry_on_unknown is False
        ):
            raise ContractError(
                "invalid_cancellation_policy",
                "cancellation_policy must remain authorization- and coordination-bound.",
            )

    def as_dict(self) -> dict[str, bool | str]:
        return {
            "authorization_bound": self.authorization_bound,
            "coordination_bound": self.coordination_bound,
            "on_pause": self.on_pause,
            "on_revoke": self.on_revoke,
            "retry_on_unknown": self.retry_on_unknown,
        }


@dataclass(frozen=True)
class ResourceRequest:
    vcpu: int
    memory_mb: int
    disk_mb: int
    timeout_seconds: int
    max_output_bytes: int

    def __post_init__(self) -> None:
        for field in (
            "vcpu",
            "memory_mb",
            "disk_mb",
            "timeout_seconds",
            "max_output_bytes",
        ):
            value = getattr(self, field)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ContractError(
                    "invalid_resource_request",
                    f"resource_request.{field} must be a positive integer.",
                )

    def as_dict(self) -> dict[str, int]:
        return {
            "vcpu": self.vcpu,
            "memory_mb": self.memory_mb,
            "disk_mb": self.disk_mb,
            "timeout_seconds": self.timeout_seconds,
            "max_output_bytes": self.max_output_bytes,
        }

    @property
    def digest(self) -> str:
        return sha256_bytes(
            canonical_json_bytes(
                {"schema": "wc.research_attempt_resource_request.v1", **self.as_dict()}
            )
        )


@dataclass(frozen=True)
class ResourceEnforcementReport:
    provider_id: str
    provider_profile: str
    vcpu: EnforcementLevel
    memory_mb: EnforcementLevel
    disk_mb: EnforcementLevel
    timeout_seconds: EnforcementLevel
    max_output_bytes: EnforcementLevel
    tool_policy: EnforcementLevel
    network_policy: EnforcementLevel
    sandbox_policy: SandboxPolicy
    sandbox_enforced: bool

    def __post_init__(self) -> None:
        require_id(self.provider_id, "provider_id")
        if (
            not isinstance(self.provider_profile, str)
            or not self.provider_profile
            or len(self.provider_profile) > 256
            or any(ch in self.provider_profile for ch in "\x00\r\n")
        ):
            raise ContractError("invalid_provider_profile", "provider_profile is invalid.")
        for field in (
            "vcpu",
            "memory_mb",
            "disk_mb",
            "timeout_seconds",
            "max_output_bytes",
            "tool_policy",
            "network_policy",
        ):
            if not isinstance(getattr(self, field), EnforcementLevel):
                raise ContractError(
                    "invalid_enforcement_report",
                    f"{field} must be a validated EnforcementLevel.",
                )
        if not isinstance(self.sandbox_policy, SandboxPolicy):
            raise ContractError(
                "invalid_enforcement_report",
                "sandbox_policy must be a validated SandboxPolicy.",
            )
        if not isinstance(self.sandbox_enforced, bool):
            raise ContractError(
                "invalid_enforcement_report",
                "sandbox_enforced must be boolean.",
            )

    @property
    def all_resources_hard(self) -> bool:
        return all(
            level is EnforcementLevel.HARD
            for level in (
                self.vcpu,
                self.memory_mb,
                self.disk_mb,
                self.timeout_seconds,
                self.max_output_bytes,
            )
        )

    @property
    def all_execution_policies_hard(self) -> bool:
        return all(
            level is EnforcementLevel.HARD
            for level in (self.tool_policy, self.network_policy)
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "provider_profile": self.provider_profile,
            "vcpu": self.vcpu.value,
            "memory_mb": self.memory_mb.value,
            "disk_mb": self.disk_mb.value,
            "timeout_seconds": self.timeout_seconds.value,
            "max_output_bytes": self.max_output_bytes.value,
            "tool_policy": self.tool_policy.value,
            "network_policy": self.network_policy.value,
            "sandbox_policy": self.sandbox_policy.value,
            "sandbox_enforced": self.sandbox_enforced,
        }

    @property
    def digest(self) -> str:
        return sha256_bytes(
            canonical_json_bytes(
                {"schema": "wc.research_attempt_resource_enforcement.v2", **self.as_dict()}
            )
        )


_ENFORCEMENT_RANK = {
    EnforcementLevel.UNSUPPORTED: 0,
    EnforcementLevel.BEST_EFFORT: 1,
    EnforcementLevel.HARD: 2,
}


@dataclass(frozen=True)
class ExecutionPolicyRequirements:
    """Minimum provider enforcement required for one concrete Attempt."""

    resource_minimum: EnforcementLevel
    tool_minimum: EnforcementLevel
    network_minimum: EnforcementLevel
    sandbox_minimum: EnforcementLevel

    def __post_init__(self) -> None:
        for field in (
            "resource_minimum",
            "tool_minimum",
            "network_minimum",
            "sandbox_minimum",
        ):
            try:
                object.__setattr__(self, field, EnforcementLevel(getattr(self, field)))
            except ValueError as exc:
                raise ContractError(
                    "invalid_execution_policy_requirements",
                    f"{field} must be a validated EnforcementLevel.",
                ) from exc

    def as_dict(self) -> dict[str, str]:
        return {
            "resource_minimum": self.resource_minimum.value,
            "tool_minimum": self.tool_minimum.value,
            "network_minimum": self.network_minimum.value,
            "sandbox_minimum": self.sandbox_minimum.value,
        }

    @property
    def digest(self) -> str:
        return sha256_bytes(
            canonical_json_bytes(
                {
                    "schema": "wc.research_attempt_execution_policy_requirements.v1",
                    **self.as_dict(),
                }
            )
        )

    def unmet_categories(self, report: ResourceEnforcementReport) -> tuple[str, ...]:
        if not isinstance(report, ResourceEnforcementReport):
            raise ContractError(
                "invalid_enforcement_report",
                "report must be a validated ResourceEnforcementReport.",
            )
        actual_resource = min(
            (
                report.vcpu,
                report.memory_mb,
                report.disk_mb,
                report.timeout_seconds,
                report.max_output_bytes,
            ),
            key=_ENFORCEMENT_RANK.__getitem__,
        )
        sandbox_actual = (
            EnforcementLevel.HARD
            if report.sandbox_enforced
            else EnforcementLevel.UNSUPPORTED
        )
        actual = {
            "resource": actual_resource,
            "tool": report.tool_policy,
            "network": report.network_policy,
            "sandbox": sandbox_actual,
        }
        required = {
            "resource": self.resource_minimum,
            "tool": self.tool_minimum,
            "network": self.network_minimum,
            "sandbox": self.sandbox_minimum,
        }
        return tuple(
            category
            for category in ("resource", "tool", "network", "sandbox")
            if _ENFORCEMENT_RANK[actual[category]]
            < _ENFORCEMENT_RANK[required[category]]
        )

    def is_satisfied_by(self, report: ResourceEnforcementReport) -> bool:
        return not self.unmet_categories(report)


@dataclass(frozen=True)
class AttemptIntent:
    """Exact semantic and operational binding supplied by the coordinator."""

    intent_id: str
    intent_digest: str
    project_id: str
    project_digest: str
    mission_id: str
    mission_digest: str
    branch_id: str
    branch_digest: str
    strategy_id: str
    strategy_digest: str
    session_id: str
    session_digest: str
    context_id: str
    context_digest: str
    semantic_work_unit_id: str
    semantic_work_unit_digest: str
    configuration_id: str
    configuration_digest: str
    coordination_id: str
    coordination_digest: str
    authorization_id: str
    authorization_digest: str
    source_commit: str
    source_digest: str
    provider_id: str
    provider_profile: str
    model_profile: str
    sandbox_policy: SandboxPolicy
    resource_request: ResourceRequest
    allowed_tools: tuple[str, ...]
    network_policy: NetworkPolicy
    network_allowlist: tuple[str, ...]
    cancellation_policy: CancellationPolicy
    execution_policy_requirements: ExecutionPolicyRequirements
    working_directory: str
    prompt_path: str
    prompt_digest: str
    output_root: str

    def __post_init__(self) -> None:
        for field in (
            "intent_id",
            "project_id",
            "mission_id",
            "branch_id",
            "strategy_id",
            "session_id",
            "context_id",
            "semantic_work_unit_id",
            "configuration_id",
            "coordination_id",
            "authorization_id",
            "provider_id",
        ):
            require_id(getattr(self, field), field)
        for field in ("provider_profile", "model_profile"):
            value = getattr(self, field)
            if (
                not isinstance(value, str)
                or not value
                or len(value) > 256
                or any(ch in value for ch in "\x00\r\n")
            ):
                raise ContractError(
                    "invalid_execution_profile",
                    f"{field} must be an exact nonempty profile identifier.",
                )
        for field in (
            "intent_digest",
            "project_digest",
            "mission_digest",
            "branch_digest",
            "strategy_digest",
            "session_digest",
            "context_digest",
            "semantic_work_unit_digest",
            "configuration_digest",
            "coordination_digest",
            "authorization_digest",
            "source_digest",
            "prompt_digest",
        ):
            require_digest(getattr(self, field), field)
        require_commit(self.source_commit)
        try:
            object.__setattr__(self, "sandbox_policy", SandboxPolicy(self.sandbox_policy))
            object.__setattr__(self, "network_policy", NetworkPolicy(self.network_policy))
        except ValueError as exc:
            raise ContractError(
                "invalid_execution_policy",
                "sandbox_policy or network_policy is invalid.",
            ) from exc
        if not isinstance(self.resource_request, ResourceRequest):
            raise ContractError(
                "invalid_resource_request",
                "resource_request must be a validated ResourceRequest.",
            )
        if not isinstance(self.cancellation_policy, CancellationPolicy):
            raise ContractError(
                "invalid_cancellation_policy",
                "cancellation_policy must be a validated CancellationPolicy.",
            )
        if not isinstance(self.execution_policy_requirements, ExecutionPolicyRequirements):
            raise ContractError(
                "invalid_execution_policy_requirements",
                "execution_policy_requirements must be validated.",
            )
        if not isinstance(self.allowed_tools, (tuple, list)) or isinstance(
            self.allowed_tools, (str, bytes)
        ):
            raise ContractError(
                "invalid_allowed_tools",
                "allowed_tools must be an exact sequence of bounded strings.",
            )
        if not isinstance(self.network_allowlist, (tuple, list)) or isinstance(
            self.network_allowlist, (str, bytes)
        ):
            raise ContractError(
                "invalid_network_allowlist",
                "network_allowlist must be an exact sequence of bounded strings.",
            )
        tools = tuple(self.allowed_tools)
        allowlist = tuple(self.network_allowlist)
        if len(set(tools)) != len(tools) or len(set(allowlist)) != len(allowlist):
            raise ContractError(
                "duplicate_execution_policy_value",
                "allowed_tools and network_allowlist must contain unique values.",
            )
        for index, value in enumerate(tools):
            require_bounded_text(value, f"allowed_tools[{index}]")
        for index, value in enumerate(allowlist):
            require_bounded_text(value, f"network_allowlist[{index}]")
        if self.network_policy is NetworkPolicy.DENIED and allowlist:
            raise ContractError(
                "invalid_network_policy",
                "Denied network policy requires an empty allowlist.",
            )
        if self.network_policy is NetworkPolicy.ALLOWLISTED and not allowlist:
            raise ContractError(
                "invalid_network_policy",
                "Allowlisted network policy requires an exact nonempty allowlist.",
            )
        object.__setattr__(self, "allowed_tools", tools)
        object.__setattr__(self, "network_allowlist", allowlist)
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

    def binding_payload(self) -> dict[str, Any]:
        return {
            "schema": "wc.research_attempt_intent_binding.v3",
            **{
                key: (
                    value.value
                    if isinstance(value, Enum)
                    else value.as_dict()
                    if isinstance(
                        value,
                        (
                            ResourceRequest,
                            CancellationPolicy,
                            ExecutionPolicyRequirements,
                        ),
                    )
                    else list(value)
                    if isinstance(value, tuple)
                    else value
                )
                for key, value in self.__dict__.items()
            },
        }

    @property
    def binding_digest(self) -> str:
        return sha256_bytes(canonical_json_bytes(self.binding_payload()))


@dataclass(frozen=True)
class ExecutionFence:
    fence_id: str
    provider_id: str
    coordination_id: str
    coordination_digest: str
    authorization_id: str
    authorization_digest: str
    source_commit: str
    source_digest: str

    def __post_init__(self) -> None:
        for field in (
            "fence_id",
            "provider_id",
            "coordination_id",
            "authorization_id",
        ):
            require_id(getattr(self, field), field)
        for field in (
            "coordination_digest",
            "authorization_digest",
            "source_digest",
        ):
            require_digest(getattr(self, field), field)
        require_commit(self.source_commit)

    @property
    def binding_digest(self) -> str:
        return sha256_bytes(
            canonical_json_bytes(
                {"schema": "wc.research_attempt_provider_fence.v2", **self.__dict__}
            )
        )

    def matches(self, intent: AttemptIntent) -> bool:
        return all(
            (
                self.provider_id == intent.provider_id,
                self.coordination_id == intent.coordination_id,
                self.coordination_digest == intent.coordination_digest,
                self.authorization_id == intent.authorization_id,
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
        object.__setattr__(
            self,
            "path",
            require_lexical_absolute_path(self.path, "artifact.path"),
        )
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
