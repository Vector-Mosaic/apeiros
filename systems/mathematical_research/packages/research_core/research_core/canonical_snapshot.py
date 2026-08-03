"""Authorized, exact-byte, read-only snapshots for Mathematical Research."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Mapping

from .campaign_validator import extract_campaign_control, validate_campaign
from .json_support import (
    DuplicateKeyError,
    NonFiniteJSONError,
    canonical_json_bytes,
    loads_strict_json_bytes,
)
from .research_model import (
    AuthorityVector,
    CanonicalStateSnapshot,
    LegacyCampaignSnapshot,
    OperationFailure,
    OperationResult,
    SourceClass,
    deep_freeze,
    deep_thaw,
)
from .validator import Finding, ValidationResult, validate_state


CANONICAL_STATE_REPO_PATH = (
    "systems/mathematical_research/projects/riemann_hypothesis/research_state.json"
)
CANONICAL_CAMPAIGN_REPO_PATH = (
    "docs/systems/mathematical_research/Operations/RH_Active_Research_Campaign.md"
)
CANONICAL_PROTOCOL_REPO_PATH = (
    "docs/systems/mathematical_research/Operations/Research_Protocol.md"
)
STATE_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/research_state.schema.json"
)
WORKBENCH_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/research_workbench.schema.json"
)
AUTHORITY_DOCUMENT_PATHS = {
    "architecture_sha256": "docs/systems/mathematical_research/Architecture.md",
    "contracts_sha256": "docs/systems/mathematical_research/Contracts.md",
    "status_sha256": "docs/systems/mathematical_research/Status.md",
    "testing_sha256": "docs/systems/mathematical_research/Testing.md",
}
VALIDATION_CONTRACT_REPO_PATHS = (
    "systems/mathematical_research/packages/research_core/research_core/json_support.py",
    "systems/mathematical_research/contracts/schemas/research_state.schema.json",
    "systems/mathematical_research/packages/research_core/research_core/validator.py",
    "systems/mathematical_research/packages/research_core/research_core/campaign_contract.py",
    "systems/mathematical_research/packages/research_core/research_core/campaign_discovery_validator.py",
    "systems/mathematical_research/packages/research_core/research_core/campaign_validator.py",
)


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _coerce_source_class(value: SourceClass | str) -> SourceClass:
    return value if isinstance(value, SourceClass) else SourceClass(value)


def _failure(
    code: str,
    location: str,
    message: str,
    *,
    findings: tuple[Finding, ...] = (),
    metrics: Mapping[str, Any] | None = None,
) -> OperationResult[Any]:
    attached = findings or (Finding("ERROR", location, message),)
    return OperationResult(
        value=None,
        findings=attached,
        metrics=metrics or {},
        failure=OperationFailure(code, location, message),
    )


def _repo_path(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def _resolve(root: Path, value: Path | str | None, default: str) -> Path:
    raw = Path(default) if value is None else Path(value)
    return (root / raw).resolve() if not raw.is_absolute() else raw.resolve()


def _authorize(
    root: Path,
    actual: Path,
    expected_repo_path: str,
    source_class: SourceClass,
) -> OperationResult[Any] | None:
    expected = (root / expected_repo_path).resolve()
    if source_class is SourceClass.LIVE_CANONICAL and actual.resolve() != expected:
        return _failure(
            "canonical_source_not_authoritative",
            str(actual),
            f"live_canonical source must resolve to {expected_repo_path}",
        )
    return None


def _read_required(path: Path) -> bytes:
    return path.read_bytes()


def _capture_contract_surfaces(root: Path) -> dict[Path, bytes]:
    captured: dict[Path, bytes] = {}
    for repo_path in VALIDATION_CONTRACT_REPO_PATHS:
        path = (root / repo_path).resolve()
        captured[path] = _read_required(path)
    for repo_path in AUTHORITY_DOCUMENT_PATHS.values():
        path = (root / repo_path).resolve()
        captured[path] = _read_required(path)
    workbench_schema = (root / WORKBENCH_SCHEMA_REPO_PATH).resolve()
    if workbench_schema.exists():
        captured[workbench_schema] = _read_required(workbench_schema)
    return captured


def _ordered_contract_digest(root: Path, captured: Mapping[Path, bytes]) -> str:
    digest = hashlib.sha256()
    for repo_path in VALIDATION_CONTRACT_REPO_PATHS:
        path = (root / repo_path).resolve()
        name = repo_path.encode("utf-8")
        raw = captured[path]
        digest.update(len(name).to_bytes(8, "big"))
        digest.update(name)
        digest.update(len(raw).to_bytes(8, "big"))
        digest.update(raw)
    return digest.hexdigest()


def validation_contract_digest(repo_root: Path | str) -> str:
    """Hash the ordered parser/schema/semantic contract surfaces."""

    root = Path(repo_root).resolve()
    return _ordered_contract_digest(root, _capture_contract_surfaces(root))


def _authority_vector(
    *,
    root: Path,
    source_class: SourceClass,
    state_path: Path,
    state_sha256: str,
    schema_version: int,
    captured: Mapping[Path, bytes],
    validation_digest: str,
    campaign_path: Path | None = None,
    campaign_sha256: str | None = None,
    protocol_path: Path | None = None,
    protocol_sha256: str | None = None,
    source_commit: str | None = None,
) -> AuthorityVector:
    schema_path = (root / STATE_SCHEMA_REPO_PATH).resolve()
    workbench_path = (root / WORKBENCH_SCHEMA_REPO_PATH).resolve()
    document_hashes = {
        field: _sha256(captured[(root / repo_path).resolve()])
        for field, repo_path in AUTHORITY_DOCUMENT_PATHS.items()
    }
    return AuthorityVector(
        source_class=source_class,
        canonical_state_path=_repo_path(root, state_path),
        canonical_state_sha256=state_sha256,
        canonical_schema_version=schema_version,
        validation_contract_sha256=validation_digest,
        campaign_path=_repo_path(root, campaign_path) if campaign_path else None,
        campaign_sha256=campaign_sha256,
        protocol_path=_repo_path(root, protocol_path) if protocol_path else None,
        protocol_sha256=protocol_sha256,
        state_schema_path=STATE_SCHEMA_REPO_PATH,
        state_schema_sha256=_sha256(captured[schema_path]),
        workbench_schema_path=(
            WORKBENCH_SCHEMA_REPO_PATH if workbench_path in captured else None
        ),
        workbench_schema_sha256=(
            _sha256(captured[workbench_path]) if workbench_path in captured else None
        ),
        architecture_sha256=document_hashes["architecture_sha256"],
        contracts_sha256=document_hashes["contracts_sha256"],
        status_sha256=document_hashes["status_sha256"],
        testing_sha256=document_hashes["testing_sha256"],
        source_commit=source_commit,
    )


def _parse_validate_state(
    raw: bytes, location: str
) -> tuple[Mapping[str, Any] | None, ValidationResult | None, OperationResult[Any] | None]:
    try:
        value = loads_strict_json_bytes(raw)
    except DuplicateKeyError as exc:
        return None, None, _failure("duplicate_json_key", location, str(exc))
    except (UnicodeDecodeError, NonFiniteJSONError, ValueError) as exc:
        return None, None, _failure(
            "canonical_state_schema_invalid", location, f"unable to parse state: {exc}"
        )
    if not isinstance(value, Mapping):
        return None, None, _failure(
            "canonical_state_schema_invalid", location, "top-level state must be an object"
        )
    validation = validate_state(value)
    if not validation.ok:
        code = (
            "canonical_state_schema_invalid"
            if any("Research State schema:" in item.message for item in validation.errors)
            else "canonical_state_invalid"
        )
        return None, validation, _failure(
            code,
            location,
            "canonical state failed structural or semantic validation",
            findings=validation.findings,
            metrics=validation.counts,
        )
    return value, validation, None


def _ensure_unchanged(captured: Mapping[Path, bytes]) -> OperationResult[Any] | None:
    for path, expected in captured.items():
        try:
            actual = path.read_bytes()
        except OSError as exc:
            return _failure(
                "authority_surface_changed", str(path), f"final readback failed: {exc}"
            )
        if actual != expected:
            return _failure(
                "authority_surface_changed",
                str(path),
                "authority bytes changed during snapshot construction",
            )
    return None


def _build_canonical(
    *,
    root: Path,
    source_class: SourceClass,
    state_path: Path,
    state_raw: bytes,
    captured: Mapping[Path, bytes],
    source_commit: str | None,
    campaign_path: Path | None = None,
    campaign_sha256: str | None = None,
    protocol_path: Path | None = None,
    protocol_sha256: str | None = None,
) -> tuple[CanonicalStateSnapshot | None, OperationResult[Any] | None]:
    state, validation, failed = _parse_validate_state(state_raw, str(state_path))
    if failed is not None or state is None or validation is None:
        return None, failed
    schema_version = state.get("schema_version")
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        return None, _failure(
            "canonical_state_schema_invalid",
            "schema_version",
            "canonical schema version must be an integer",
        )
    state_sha256 = _sha256(state_raw)
    contract_sha256 = _ordered_contract_digest(root, captured)
    authority = _authority_vector(
        root=root,
        source_class=source_class,
        state_path=state_path,
        state_sha256=state_sha256,
        schema_version=schema_version,
        captured=captured,
        validation_digest=contract_sha256,
        campaign_path=campaign_path,
        campaign_sha256=campaign_sha256,
        protocol_path=protocol_path,
        protocol_sha256=protocol_sha256,
        source_commit=source_commit,
    )
    normalized = _sha256(canonical_json_bytes(state))
    snapshot = CanonicalStateSnapshot(
        authority_vector=authority,
        authorized_path=state_path,
        raw_sha256=state_sha256,
        schema_version=schema_version,
        validation_contract_sha256=contract_sha256,
        state=deep_freeze(state),
        validation=validation,
        normalized_digest=normalized,
    )
    return snapshot, None


def normalized_state_digest(state: Mapping[str, Any]) -> str:
    """Hash the deterministic JSON meaning of an immutable state tree."""

    return _sha256(canonical_json_bytes(deep_thaw(state)))


def verify_snapshot_integrity(snapshot: CanonicalStateSnapshot) -> bool:
    """Confirm that a snapshot still has its construction-time meaning."""

    return normalized_state_digest(snapshot.state) == snapshot.normalized_digest


def load_canonical_snapshot(
    repo_root: Path | str,
    *,
    state_path: Path | str | None = None,
    source_class: SourceClass | str = SourceClass.LIVE_CANONICAL,
    source_commit: str | None = None,
) -> OperationResult[CanonicalStateSnapshot]:
    """Load one canonical or explicitly non-authoritative state snapshot."""

    root = Path(repo_root).resolve()
    try:
        source = _coerce_source_class(source_class)
    except ValueError as exc:
        return _failure("canonical_source_not_authoritative", "source_class", str(exc))
    resolved_state = _resolve(root, state_path, CANONICAL_STATE_REPO_PATH)
    unauthorized = _authorize(root, resolved_state, CANONICAL_STATE_REPO_PATH, source)
    if unauthorized is not None:
        return unauthorized
    try:
        state_raw = _read_required(resolved_state)
        captured = _capture_contract_surfaces(root)
    except OSError as exc:
        return _failure("canonical_state_invalid", str(resolved_state), str(exc))
    captured = dict(captured)
    captured[resolved_state] = state_raw
    snapshot, failed = _build_canonical(
        root=root,
        source_class=source,
        state_path=resolved_state,
        state_raw=state_raw,
        captured=captured,
        source_commit=source_commit,
    )
    if failed is not None or snapshot is None:
        return failed
    if not verify_snapshot_integrity(snapshot):
        return _failure(
            "canonical_snapshot_mutated",
            str(resolved_state),
            "normalized snapshot digest changed during construction",
        )
    if source is SourceClass.LIVE_CANONICAL:
        changed = _ensure_unchanged(captured)
        if changed is not None:
            return changed
    return OperationResult(
        value=snapshot,
        findings=snapshot.validation.findings,
        authority_vector=snapshot.authority_vector,
        metrics=snapshot.validation.counts,
    )


def load_legacy_campaign_snapshot(
    repo_root: Path | str,
    *,
    state_path: Path | str | None = None,
    campaign_path: Path | str | None = None,
    protocol_path: Path | str | None = None,
    source_class: SourceClass | str = SourceClass.LIVE_CANONICAL,
    source_commit: str | None = None,
) -> OperationResult[LegacyCampaignSnapshot]:
    """Load Campaign v4 and protocol against one same-buffer state capture."""

    root = Path(repo_root).resolve()
    try:
        source = _coerce_source_class(source_class)
    except ValueError as exc:
        return _failure("canonical_source_not_authoritative", "source_class", str(exc))
    resolved_state = _resolve(root, state_path, CANONICAL_STATE_REPO_PATH)
    resolved_campaign = _resolve(root, campaign_path, CANONICAL_CAMPAIGN_REPO_PATH)
    resolved_protocol = _resolve(root, protocol_path, CANONICAL_PROTOCOL_REPO_PATH)
    for actual, expected in (
        (resolved_state, CANONICAL_STATE_REPO_PATH),
        (resolved_campaign, CANONICAL_CAMPAIGN_REPO_PATH),
        (resolved_protocol, CANONICAL_PROTOCOL_REPO_PATH),
    ):
        unauthorized = _authorize(root, actual, expected, source)
        if unauthorized is not None:
            return unauthorized
    try:
        state_raw = _read_required(resolved_state)
        campaign_raw = _read_required(resolved_campaign)
        protocol_raw = _read_required(resolved_protocol)
        captured = _capture_contract_surfaces(root)
    except OSError as exc:
        return _failure("campaign_compatibility_invalid", str(root), str(exc))
    captured = dict(captured)
    captured.update(
        {
            resolved_state: state_raw,
            resolved_campaign: campaign_raw,
            resolved_protocol: protocol_raw,
        }
    )
    campaign_sha256 = _sha256(campaign_raw)
    protocol_sha256 = _sha256(protocol_raw)
    canonical, failed = _build_canonical(
        root=root,
        source_class=source,
        state_path=resolved_state,
        state_raw=state_raw,
        captured=captured,
        source_commit=source_commit,
        campaign_path=resolved_campaign,
        campaign_sha256=campaign_sha256,
        protocol_path=resolved_protocol,
        protocol_sha256=protocol_sha256,
    )
    if failed is not None or canonical is None:
        return failed
    if not verify_snapshot_integrity(canonical):
        return _failure(
            "canonical_snapshot_mutated",
            str(resolved_state),
            "normalized snapshot digest changed during construction",
        )
    try:
        campaign_text = campaign_raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        return _failure(
            "campaign_compatibility_invalid", str(resolved_campaign), str(exc)
        )
    control, extraction_findings = extract_campaign_control(campaign_text)
    if control is None:
        return _failure(
            "campaign_compatibility_invalid",
            str(resolved_campaign),
            "campaign control could not be extracted",
            findings=extraction_findings,
        )
    campaign_validation = validate_campaign(
        control,
        canonical.state,
        state_sha256=canonical.raw_sha256,
        protocol_sha256=protocol_sha256,
        markdown_text=campaign_text,
        expected_state_path=_repo_path(root, resolved_state),
        expected_protocol_path=_repo_path(root, resolved_protocol),
    )
    combined_findings = extraction_findings + campaign_validation.findings
    if campaign_validation.errors:
        return _failure(
            "campaign_compatibility_invalid",
            str(resolved_campaign),
            "campaign is incompatible with the captured canonical state",
            findings=combined_findings,
            metrics=campaign_validation.counts,
        )
    normalized_digest = _sha256(
        canonical_json_bytes(
            {
                "authority_vector": canonical.authority_vector.to_mapping(),
                "control": control,
                "campaign_sha256": campaign_sha256,
                "protocol_sha256": protocol_sha256,
            }
        )
    )
    snapshot = LegacyCampaignSnapshot(
        canonical_snapshot=canonical,
        authority_vector=canonical.authority_vector,
        campaign_path=resolved_campaign,
        campaign_bytes=campaign_raw,
        campaign_sha256=campaign_sha256,
        control=deep_freeze(control),
        protocol_path=resolved_protocol,
        protocol_bytes=protocol_raw,
        protocol_sha256=protocol_sha256,
        validation=campaign_validation,
        validation_contract_sha256=canonical.validation_contract_sha256,
        normalized_digest=normalized_digest,
    )
    if source is SourceClass.LIVE_CANONICAL:
        changed = _ensure_unchanged(captured)
        if changed is not None:
            return changed
    return OperationResult(
        value=snapshot,
        findings=combined_findings,
        authority_vector=snapshot.authority_vector,
        metrics={**canonical.validation.counts, **campaign_validation.counts},
    )
