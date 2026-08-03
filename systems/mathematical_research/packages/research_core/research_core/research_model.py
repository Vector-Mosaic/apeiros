"""Immutable domain records for the read-only research reference model."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any, Generic, Mapping, TypeVar


CONTEXT_RENDERER_CONTRACT_VERSION = "reference-model-context-v1"


class SourceClass(str, Enum):
    """Authority class declared by every reference-model load."""

    LIVE_CANONICAL = "live_canonical"
    HISTORICAL_FIXTURE = "historical_fixture"
    SYNTHETIC_FIXTURE = "synthetic_fixture"


@dataclass(frozen=True, slots=True)
class TypedReference:
    """A namespace-qualified identity that cannot shadow another plane."""

    kind: str
    id: str

    def __post_init__(self) -> None:
        if not isinstance(self.kind, str) or not self.kind.strip():
            raise ValueError("reference kind must be a non-empty string")
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("reference id must be a non-empty string")

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.id}"

    def to_mapping(self) -> dict[str, str]:
        return {"kind": self.kind, "id": self.id}


def deep_freeze(value: Any) -> Any:
    """Recursively remove mutable aliases from JSON-like data."""

    if isinstance(value, Mapping):
        return MappingProxyType({str(key): deep_freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(deep_freeze(item) for item in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(deep_freeze(item) for item in value)
    return value


def deep_thaw(value: Any) -> Any:
    """Copy immutable JSON-like data into ordinary serialization containers."""

    if isinstance(value, Mapping):
        return {str(key): deep_thaw(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [deep_thaw(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted((deep_thaw(item) for item in value), key=repr)
    return value


@dataclass(frozen=True, slots=True)
class AuthorityVector:
    """Complete, deterministic provenance binding for one derived operation."""

    source_class: SourceClass
    canonical_state_path: str
    canonical_state_sha256: str
    canonical_schema_version: int
    validation_contract_sha256: str
    campaign_path: str | None = None
    campaign_sha256: str | None = None
    protocol_path: str | None = None
    protocol_sha256: str | None = None
    state_schema_path: str | None = None
    state_schema_sha256: str | None = None
    workbench_schema_path: str | None = None
    workbench_schema_sha256: str | None = None
    architecture_sha256: str | None = None
    contracts_sha256: str | None = None
    status_sha256: str | None = None
    testing_sha256: str | None = None
    workbench_sha256: str | None = None
    workbench_record_revisions: tuple[tuple[str, int], ...] = ()
    renderer_contract_version: str | None = None
    source_commit: str | None = None

    def to_mapping(self) -> dict[str, Any]:
        """Return the field-ordered deterministic JSON representation."""

        return {
            "source_class": self.source_class.value,
            "canonical_state_path": self.canonical_state_path,
            "canonical_state_sha256": self.canonical_state_sha256,
            "canonical_schema_version": self.canonical_schema_version,
            "validation_contract_sha256": self.validation_contract_sha256,
            "campaign_path": self.campaign_path,
            "campaign_sha256": self.campaign_sha256,
            "protocol_path": self.protocol_path,
            "protocol_sha256": self.protocol_sha256,
            "state_schema_path": self.state_schema_path,
            "state_schema_sha256": self.state_schema_sha256,
            "workbench_schema_path": self.workbench_schema_path,
            "workbench_schema_sha256": self.workbench_schema_sha256,
            "architecture_sha256": self.architecture_sha256,
            "contracts_sha256": self.contracts_sha256,
            "status_sha256": self.status_sha256,
            "testing_sha256": self.testing_sha256,
            "workbench_sha256": self.workbench_sha256,
            "workbench_record_revisions": [
                {"ref": ref, "revision": revision}
                for ref, revision in self.workbench_record_revisions
            ],
            "renderer_contract_version": self.renderer_contract_version,
            "source_commit": self.source_commit,
        }


@dataclass(frozen=True, slots=True)
class OperationFailure:
    code: str
    location: str
    message: str

    def to_mapping(self) -> dict[str, str]:
        return {
            "code": self.code,
            "location": self.location,
            "message": self.message,
        }


T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class OperationResult(Generic[T]):
    """Proof-neutral result envelope shared by reference-model operations."""

    value: T | None
    findings: tuple[Any, ...] = ()
    authority_vector: AuthorityVector | None = None
    metrics: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    failure: OperationFailure | None = None
    mathematical_effect: str = "none"

    def __post_init__(self) -> None:
        object.__setattr__(self, "findings", tuple(self.findings))
        object.__setattr__(self, "metrics", deep_freeze(dict(self.metrics)))
        if self.mathematical_effect != "none":
            raise ValueError("reference-model operations are mathematically inert")
        if self.value is not None and self.failure is not None:
            raise ValueError("an operation result cannot contain value and failure")

    @property
    def ok(self) -> bool:
        return self.value is not None and self.failure is None and not any(
            getattr(item, "severity", None) == "ERROR" for item in self.findings
        )


@dataclass(frozen=True, slots=True)
class CanonicalStateSnapshot:
    """One exact, validated, deeply immutable Research State capture."""

    authority_vector: AuthorityVector
    authorized_path: Path
    raw_sha256: str
    schema_version: int
    validation_contract_sha256: str
    state: Mapping[str, Any]
    validation: Any
    normalized_digest: str
    repo_root: Path | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "authorized_path", self.authorized_path.resolve())
        if self.repo_root is not None:
            object.__setattr__(self, "repo_root", self.repo_root.resolve())
        object.__setattr__(self, "state", deep_freeze(self.state))


@dataclass(frozen=True, slots=True)
class LegacyCampaignSnapshot:
    """Campaign/protocol capture bound to the same exact canonical snapshot."""

    canonical_snapshot: CanonicalStateSnapshot
    authority_vector: AuthorityVector
    campaign_path: Path
    campaign_bytes: bytes
    campaign_sha256: str
    control: Mapping[str, Any]
    protocol_path: Path
    protocol_bytes: bytes
    protocol_sha256: str
    validation: Any
    validation_contract_sha256: str
    normalized_digest: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "campaign_path", self.campaign_path.resolve())
        object.__setattr__(self, "protocol_path", self.protocol_path.resolve())
        object.__setattr__(self, "campaign_bytes", bytes(self.campaign_bytes))
        object.__setattr__(self, "protocol_bytes", bytes(self.protocol_bytes))
        object.__setattr__(self, "control", deep_freeze(self.control))


@dataclass(frozen=True, slots=True)
class DerivedView:
    """Generic immutable projection owned by the read-only derived plane."""

    name: str
    authority_class: str
    source_vector: AuthorityVector
    payload: Mapping[str, Any]
    digest_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "payload", deep_freeze(self.payload))


@dataclass(frozen=True, slots=True)
class ProjectionBundle:
    """Deterministically keyed collection of derived views."""

    views: Mapping[str, DerivedView]
    digest_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "views", MappingProxyType(dict(self.views)))
