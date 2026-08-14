"""Immutable domain records for the read-only research reference model."""

from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import InitVar, dataclass, field
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any, Generic, Mapping, TypeVar

from .json_support import canonical_json_bytes
from .validator import Finding, ValidationResult


CONTEXT_RENDERER_CONTRACT_VERSION = "reference-model-context-v1"
_CANONICAL_SNAPSHOT_ISSUER_TOKEN = object()
_CANONICAL_SNAPSHOT_ISSUER_SECRET = os.urandom(32)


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
    _issuance_token: InitVar[object | None] = None
    _issuer_token: object | None = field(
        default=None,
        init=False,
        repr=False,
        compare=False,
    )
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self, _issuance_token: object | None) -> None:
        object.__setattr__(
            self,
            "authorized_path",
            Path(self.authorized_path).resolve(),
        )
        if self.repo_root is not None:
            object.__setattr__(self, "repo_root", Path(self.repo_root).resolve())
        object.__setattr__(self, "state", deep_freeze(self.state))
        object.__setattr__(self, "_issuer_token", _issuance_token)
        self.verify_issued()

    def verify_issued(self) -> None:
        """Revalidate exact loader issuance and every sealed snapshot field."""

        if self._issuer_token is not _CANONICAL_SNAPSHOT_ISSUER_TOKEN:
            raise ValueError(
                "Canonical State snapshots are issued only by the canonical loader"
            )
        _require_exact_snapshot_fields(self)
        expected_seal = _canonical_snapshot_issuer_seal(
            authority_vector=self.authority_vector,
            authorized_path=self.authorized_path,
            raw_sha256=self.raw_sha256,
            schema_version=self.schema_version,
            validation_contract_sha256=self.validation_contract_sha256,
            state=self.state,
            validation=self.validation,
            normalized_digest=self.normalized_digest,
            repo_root=self.repo_root,
        )
        if not hmac.compare_digest(self._issuer_seal, expected_seal):
            raise ValueError("Canonical State snapshot issuer seal is stale")


def _require_exact_optional_text(value: Any, label: str) -> None:
    if value is not None and type(value) is not str:
        raise TypeError(f"Canonical State snapshot {label} is not exact text")


def _require_exact_authority_vector(value: Any) -> None:
    if type(value) is not AuthorityVector:
        raise TypeError("Canonical State snapshot requires an exact AuthorityVector")
    if type(value.source_class) is not SourceClass:
        raise TypeError("Canonical State snapshot source class is not exact")
    for label in (
        "canonical_state_path",
        "canonical_state_sha256",
        "validation_contract_sha256",
    ):
        if type(getattr(value, label)) is not str:
            raise TypeError(
                f"Canonical State snapshot authority {label} is not exact text"
            )
    if type(value.canonical_schema_version) is not int:
        raise TypeError("Canonical State snapshot authority schema version is not exact")
    for label in (
        "campaign_path",
        "campaign_sha256",
        "protocol_path",
        "protocol_sha256",
        "state_schema_path",
        "state_schema_sha256",
        "workbench_schema_path",
        "workbench_schema_sha256",
        "architecture_sha256",
        "contracts_sha256",
        "status_sha256",
        "testing_sha256",
        "workbench_sha256",
        "renderer_contract_version",
        "source_commit",
    ):
        _require_exact_optional_text(getattr(value, label), f"authority {label}")
    if type(value.workbench_record_revisions) is not tuple:
        raise TypeError(
            "Canonical State snapshot workbench revision vector is not exact"
        )
    for item in value.workbench_record_revisions:
        if (
            type(item) is not tuple
            or len(item) != 2
            or type(item[0]) is not str
            or type(item[1]) is not int
        ):
            raise TypeError(
                "Canonical State snapshot workbench revision entry is not exact"
            )


def _require_exact_snapshot_state(value: Any, location: str = "state") -> None:
    if type(value) is MappingProxyType:
        for key, item in value.items():
            if type(key) is not str:
                raise TypeError(
                    f"Canonical State snapshot {location} key is not exact text"
                )
            _require_exact_snapshot_state(item, f"{location}.{key}")
        return
    if type(value) is tuple:
        for index, item in enumerate(value):
            _require_exact_snapshot_state(item, f"{location}[{index}]")
        return
    if value is None or type(value) in {str, int, float, bool}:
        return
    raise TypeError(f"Canonical State snapshot {location} value is not exact JSON")


def _require_exact_snapshot_fields(snapshot: CanonicalStateSnapshot) -> None:
    _require_exact_authority_vector(snapshot.authority_vector)
    path_type = type(Path())
    if type(snapshot.authorized_path) is not path_type:
        raise TypeError("Canonical State snapshot authorized path is not exact")
    if snapshot.repo_root is not None and type(snapshot.repo_root) is not path_type:
        raise TypeError("Canonical State snapshot repository root is not exact")
    if type(snapshot.raw_sha256) is not str:
        raise TypeError("Canonical State snapshot raw digest is not exact text")
    if type(snapshot.schema_version) is not int:
        raise TypeError("Canonical State snapshot schema version is not exact")
    if type(snapshot.validation_contract_sha256) is not str:
        raise TypeError(
            "Canonical State snapshot validation-contract digest is not exact text"
        )
    if type(snapshot.normalized_digest) is not str:
        raise TypeError("Canonical State snapshot normalized digest is not exact text")
    if type(snapshot._issuer_seal) is not str:
        raise TypeError("Canonical State snapshot issuer seal is not exact text")
    _require_exact_snapshot_state(snapshot.state)
    if type(snapshot.validation) is not ValidationResult:
        raise TypeError("Canonical State snapshot validation is not exact")
    if type(snapshot.validation.findings) is not tuple:
        raise TypeError("Canonical State snapshot validation findings are not exact")
    if any(type(item) is not Finding for item in snapshot.validation.findings):
        raise TypeError("Canonical State snapshot validation finding is not exact")
    if type(snapshot.validation.counts) is not MappingProxyType:
        raise TypeError("Canonical State snapshot validation counts are not immutable")


def _canonical_snapshot_validation_material(validation: Any) -> Mapping[str, Any]:
    if type(validation) is not ValidationResult:
        raise TypeError("Canonical State snapshot validation is not exact")
    findings = validation.findings
    counts = validation.counts
    if type(findings) is not tuple:
        raise TypeError("Canonical State snapshot validation findings are not exact")
    if type(counts) is not MappingProxyType:
        raise TypeError("Canonical State snapshot validation counts are not immutable")
    finding_rows: list[dict[str, str]] = []
    for finding in findings:
        if type(finding) is not Finding or not all(
            type(value) is str
            for value in (finding.severity, finding.location, finding.message)
        ):
            raise TypeError("Canonical State snapshot finding is not exact")
        finding_rows.append(
            {
                "severity": finding.severity,
                "location": finding.location,
                "message": finding.message,
            }
        )
    if any(
        type(key) is not str or type(value) is not int
        for key, value in counts.items()
    ):
        raise TypeError("Canonical State snapshot validation counts are not exact")
    return {"findings": finding_rows, "counts": dict(counts)}


def _canonical_snapshot_issuer_seal(
    *,
    authority_vector: AuthorityVector,
    authorized_path: Path,
    raw_sha256: str,
    schema_version: int,
    validation_contract_sha256: str,
    state: Mapping[str, Any],
    validation: Any,
    normalized_digest: str,
    repo_root: Path | None,
) -> str:
    material = {
        "authority_vector": authority_vector.to_mapping(),
        "authorized_path": str(Path(authorized_path).resolve()),
        "raw_sha256": raw_sha256,
        "schema_version": schema_version,
        "validation_contract_sha256": validation_contract_sha256,
        "state": deep_thaw(state),
        "validation": _canonical_snapshot_validation_material(validation),
        "normalized_digest": normalized_digest,
        "repo_root": None if repo_root is None else str(Path(repo_root).resolve()),
    }
    return hmac.new(
        _CANONICAL_SNAPSHOT_ISSUER_SECRET,
        canonical_json_bytes(
            {"kind": "canonical_state_snapshot", "material": material}
        ),
        hashlib.sha256,
    ).hexdigest()


def _issue_canonical_state_snapshot(
    *,
    authority_vector: AuthorityVector,
    authorized_path: Path,
    raw_sha256: str,
    schema_version: int,
    validation_contract_sha256: str,
    state: Mapping[str, Any],
    validation: Any,
    normalized_digest: str,
    repo_root: Path | None,
) -> CanonicalStateSnapshot:
    """Issue the sole accepted Canonical State snapshot value."""

    value = CanonicalStateSnapshot(
        authority_vector=authority_vector,
        authorized_path=authorized_path,
        raw_sha256=raw_sha256,
        schema_version=schema_version,
        validation_contract_sha256=validation_contract_sha256,
        state=state,
        validation=validation,
        normalized_digest=normalized_digest,
        repo_root=repo_root,
        _issuance_token=_CANONICAL_SNAPSHOT_ISSUER_TOKEN,
        _issuer_seal=_canonical_snapshot_issuer_seal(
            authority_vector=authority_vector,
            authorized_path=authorized_path,
            raw_sha256=raw_sha256,
            schema_version=schema_version,
            validation_contract_sha256=validation_contract_sha256,
            state=state,
            validation=validation,
            normalized_digest=normalized_digest,
            repo_root=repo_root,
        ),
    )
    value.verify_issued()
    return value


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
