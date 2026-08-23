"""Codex-facing application boundary for productive RH Mission state.

This facade composes Mathematical Research domain owners.  It owns no
mathematical policy, persistence, process lifecycle, prompt generation, or
authority issuance. Unsupported semantic operations are rejected directly.
"""

from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from .canonical_snapshot import load_canonical_snapshot
from .context_catalog import (
    commit_context_revision,
    issue_context_catalog,
    issue_context_revision,
    issue_executive_context_source,
    issue_native_context_panorama,
    parse_native_context_handle,
    read_context_revision,
    render_native_context_handle,
    resolve_native_context_handle_for_checkpoint,
    retrieve_native_context,
    search_native_context,
)
from .evidence_store import EvidenceCAS
from .mission_executive import (
    commit_continuation_checkpoint,
    commit_executive_epoch,
    commit_failed_executive_epoch,
    issue_executive_strategy_decision,
    prepare_checkpoint_reference,
    prepare_continuation_checkpoint,
    prepare_executive_epoch_record,
    prepare_failed_executive_epoch_record,
    read_continuity_entry,
    read_current_executive_epoch_authority,
    reconstruct_mission_frontier,
)
from .mission_evidence import (
    CaptureScope,
    RawCaptureArtifactInput,
    commit_evidence_meaning,
    commit_raw_capture,
    prepare_evidence_meaning,
    prepare_raw_capture,
    read_evidence_meaning,
    read_raw_capture,
)
from .mission_model import (
    MissionBundle,
    MissionFenceReason,
    MissionTransitionKind,
    apply_executive_strategy_decision,
    executive_strategy_transition_parameters,
    fence_mission,
    issue_mission_state_transition,
    validate_mission_bundle,
)
from .mission_operation_contract import (
    CHECKPOINT,
    INTERPRET_MATERIAL,
    MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
    ORIENT,
    RECORD_CONTEXT,
    RECORD_STRATEGY,
    RETRIEVE,
    MissionOperationContractError,
    mission_operation,
    project_operation_capabilities,
    validate_semantic_request,
    validate_semantic_result,
)
from .mission_semantic_output import semantic_output_contract
from .json_support import canonical_json_bytes, loads_strict_json
from .research_model import CanonicalStateSnapshot, OperationResult, deep_thaw
from .research_projections import project_autonomous_context
from .workspace_paths import (
    WorkspacePaths,
    attest_current_principal,
    stable_principal_owner_binding,
)
from .workspace_store import (
    StaleCommandError,
    WorkspaceIntegrityError,
    WorkspaceStore,
)


MISSION_INTERFACE_STABILITY = "noncanonical_runtime"
MISSION_SEMANTIC_PREVIEW_SCHEMA_VERSION = (
    "mathematical_research.mission_semantic_preview.v1"
)
_Clock = Callable[[], datetime]

_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_ACTOR = "coordinating-codex"
_OWNER_BOOTSTRAP_ACTOR = "rh-mission-owner-genesis"
_REPO_ROOT = Path(__file__).resolve().parents[5]


def _require_text(value: Any, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MissionInterfaceError(
            "mission_interface_request_invalid",
            f"{location} must be a non-empty string.",
        )
    return value


def _require_int_or_none(value: Any, location: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise MissionInterfaceError(
            "mission_interface_request_invalid",
            f"{location} must be a positive integer or null.",
        )
    return value


def _require_digest_or_none(value: Any, location: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise MissionInterfaceError(
            "mission_interface_request_invalid",
            f"{location} must be a lowercase SHA-256 digest or null.",
        )
    return value


def _require_operation_value(result: OperationResult[Any], operation: str) -> Any:
    if not result.ok or result.value is None:
        failure = result.failure
        raise MissionInterfaceError(
            failure.code if failure is not None else "mission_interface_owner_rejected",
            (
                f"{operation} owner rejected the request: {failure.message}"
                if failure is not None
                else f"{operation} owner rejected the request."
            ),
        )
    return result.value


def _semantic_result(
    operation: str,
    *,
    result: Mapping[str, Any] | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    unavailable: bool = False,
) -> Mapping[str, Any]:
    """Issue one closed model-facing result at the exact property strength."""

    if (result is None) == (error_code is None):
        raise ValueError("semantic result requires exactly one result or error")
    if result is not None:
        envelope: Mapping[str, Any] = {
            "schema_version": MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
            "operation": operation,
            "status": "completed",
            "result": deep_thaw(result),
            "error": None,
        }
    else:
        metadata = {
            str(item["code"]): item for item in mission_operation(operation)["errors"]
        }.get(str(error_code))
        if metadata is None:
            raise ValueError(f"operation {operation!r} has no error {error_code!r}")
        envelope = {
            "schema_version": MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
            "operation": operation,
            "status": "unavailable" if unavailable else "rejected",
            "result": None,
            "error": {
                "code": error_code,
                "message": _require_text(error_message, "semantic error message"),
                "property": metadata["property"],
                "failure_scope": metadata["failure_scope"],
                "correction": metadata["correction"],
            },
        }
    return deep_thaw(validate_semantic_result(operation, envelope))


def _lean_reconstruction_value(value: Any) -> Any:
    """Remove storage proofs while preserving readable research state."""

    if isinstance(value, Mapping):
        reference_keys = {
            "kind",
            "owner",
            "project_id",
            "root_identity",
            "identity",
            "revision",
            "digest_sha256",
            "head_role",
        }
        if reference_keys.issubset(value):
            kind = _require_text(value["kind"], "reference kind")
            identity = _require_text(value["identity"], "reference identity")
            outward_kind = (
                kind
                if kind in {"branch", "context", "evidence", "strategy"}
                else "evidence"
            )
            return {"kind": kind, "id": f"{outward_kind}:{identity}"}
        omitted = {
            "allowed_network_scopes",
            "allowed_tools",
            "expires_at",
            "store_binding",
            "store_preconditions",
            "mission_bundle_sha256",
            "projection_sha256",
            "resource_ceilings",
            "unresolved_decision_bundle_ceiling",
            "transcript_required",
            "nonclaims",
        }
        return {
            str(key): _lean_reconstruction_value(item)
            for key, item in value.items()
            if key not in omitted
            and not str(key).endswith("_sha256")
            and not str(key).endswith("_digest")
        }
    if isinstance(value, (list, tuple)):
        return [_lean_reconstruction_value(item) for item in value]
    return value


_READABLE_INTERNAL_KEYS = frozenset(
    {
        "authorization",
        "authorization_runtime",
        "blob_roles",
        "canonical_authority",
        "canonical_effect",
        "canonical_pre_state",
        "closure",
        "closure_id",
        "custody",
        "effective",
        "executive_epoch_id",
        "handle",
        "lifecycle",
        "mathematical_effect",
        "mission_revision",
        "owner",
        "project_commit",
        "project_id",
        "provenance",
        "reachability",
        "relations",
        "root_identity",
        "schema_version",
        "store_binding",
        "store_preconditions",
        "strategy_effect",
        "writer",
    }
)
_RAW_CONTEXT_HANDLE_RE = re.compile(r"ctxh1(?:/[^\s\"'<>]*)?")


def _readable_research_value(value: Any) -> Any:
    """Project mathematical content without exposing owner/store machinery."""

    if isinstance(value, Mapping):
        projected: dict[str, Any] = {}
        for key, item in value.items():
            text = str(key)
            lowered = text.casefold()
            if (
                lowered in _READABLE_INTERNAL_KEYS
                or lowered in {"digest", "sha256"}
                or lowered.endswith("_sha256")
                or lowered.endswith("_digest")
                or "provenance" in lowered
                or "closure" in lowered
                or "lifecycle" in lowered
                or "authorization" in lowered
                or "owner" in lowered
            ):
                continue
            projected[text] = _readable_research_value(item)
        return projected
    if isinstance(value, (list, tuple)):
        return [_readable_research_value(item) for item in value]
    if isinstance(value, str):
        projected = _RAW_CONTEXT_HANDLE_RE.sub("[internal-reference]", value)
        if projected.lstrip().startswith(("{", "[")):
            try:
                return _readable_research_value(loads_strict_json(projected))
            except (TypeError, ValueError):
                pass
        return projected
    return value


def _readable_content(value: Any) -> str:
    if isinstance(value, str):
        try:
            value = loads_strict_json(value)
        except (TypeError, ValueError):
            return str(_readable_research_value(value))
    return canonical_json_bytes(_readable_research_value(value)).decode("utf-8")


def _semantic_owner_failure_code(operation: str, exc: BaseException) -> str:
    if isinstance(exc, MissionOperationContractError):
        return exc.code
    if isinstance(exc, MissionInterfaceError):
        declared = {
            str(item["code"]) for item in mission_operation(operation)["errors"]
        }
        if exc.code in declared:
            return exc.code
    if isinstance(exc, StaleCommandError):
        return "mission_operation_state_conflict"
    if isinstance(exc, WorkspaceIntegrityError):
        return "mission_operation_unavailable"
    if (
        isinstance(exc, MissionInterfaceError)
        and exc.code == "mission_interface_mission_fenced"
    ):
        return "mission_fenced"
    if operation == RETRIEVE and isinstance(exc, MissionInterfaceError):
        return "mission_material_not_found"
    if operation == RETRIEVE and isinstance(exc, (KeyError, TypeError, ValueError)):
        return "mission_material_not_found"
    return {
        RECORD_STRATEGY: "mission_strategy_rejected",
        RECORD_CONTEXT: "mission_context_rejected",
        INTERPRET_MATERIAL: "mission_material_not_preserved",
        CHECKPOINT: "mission_checkpoint_rejected",
    }.get(operation, "mission_operation_state_conflict")


def _host_utc_now() -> datetime:
    """Return the trusted host clock used for live operational authority."""

    return datetime.now(timezone.utc)


def _utc_timestamp(value: datetime, *, location: str) -> str:
    if type(value) is not datetime or value.tzinfo is None:
        raise MissionInterfaceError(
            "mission_interface_clock_invalid",
            f"{location} must be one timezone-aware host datetime.",
        )
    return (
        value.astimezone(timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def _authorization_expiry(value: Any, *, location: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise MissionInterfaceError(
            "mission_authorization_invalid",
            f"{location} must be an ISO-8601 timestamp or null.",
        )
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise MissionInterfaceError(
            "mission_authorization_invalid",
            f"{location} must be an ISO-8601 timestamp or null.",
        ) from exc
    if parsed.tzinfo is None:
        raise MissionInterfaceError(
            "mission_authorization_invalid",
            f"{location} must include a timezone.",
        )
    return parsed.astimezone(timezone.utc)


def _authorization_runtime_snapshot(
    document: Mapping[str, Any],
    *,
    mission_id: str,
    evaluated_at: datetime,
) -> Mapping[str, Any]:
    """Evaluate the exact effective authorization ancestry at trusted host time."""

    evaluated_at_text = _utc_timestamp(
        evaluated_at,
        location="authorization_runtime.evaluated_at",
    )
    now = evaluated_at.astimezone(timezone.utc)
    missions = [
        item
        for item in document.get("missions", ())
        if isinstance(item, Mapping) and item.get("mission_id") == mission_id
    ]
    if len(missions) != 1:
        raise MissionInterfaceError(
            "mission_interface_identity_mismatch",
            "Expected Mission is absent or ambiguous while evaluating authorization.",
        )
    mission_authorization_id = missions[0].get("authorization_id")
    effective_authorization_id = document.get("effective_authorization_id")
    if (
        not isinstance(effective_authorization_id, str)
        or not effective_authorization_id.strip()
        or mission_authorization_id != effective_authorization_id
    ):
        raise MissionInterfaceError(
            "mission_authorization_invalid",
            "Mission does not bind the exact effective authorization head.",
        )
    raw_authorizations = document.get("authorizations")
    if not isinstance(raw_authorizations, (list, tuple)):
        raise MissionInterfaceError(
            "mission_authorization_invalid",
            "Mission authorization collection is unavailable.",
        )
    authorizations: dict[str, Mapping[str, Any]] = {}
    for item in raw_authorizations:
        if not isinstance(item, Mapping):
            raise MissionInterfaceError(
                "mission_authorization_invalid",
                "Mission authorization collection contains a non-object record.",
            )
        authorization_id = item.get("authorization_id")
        if (
            not isinstance(authorization_id, str)
            or not authorization_id.strip()
            or authorization_id in authorizations
        ):
            raise MissionInterfaceError(
                "mission_authorization_invalid",
                "Mission authorization identities are missing or ambiguous.",
            )
        authorizations[authorization_id] = item

    chain: list[Mapping[str, Any]] = []
    expired_ids: list[str] = []
    seen: set[str] = set()
    current_id: str | None = effective_authorization_id
    earliest_expiry: datetime | None = None
    while current_id is not None:
        if current_id in seen:
            raise MissionInterfaceError(
                "mission_authorization_invalid",
                "Mission authorization ancestry contains a cycle.",
            )
        seen.add(current_id)
        authorization = authorizations.get(current_id)
        if authorization is None:
            raise MissionInterfaceError(
                "mission_authorization_invalid",
                "Mission authorization ancestry contains an unresolved parent.",
            )
        expiry = _authorization_expiry(
            authorization.get("expires_at"),
            location=f"authorization[{current_id}].expires_at",
        )
        expired = expiry is not None and now >= expiry
        if expired:
            expired_ids.append(current_id)
        if expiry is not None and (
            earliest_expiry is None or expiry < earliest_expiry
        ):
            earliest_expiry = expiry
        parent_id = authorization.get("parent_authorization_id")
        if parent_id is not None and (
            not isinstance(parent_id, str) or not parent_id.strip()
        ):
            raise MissionInterfaceError(
                "mission_authorization_invalid",
                "Mission authorization parent identity is malformed.",
            )
        chain.append(
            {
                "authorization_id": current_id,
                "mode": authorization.get("mode"),
                "parent_authorization_id": parent_id,
                "expires_at": (
                    _utc_timestamp(expiry, location=f"authorization[{current_id}].expires_at")
                    if expiry is not None
                    else None
                ),
                "expired": expired,
            }
        )
        current_id = parent_id

    return {
        "evaluated_at": evaluated_at_text,
        "effective_authorization_id": effective_authorization_id,
        "chain_authorization_ids": [item["authorization_id"] for item in chain],
        "chain": chain,
        "earliest_expires_at": (
            _utc_timestamp(
                earliest_expiry,
                location="authorization_runtime.earliest_expires_at",
            )
            if earliest_expiry is not None
            else None
        ),
        "expired_authorization_ids": expired_ids,
        "valid_now": not expired_ids,
    }


def _owner_genesis_authorization_runtime(
    document: Mapping[str, Any],
    *,
    mission_id: str,
    authority_source_ref: str,
    evaluated_at: datetime,
) -> Mapping[str, Any]:
    """Validate the effective owner-root ancestry for one real Mission genesis."""

    runtime = _authorization_runtime_snapshot(
        document,
        mission_id=mission_id,
        evaluated_at=evaluated_at,
    )
    if not runtime["valid_now"]:
        raise MissionInterfaceError(
            "mission_authorization_expired",
            "Owner Mission authorization is expired at trusted host time.",
        )
    authorizations = {
        item["authorization_id"]: item for item in document["authorizations"]
    }
    chain = [
        authorizations[authorization_id]
        for authorization_id in runtime["chain_authorization_ids"]
    ]
    if (
        not chain
        or chain[-1]["mode"] != "owner_root"
        or chain[-1]["parent_authorization_id"] is not None
        or any(
            item["mode"]
            not in {"owner_root", "owner_expansion", "restrictive_descendant"}
            for item in chain
        )
    ):
        raise MissionInterfaceError(
            "mission_authorization_invalid",
            "Owner Mission genesis requires one owner-root-to-effective authorization chain.",
        )
    effective_source = next(
        (
            item["authority_source_ref"]
            for item in chain
            if isinstance(item["authority_source_ref"], str)
            and item["authority_source_ref"].strip()
        ),
        None,
    )
    if effective_source != authority_source_ref:
        raise MissionInterfaceError(
            "mission_authorization_invalid",
            "Explicit owner authority_source_ref differs from the effective authorization chain.",
        )
    return runtime


class MissionInterfaceError(RuntimeError):
    """Safe application-boundary failure with one stable error code."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        missing_owner_primitives: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message)
        self.code = code
        self.missing_owner_primitives = missing_owner_primitives


class MissionInterfaceUnavailable(MissionInterfaceError):
    """The requested path is unavailable in the current noncanonical owner."""


def _serialize_continuity_entry(entry: Any) -> dict[str, Any]:
    entry.verify_issued()
    return {
        "entry_kind": entry.entry_kind,
        "executive_epoch_id": entry.executive_epoch_id,
        "document": _lean_reconstruction_value(entry.record.document),
        "evidence_id": entry.evidence_id,
        "evidence_revision": entry.evidence_revision,
        "is_current_head": entry.is_current_head,
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }


class MissionInterface:
    """Thin facade over one existing proof-neutral Mission workspace."""

    def __init__(
        self,
        *,
        store: WorkspaceStore,
        cas: EvidenceCAS,
        expected_mission_id: str,
        _clock: _Clock | None = None,
    ) -> None:
        if type(store) is not WorkspaceStore or type(cas) is not EvidenceCAS:
            raise TypeError("MissionInterface requires exact WorkspaceStore and EvidenceCAS")
        if cas.root != store.paths.root:
            raise MissionInterfaceError(
                "mission_interface_workspace_mismatch",
                "Evidence CAS belongs to another workspace root.",
            )
        if not isinstance(expected_mission_id, str) or not expected_mission_id.strip():
            raise MissionInterfaceError(
                "mission_interface_identity_invalid",
                "expected_mission_id must be non-empty.",
            )
        self._store = store
        self._cas = cas
        self._mission_id = expected_mission_id
        self._clock = _host_utc_now if _clock is None else _clock
        if not callable(self._clock):
            raise TypeError("MissionInterface clock dependency must be callable")
        self._require_mission()

    @classmethod
    def open(
        cls,
        workspace_root: str | Path,
        expected_project_id: str,
        expected_mission_id: str,
    ) -> "MissionInterface":
        paths = WorkspacePaths.from_root(workspace_root)
        store = WorkspaceStore.open(
            paths,
            expected_project_id=expected_project_id,
        )
        return cls(
            store=store,
            cas=EvidenceCAS(store.paths),
            expected_mission_id=expected_mission_id,
        )

    @classmethod
    def initialize_from_owner(
        cls,
        workspace_root: str | Path,
        *,
        project_id: str,
        mission_id: str,
        canonical_snapshot: CanonicalStateSnapshot,
        mission_bundle: MissionBundle,
        authority_source_ref: str,
        owner_command_id: str,
    ) -> "MissionInterface":
        """Create one real, proof-neutral Mission workspace from exact owner input.

        The caller supplies all Mission meaning.  This seam only validates the
        exact live authority, reserves one absent local root, establishes the
        sole Store writer under the current OS principal, and persists that
        exact bundle.  It performs no provider, canonical, or public effect.
        """

        if type(canonical_snapshot) is not CanonicalStateSnapshot:
            raise TypeError(
                "owner initialization requires an exact CanonicalStateSnapshot"
            )
        canonical_snapshot.verify_issued()
        if type(mission_bundle) is not MissionBundle:
            raise TypeError("owner initialization requires an exact MissionBundle")
        validated = validate_mission_bundle(deep_thaw(mission_bundle.document))
        if (
            not validated.ok
            or validated.value is None
            or validated.value.digest_sha256 != mission_bundle.digest_sha256
        ):
            raise MissionInterfaceError(
                "mission_interface_seed_invalid",
                "Caller-supplied owner Mission is not one exact validated MissionBundle.",
            )
        project_id = _require_text(project_id, "project_id")
        mission_id = _require_text(mission_id, "mission_id")
        authority_source_ref = _require_text(
            authority_source_ref,
            "authority_source_ref",
        )
        owner_command_id = _require_text(owner_command_id, "owner_command_id")
        missions = [
            item
            for item in mission_bundle.document["missions"]
            if item["mission_id"] == mission_id
        ]
        if (
            mission_bundle.document["project_id"] != project_id
            or len(missions) != 1
            or missions[0]["lifecycle"] != "active"
            or not missions[0]["effective"]
            or not missions[0]["autonomous"]
        ):
            raise MissionInterfaceError(
                "mission_interface_seed_invalid",
                "Caller-supplied owner Mission does not contain the exact active, "
                "effective, autonomous project/Mission identity.",
            )
        if (
            mission_bundle.document["candidates"]
            or mission_bundle.document["contexts"]
            or mission_bundle.document["sessions"]
            or mission_bundle.document["reservations"]
        ):
            raise MissionInterfaceError(
                "mission_interface_seed_invalid",
                "Owner Mission genesis must use the existing empty-topology bootstrap boundary.",
            )
        _owner_genesis_authorization_runtime(
            mission_bundle.document,
            mission_id=mission_id,
            authority_source_ref=authority_source_ref,
            evaluated_at=_host_utc_now(),
        )
        attestation = attest_current_principal()
        owner_binding = stable_principal_owner_binding(attestation)

        paths = WorkspacePaths.from_root(workspace_root)
        if paths.root.exists() or paths.root.is_symlink() or paths.database.exists():
            raise MissionInterfaceError(
                "mission_interface_workspace_collision",
                "Owner Mission genesis requires one absent workspace root.",
            )
        paths.revalidate_physical()
        try:
            paths.root.mkdir(parents=True, exist_ok=False)
        except FileExistsError as exc:
            raise MissionInterfaceError(
                "mission_interface_workspace_collision",
                "Owner Mission workspace root collided during genesis.",
            ) from exc
        paths = WorkspacePaths.from_root(paths.root)
        store = WorkspaceStore.initialize_mission_runtime(
            paths,
            project_id=project_id,
            canonical_snapshot=canonical_snapshot,
            actor=_OWNER_BOOTSTRAP_ACTOR,
        )
        metadata = store.read_metadata()
        lease = store.claim_writer(
            owner=owner_binding,
            creation_basis=f"owner-authorized-rh-mission-genesis:{owner_command_id}",
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        metadata = store.read_metadata()
        store.persist_mission_runtime_bundle(
            mission_bundle,
            lease=lease,
            command_id=owner_command_id,
            actor=_OWNER_BOOTSTRAP_ACTOR,
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        return cls(
            store=store,
            cas=EvidenceCAS(store.paths),
            expected_mission_id=mission_id,
        )

    @property
    def workspace_root(self) -> Path:
        return self._store.paths.root

    @property
    def project_id(self) -> str:
        return self._store.project_id

    @property
    def mission_id(self) -> str:
        return self._mission_id

    @staticmethod
    def capabilities() -> Mapping[str, Any]:
        semantic = deep_thaw(project_operation_capabilities())
        return {
            "stability": MISSION_INTERFACE_STABILITY,
            **semantic,
            "codex_process_liveness": "owned_by_mission_host",
            "owner_operations": {
                "mission_projection": {"available": True, "effect": "read_only"},
                "status": {"available": True, "effect": "read_only"},
                "current_epoch": {"available": True, "effect": "read_only"},
                "read_evidence": {"available": True, "effect": "read_only"},
                "initialize_from_owner": {
                    "available": True,
                    "effect": "owner_authorized_noncanonical_genesis",
                },
                "open_executive_epoch_from_owner": {
                    "available": True,
                    "effect": "noncanonical_mission_state",
                },
                "reconstruct": {
                    "available": True,
                    "effect": "read_only",
                    "limitation": "durable holds remain exact unversioned state, not checkpoint references",
                },
                "capture_native_material_observation": {
                    "available": True,
                    "effect": "noncanonical_evidence_custody",
                },
                "terminate_goal_from_owner": {
                    "available": True,
                    "effect": "goal_local_containment_observation",
                },
                "record_failed_executive_epoch_from_owner": {
                    "available": True,
                    "effect": "goal_local_continuity",
                },
                "fence_mission_from_owner": {
                    "available": True,
                    "effect": "fence_first_mission_stop_and_writer_revocation",
                },
            },
            "missing_owner_primitives": [],
        }

    @staticmethod
    def semantic_preview_schema() -> Mapping[str, Any]:
        """Return the closed no-effect dry-run projection owned by this facade."""

        return {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "schema_version",
                "status",
                "operation",
                "would_effect",
                "canonical_effect",
                "public_effect",
                "provider_effect",
            ],
            "properties": {
                "schema_version": {"const": MISSION_SEMANTIC_PREVIEW_SCHEMA_VERSION},
                "status": {"const": "validated"},
                "operation": {
                    "enum": [
                        operation
                        for operation, item in project_operation_capabilities()[
                            "operations"
                        ].items()
                        if item["preview_method"] is not None
                    ]
                },
                "would_effect": {"type": "string", "minLength": 1},
                "canonical_effect": {"const": "none"},
                "public_effect": {"const": "none"},
                "provider_effect": {"const": "none"},
            },
        }

    def _writer_lease(self) -> Any:
        return self._store.reissue_writer_lease(attest_current_principal())

    def _executive_context_source(self, authority: Any) -> Any:
        """Issue the owner-derived native Context source for semantic console reads."""

        loaded = load_canonical_snapshot(_REPO_ROOT)
        canonical = _require_operation_value(loaded, "executive_context_source")
        snapshot = self._snapshot()
        if (
            canonical.authority_vector.canonical_state_sha256
            != snapshot.canonical_state_sha256
        ):
            raise StaleCommandError(
                "Repository canonical snapshot differs from the Mission workspace"
            )
        projections = _require_operation_value(
            project_autonomous_context(canonical),
            "executive_context_source",
        )
        return issue_executive_context_source(
            self._store,
            snapshot=snapshot,
            canonical_snapshot=canonical,
            projections=projections,
            semantic_contract=semantic_output_contract(
                _REPO_ROOT, "research_synthesis_outcome"
            ),
            authority=authority,
        )

    def _snapshot(self) -> Any:
        snapshot = self._store.read_mission_runtime_snapshot()
        snapshot.verify_issued()
        return snapshot

    def _require_mission(self, snapshot: Any | None = None) -> Mapping[str, Any]:
        selected = self._snapshot() if snapshot is None else snapshot
        matches = [
            item
            for item in selected.mission_bundle.document["missions"]
            if item["mission_id"] == self._mission_id
        ]
        if len(matches) != 1:
            raise MissionInterfaceError(
                "mission_interface_identity_mismatch",
                "Expected Mission is absent or ambiguous in the workspace.",
            )
        return matches[0]

    def _latest_continuity(self) -> Any | None:
        try:
            return read_continuity_entry(
                self._store,
                cas=self._cas,
                mission_id=self._mission_id,
            )
        except WorkspaceIntegrityError as exc:
            if str(exc) == "Evidence head is absent":
                return None
            raise

    def _current_epoch_authority(self) -> Any | None:
        snapshot = self._snapshot()
        mission = self._require_mission(snapshot)
        if mission["lifecycle"] != "active" or not mission["effective"]:
            return None
        latest = self._latest_continuity()
        if latest is None or latest.entry_kind != "executive_epoch":
            return None
        if latest.record.document["opening_disposition"] == "stop":
            return None
        return read_current_executive_epoch_authority(
            self._store,
            cas=self._cas,
            mission_id=self._mission_id,
        )

    def _expected_state_binding(self) -> Mapping[str, Any]:
        before = self._snapshot()
        authority = self._current_epoch_authority()
        snapshot = self._snapshot()
        if (
            before.project_commit != snapshot.project_commit
            or before.root_digest != snapshot.root_digest
            or before.canonical_authority_digest
            != snapshot.canonical_authority_digest
        ):
            raise StaleCommandError(
                "Mission interface state changed while constructing expected_state"
            )
        return {
            "project_commit": snapshot.project_commit,
            "root_digest": snapshot.root_digest,
            "canonical_authority_digest": snapshot.canonical_authority_digest,
            "executive_epoch_id": (
                authority.executive_epoch_id if authority is not None else None
            ),
            "executive_epoch_authority_sha256": (
                authority.authority_sha256 if authority is not None else None
            ),
        }

    def expected_state(self) -> Mapping[str, Any]:
        """Return only useful outward state; atomic digests remain internal."""

        binding = self._expected_state_binding()
        return {
            "project_commit": binding["project_commit"],
            "executive_epoch_id": binding["executive_epoch_id"],
        }

    def mission_projection(self) -> Mapping[str, Any]:
        snapshot = self._snapshot()
        mission = self._require_mission(snapshot)
        authorizations = [
            item
            for item in snapshot.mission_bundle.document["authorizations"]
            if item["authorization_id"] == mission["authorization_id"]
        ]
        if len(authorizations) != 1:
            raise WorkspaceIntegrityError("Mission authorization is absent or ambiguous")
        strategy_ids = set(mission["strategy_ids"])
        strategies = [
            deep_thaw(item)
            for item in snapshot.mission_bundle.document["strategies"]
            if item["strategy_id"] in strategy_ids
        ]
        branch_ids = {item["branch_id"] for item in strategies}
        branches = [
            deep_thaw(item)
            for item in snapshot.mission_bundle.document["branches"]
            if item["branch_id"] in branch_ids
        ]
        epoch = self.current_epoch()
        epoch_entry = epoch.get("entry") if epoch else None
        epoch_document = (
            epoch_entry.get("document") if isinstance(epoch_entry, Mapping) else None
        )
        state_binding = self._expected_state_binding()
        if (
            state_binding["project_commit"] != snapshot.project_commit
            or state_binding["root_digest"] != snapshot.root_digest
            or state_binding["canonical_authority_digest"]
            != snapshot.canonical_authority_digest
        ):
            raise StaleCommandError(
                "Mission state changed while constructing its projection"
            )
        return {
            "schema_version": "mathematical_research.mission_projection.v1",
            "stability": MISSION_INTERFACE_STABILITY,
            "project_id": snapshot.project_id,
            "mission": _lean_reconstruction_value(mission),
            "authorization": _lean_reconstruction_value(authorizations[0]),
            "branches": _lean_reconstruction_value(branches),
            "strategies": _lean_reconstruction_value(strategies),
            "current_epoch_objective": (
                epoch_document.get("objective") if epoch_document else None
            ),
            "current_epoch_non_goals": (
                epoch_document.get("non_goals") if epoch_document else None
            ),
            "expected_state": {
                "project_commit": state_binding["project_commit"],
                "executive_epoch_id": state_binding["executive_epoch_id"],
            },
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }

    def current_epoch(self) -> Mapping[str, Any]:
        mission = self._require_mission()
        if mission["lifecycle"] != "active" or not mission["effective"]:
            return {
                "state": "mission_fenced",
                "entry": (
                    _serialize_continuity_entry(self._latest_continuity())
                    if self._latest_continuity() is not None
                    else None
                ),
                "canonical_effect": "none",
            }
        latest = self._latest_continuity()
        if latest is None:
            return {
                "state": "not_opened",
                "entry": None,
                "canonical_effect": "none",
            }
        serialized = _serialize_continuity_entry(latest)
        if latest.entry_kind != "executive_epoch" or latest.record.document[
            "opening_disposition"
        ] == "stop":
            return {
                "state": "closed",
                "entry": serialized,
                "canonical_effect": "none",
            }
        read_current_executive_epoch_authority(
            self._store,
            cas=self._cas,
            mission_id=self._mission_id,
        )
        return {
            "state": "open",
            "entry": serialized,
            "canonical_effect": "none",
        }

    def status(self) -> Mapping[str, Any]:
        integrity = self._store.verify_integrity()
        snapshot = self._snapshot()
        if (
            integrity.current_project_commit != snapshot.project_commit
            or integrity.current_root_digest != snapshot.root_digest
            or integrity.current_writer_epoch != snapshot.current_writer_epoch
        ):
            raise StaleCommandError(
                "Mission state changed after integrity verification"
            )
        mission = self._require_mission(snapshot)
        projection = snapshot.research_control.projection.to_mapping()
        current_strategies = [
            deep_thaw(item)
            for item in snapshot.mission_bundle.document["strategies"]
            if item["mission_id"] == self._mission_id and item["is_current"]
        ]
        branch_ids = {item["branch_id"] for item in current_strategies}
        current_branches = [
            deep_thaw(item)
            for item in snapshot.mission_bundle.document["branches"]
            if item["branch_id"] in branch_ids
        ]
        epoch = self.current_epoch()
        state_binding = self._expected_state_binding()
        if (
            state_binding["project_commit"] != snapshot.project_commit
            or state_binding["root_digest"] != snapshot.root_digest
            or state_binding["canonical_authority_digest"]
            != snapshot.canonical_authority_digest
        ):
            raise StaleCommandError("Mission state changed while constructing status")
        return {
            "schema_version": "mathematical_research.mission_status.v1",
            "stability": MISSION_INTERFACE_STABILITY,
            "store_integrity": {"status": "verified", **asdict(integrity)},
            "mission": {
                "mission_id": mission["mission_id"],
                "revision": mission["revision"],
                "lifecycle": mission["lifecycle"],
                "effective": mission["effective"],
                "fence_reason": mission["fence_reason"],
            },
            "expected_state": {
                "project_commit": state_binding["project_commit"],
                "executive_epoch_id": state_binding["executive_epoch_id"],
            },
            "writer": {
                "current_epoch": snapshot.current_writer_epoch,
                "epoch_high_watermark": snapshot.writer_epoch_high_watermark,
            },
            "executive_epoch": epoch,
            "current_strategies": current_strategies,
            "current_branches": current_branches,
            "research_control": projection,
            "native_context_and_evidence_head_inventory": {
                "status": "owner_enumeration_unavailable"
            },
            "codex_process_liveness": "owned_by_mission_host",
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }

    def read_evidence(
        self,
        evidence_id: str,
        revision: int | None = None,
    ) -> Mapping[str, Any]:
        verified = self._store.read_verified_evidence_revision(
            cas=self._cas,
            evidence_id=evidence_id,
            revision=revision,
        )
        verified.verify_issued()
        return {
            "schema_version": "mathematical_research.verified_evidence_read.v1",
            "project_id": verified.project_id,
            "root_identity": verified.root_identity,
            "project_commit": verified.project_commit,
            "project_root_digest": verified.project_root_digest,
            "canonical_authority_digest": verified.canonical_authority_digest,
            "evidence": verified.evidence.to_payload(),
            "payload_digest": verified.payload_digest,
            "is_current_head": verified.is_current_head,
            "closure": (
                verified.closure.manifest.to_payload()
                if verified.closure is not None
                else None
            ),
            "blobs": [
                {
                    "role": role,
                    "sha256": digest,
                    "byte_length": len(raw),
                    "content_base64": base64.b64encode(raw).decode("ascii"),
                }
                for role, digest, raw in verified.blob_bytes
            ],
            "provenance": [deep_thaw(item) for item in verified.provenance],
            "independence_disclosures": [
                deep_thaw(item) for item in verified.independence_disclosures
            ],
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }

    @staticmethod
    def _readable_panorama_items(document: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        """Project readable current material with simple owner-issued IDs."""

        found: dict[str, Mapping[str, Any]] = {}

        def visit(value: Any) -> None:
            if isinstance(value, Mapping):
                handle = value.get("handle")
                if isinstance(handle, str) and handle not in found:
                    reference = deep_thaw(parse_native_context_handle(handle))
                    record_id = MissionInterface._record_id(
                        str(reference["kind"]), str(reference["identity"])
                    )
                    content = value.get("record", value)
                    identity = value.get(
                        "identity", value.get("observation_id", reference["identity"])
                    )
                    found[record_id] = {
                        "id": record_id,
                        "kind": str(value.get("kind", "research_material")),
                        "title": str(identity),
                        "readable_content": _readable_content(content),
                        "completeness": "structured_view",
                    }
                for item in value.values():
                    visit(item)
            elif isinstance(value, (list, tuple)):
                for item in value:
                    visit(item)

        visit(document.get("sections", {}))
        return [found[key] for key in sorted(found)]

    def _semantic_authority_and_source(self) -> tuple[Any, Any]:
        authority = read_current_executive_epoch_authority(
            self._store,
            cas=self._cas,
            mission_id=self._mission_id,
        )
        return authority, self._executive_context_source(authority)

    @staticmethod
    def _record_id(kind: str, identity: str) -> str:
        return f"{_require_text(kind, 'record kind')}:{_require_text(identity, 'record identity')}"

    @staticmethod
    def _parse_record_id(value: Any) -> tuple[str, str]:
        text = _require_text(value, "record id")
        kind, separator, identity = text.partition(":")
        if not separator:
            raise ValueError("record id must have the form <kind>:<identity>")
        return (
            _require_text(kind, "record kind"),
            _require_text(identity, "record identity"),
        )

    @classmethod
    def _native_references_for_record_ids(
        cls,
        source: Any,
        values: list[Any],
    ) -> list[Mapping[str, Any]]:
        """Resolve simple outward ids only through the current owner catalog."""

        requested = [cls._parse_record_id(value) for value in values]
        catalog_result = issue_context_catalog(source)
        if not catalog_result.ok or catalog_result.value is None:
            failure = catalog_result.failure
            detail = failure.message if failure is not None else "unknown owner failure"
            raise WorkspaceIntegrityError(
                f"Current owner Context catalog is unavailable: {detail}"
            )

        matches: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
        for entry in catalog_result.value.document["entries"]:
            reference = deep_thaw(entry["reference"])
            key = (str(reference["kind"]), str(reference["identity"]))
            matches.setdefault(key, []).append(reference)

        resolved: list[Mapping[str, Any]] = []
        for kind, identity in requested:
            candidates = matches.get((kind, identity), [])
            if not candidates:
                raise ValueError(
                    f"record id {kind}:{identity} is absent or stale in the current owner Context catalog"
                )
            if len(candidates) != 1:
                raise ValueError(
                    f"record id {kind}:{identity} is ambiguous in the current owner Context catalog"
                )
            resolved.append(candidates[0])
        return resolved

    def _reference_for_record_id(self, value: Any) -> Mapping[str, Any]:
        kind, identity = self._parse_record_id(value)
        return deep_thaw(
            prepare_checkpoint_reference(
                self._store,
                cas=self._cas,
                mission_id=self._mission_id,
                kind=kind,
                identity=identity,
            )
        )

    def preview_semantic_operation(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        parsed = deep_thaw(validate_semantic_request(request))
        operation = str(parsed["operation"])
        capability = project_operation_capabilities()["operations"][operation]
        if capability["preview_method"] is None:
            raise MissionInterfaceError(
                "mission_operation_not_allowed",
                f"Read-only operation {operation} has no separate dry-run.",
            )
        return {
            "schema_version": MISSION_SEMANTIC_PREVIEW_SCHEMA_VERSION,
            "status": "validated",
            "operation": operation,
            "would_effect": capability["effect_class"],
            "canonical_effect": "none",
            "public_effect": "none",
            "provider_effect": "none",
        }

    def execute_semantic_operation(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        """Execute one canonical executive judgment with mechanics owner-derived."""

        try:
            parsed = deep_thaw(validate_semantic_request(request))
        except MissionOperationContractError as exc:
            operation = request.get("operation") if isinstance(request, Mapping) else None
            if operation not in project_operation_capabilities()["operations"]:
                raise MissionInterfaceError(exc.code, exc.message) from exc
            return _semantic_result(
                str(operation), error_code=exc.code, error_message=exc.message
            )
        operation = str(parsed["operation"])
        semantic_input = parsed["input"]
        try:
            mission = self._require_mission()
            if mission["lifecycle"] != "active" or mission["effective"] is not True:
                raise MissionInterfaceError(
                    "mission_interface_mission_fenced",
                    "Mission is fenced or no longer effective.",
                )
            if self._current_epoch_authority() is None:
                raise MissionInterfaceError(
                    "executive_epoch_unavailable",
                    "No current Executive Epoch authorizes semantic work.",
                )
            if operation == INTERPRET_MATERIAL:
                # Interpretation reads exact Capture owners directly.  Building the
                # legacy catalog here would incorrectly require an already-committed
                # successor Evidence head to have a legacy own-root closure on replay.
                authority = read_current_executive_epoch_authority(
                    self._store,
                    cas=self._cas,
                    mission_id=self._mission_id,
                )
                source = None
            else:
                authority, source = self._semantic_authority_and_source()
            if operation == ORIENT:
                panorama = _require_operation_value(
                    issue_native_context_panorama(source), operation
                )
                items = self._readable_panorama_items(panorama.document)
                if not items:
                    raise WorkspaceIntegrityError(
                        "Owner panorama contains no handled current material"
                    )
                routes = panorama.document["retrieval_routes"]
                uncertainty = [
                    f"{item['record_family']}: {item['available_count']} available; retrieve only as relevant."
                    for item in panorama.document["families"]
                    if int(item["available_count"]) > 0
                ]
                return _semantic_result(
                    operation,
                    result={
                        "panorama": items,
                        "retrieval_routes": [
                            f"{key}: {routes[key]}" for key in sorted(routes)
                        ],
                        "material_uncertainties": uncertainty,
                    },
                )
            if operation == RETRIEVE:
                purpose = str(semantic_input["purpose"])
                if semantic_input["mode"] == "search":
                    searched = _require_operation_value(
                        search_native_context(source, query=semantic_input["query"]),
                        operation,
                    )
                    items = [
                        {
                            "id": self._record_id(
                                str(parse_native_context_handle(item["handle"])["kind"]),
                                str(parse_native_context_handle(item["handle"])["identity"]),
                            ),
                            "kind": item["capsule"]["kind"],
                            "title": item["capsule"]["identity"],
                            "readable_content": _readable_content(item["capsule"]),
                            "completeness": "structured_view",
                        }
                        for item in searched["matches"]
                    ]
                else:
                    references = self._native_references_for_record_ids(
                        source, list(semantic_input["ids"])
                    )
                    retrieved = _require_operation_value(
                        retrieve_native_context(
                            source,
                            references=[
                                render_native_context_handle(reference)
                                for reference in references
                            ],
                        ),
                        operation,
                    )
                    items = [
                        {
                            "id": self._record_id(
                                str(item["reference"]["kind"]),
                                str(item["reference"]["identity"]),
                            ),
                            "kind": item["reference"]["kind"],
                            "title": item["reference"]["identity"],
                            "readable_content": _readable_content(
                                item["canonical_utf8"]
                            ),
                            "completeness": "complete",
                        }
                        for item in retrieved.document["items"]
                    ]
                return _semantic_result(
                    operation, result={"purpose": purpose, "items": items}
                )
            if operation == RECORD_CONTEXT:
                material = list(semantic_input.get("material", ()))
                dependencies = list(semantic_input.get("dependencies", ()))
                record_ids = [item["id"] for item in material] + [
                    item["id"] for item in dependencies
                ]
                resolved = (
                    self._native_references_for_record_ids(source, record_ids)
                    if record_ids
                    else []
                )
                material_references = resolved[: len(material)]
                dependency_references = resolved[len(material) :]
                context_kind, context_id = self._parse_record_id(
                    semantic_input["context_id"]
                )
                if context_kind != "context":
                    raise ValueError("context_id must identify a Context owner")

                reference_inputs = list(
                    zip(
                        material + dependencies,
                        material_references + dependency_references,
                    )
                )
                owner_sources_by_reference: dict[bytes, Mapping[str, Any]] = {}
                for item, reference in reference_inputs:
                    key = canonical_json_bytes(reference)
                    owner_sources_by_reference.setdefault(
                        key,
                        {
                            "reference": reference,
                            "retrieval": str(item["id"]),
                            "provenance": "current owner Context catalog",
                        },
                    )

                try:
                    prior = read_context_revision(
                        self._store, context_id=context_id
                    )
                except StaleCommandError:
                    expected_revision = None
                    expected_digest = None
                else:
                    expected_revision = prior.revision
                    expected_digest = prior.payload_digest

                independence = semantic_input.get("independence")
                if independence is None:
                    independence = {
                        "treatment": (
                            "ordinary integrated executive judgment; no special "
                            "independence treatment claimed"
                        )
                    }
                context = issue_context_revision(
                    self._store,
                    cas=self._cas,
                    authority=authority,
                    context_id=context_id,
                    purpose=semantic_input["subject"],
                    question=semantic_input["question"],
                    indispensable_ground=[
                        {"reference": reference, "why": item["why"]}
                        for item, reference in zip(
                            material, material_references
                        )
                    ],
                    owner_source_references=list(
                        owner_sources_by_reference.values()
                    ),
                    known_omissions=semantic_input.get("known_omissions", ()),
                    restricted_uses=semantic_input.get("restricted_uses", ()),
                    independence_treatment=independence,
                    restrictions=semantic_input.get("restrictions", ()),
                    invalidation_conditions=[
                        {
                            "reference": reference,
                            "condition": (
                                "Change that matters: "
                                + str(item["change_that_matters"])
                                + " Dependent judgment: "
                                + str(item["dependent_judgment"])
                            ),
                        }
                        for item, reference in zip(
                            dependencies, dependency_references
                        )
                    ],
                )
                commit_context_revision(
                    self._store,
                    authority=authority,
                    record=context,
                    lease=self._writer_lease(),
                    actor=_ACTOR,
                    expected_head_revision=expected_revision,
                    expected_head_payload_digest=expected_digest,
                    command_id="semantic-context:"
                    + hashlib.sha256(
                        canonical_json_bytes(
                            {
                                "request": parsed,
                                "expected_head_revision": expected_revision,
                                "expected_head_payload_digest": expected_digest,
                            }
                        )
                    ).hexdigest(),
                )
                persisted = read_context_revision(
                    self._store, context_id=context_id
                )
                return _semantic_result(
                    operation,
                    result={
                        "record_id": self._record_id("context", context_id),
                        "revision": persisted.revision,
                        "semantic_summary": str(semantic_input["subject"]),
                    },
                )
            if operation == RECORD_STRATEGY:
                return self._execute_semantic_strategy(parsed, authority)
            if operation == INTERPRET_MATERIAL:
                return self._execute_semantic_interpretation(parsed, authority)
            if operation == CHECKPOINT:
                return self._execute_semantic_checkpoint(parsed, authority)
            raise MissionInterfaceError(
                "mission_operation_not_allowed", f"Unsupported operation {operation}."
            )
        except (MissionOperationContractError, MissionInterfaceError, StaleCommandError,
                WorkspaceIntegrityError, KeyError, TypeError, ValueError) as exc:
            code = _semantic_owner_failure_code(operation, exc)
            return _semantic_result(
                operation,
                error_code=code,
                error_message=str(exc) or type(exc).__name__,
                unavailable=code == "mission_operation_unavailable",
            )

    def _execute_semantic_strategy(
        self, parsed: Mapping[str, Any], authority: Any
    ) -> Mapping[str, Any]:
        semantic_input = parsed["input"]
        snapshot = self._snapshot()
        strategies = [
            item
            for item in snapshot.mission_bundle.document["strategies"]
            if item["mission_id"] == self._mission_id and item["is_current"] is True
        ]
        if len(strategies) != 1:
            raise WorkspaceIntegrityError("current Mission Strategy is absent or ambiguous")
        strategy = strategies[0]
        branches = [
            item
            for item in snapshot.mission_bundle.document["branches"]
            if item["branch_id"] == strategy["branch_id"]
            and item["revision"] == strategy["branch_revision"]
            and item["current_strategy_id"] == strategy["strategy_id"]
        ]
        if len(branches) != 1:
            raise StaleCommandError("current Strategy Branch is stale or absent")

        selected_evidence = list(semantic_input.get("selected_evidence", ()))
        if selected_evidence:
            for record_id in selected_evidence:
                reference = self._reference_for_record_id(record_id)
                if reference["kind"] != "evidence":
                    raise ValueError("selected_evidence must identify captured Evidence")
                self._store.read_verified_evidence_revision(
                    cas=self._cas,
                    evidence_id=reference["identity"],
                    revision=int(reference["revision"]),
                )

        prior_capsule = deep_thaw(strategy["decision_capsule"])
        selected = deep_thaw(prior_capsule["selected_ready_unit"])
        if selected is not None:
            selected["question"] = semantic_input["next_action"]
            selected["output_contract_sha256"] = semantic_output_contract(
                _REPO_ROOT, "research_synthesis_outcome"
            ).schema_sha256
        decision_capsule = {
            "decision_class": prior_capsule["decision_class"],
            "attention_transition": prior_capsule["attention_transition"],
            "selected_action": semantic_input["decision"],
            "selected_ready_unit": selected,
            "exact_no_unit_reason": (
                semantic_input["next_action"] if selected is None else None
            ),
            "concise_rationale": semantic_input["rationale"],
            "evidence_basis": selected_evidence,
            "eligibility_frontier": prior_capsule["eligibility_frontier"],
            "successor_mapping": prior_capsule["successor_mapping"],
        }

        if deep_thaw(strategy["decision_capsule"]) == decision_capsule:
            return _semantic_result(
                RECORD_STRATEGY,
                result={
                    "record_id": self._record_id(
                        "strategy", str(strategy["strategy_id"])
                    ),
                    "revision": int(strategy["revision"]),
                    "semantic_summary": str(semantic_input["decision"]),
                },
            )

        decision = issue_executive_strategy_decision(
            self._store,
            cas=self._cas,
            authority=authority,
            target_strategy_id=strategy["strategy_id"],
            expected_strategy_revision=int(strategy["revision"]),
            expected_branch_revision=int(branches[0]["revision"]),
            attention_state=strategy["attention_state"],
            decision_capsule=decision_capsule,
            issued_at=self._clock().astimezone(timezone.utc).isoformat().replace(
                "+00:00", "Z"
            ),
        )
        revised = _require_operation_value(
            apply_executive_strategy_decision(snapshot.mission_bundle, decision),
            RECORD_STRATEGY,
        )
        certificate = _require_operation_value(
            issue_mission_state_transition(
                snapshot.mission_bundle,
                revised,
                transition_kind=MissionTransitionKind.REVISE_STRATEGY,
                parameters=executive_strategy_transition_parameters(decision),
                executive_strategy_decision=decision,
            ),
            RECORD_STRATEGY,
        )
        self._store.apply_mission_state_transition(
            certificate,
            snapshot=snapshot,
            lease=self._writer_lease(),
            command_id="semantic-strategy:"
            + hashlib.sha256(canonical_json_bytes(parsed)).hexdigest(),
            actor=_ACTOR,
        )
        current = [
            item
            for item in revised.document["strategies"]
            if item["strategy_id"] == strategy["strategy_id"]
            and item["is_current"] is True
        ]
        if len(current) != 1:
            raise WorkspaceIntegrityError("revised Strategy head is absent or ambiguous")
        record = current[0]
        return _semantic_result(
            RECORD_STRATEGY,
            result={
                "record_id": self._record_id(
                    "strategy", str(record["strategy_id"])
                ),
                "revision": int(record["revision"]),
                "semantic_summary": str(semantic_input["decision"]),
            },
        )
    def _execute_semantic_interpretation(
        self, parsed: Mapping[str, Any], authority: Any
    ) -> Mapping[str, Any]:
        semantic_input = parsed["input"]
        evidence_kind, evidence_id = self._parse_record_id(
            semantic_input["evidence_id"]
        )
        if evidence_kind != "evidence":
            raise ValueError("evidence_id must identify an Evidence owner")

        sources: list[CaptureScope] = []
        for source_input in semantic_input["capture_scopes"]:
            capture_kind, capture_id = self._parse_record_id(
                source_input["captured_material_id"]
            )
            if capture_kind != "capture":
                raise ValueError(
                    "captured_material_id must identify an immutable raw Capture"
                )
            capture = read_raw_capture(self._store, capture_id=capture_id)
            if capture.mission_id != self._mission_id:
                raise ValueError("captured material belongs to another Mission")
            artifact_ordinal = int(source_input["artifact_ordinal"])
            if artifact_ordinal >= len(capture.artifacts):
                raise ValueError("captured artifact ordinal is absent")
            sources.append(
                CaptureScope(
                    capture_id=capture_id,
                    artifact_ordinal=artifact_ordinal,
                    exact_scope=source_input["exact_scope"],
                )
            )

        try:
            prior = read_evidence_meaning(
                self._store, evidence_id=evidence_id
            )
        except StaleCommandError:
            expected_revision = None
            expected_digest = None
        else:
            expected_revision = prior.revision
            expected_digest = prior.payload_digest

        non_inferences = (
            "Do not infer beyond the stated interpretation, strength, and limitations.",
        )
        semantic_role = {
            "source": "source",
            "objection": "objection",
            "exact_counterexample": "counterexample",
        }.get(str(semantic_input["strength"]), "result")
        record = prepare_evidence_meaning(
            self._store,
            cas=self._cas,
            authority=authority,
            evidence_id=evidence_id,
            statement=semantic_input["interpretation"],
            exact_scope=semantic_input["scope"],
            strength=semantic_input["strength"],
            semantic_role=semantic_role,
            authority_basis=(
                "current executive interpretation of exact preserved capture scopes"
            ),
            sources=sources,
            non_inferences=non_inferences,
            limitations=semantic_input["limitations"],
            decision_consequence=semantic_input["significance"],
            expected_head_revision=expected_revision,
            expected_head_payload_digest=expected_digest,
        )
        commit_evidence_meaning(
            self._store,
            record=record,
            lease=self._writer_lease(),
            actor=_ACTOR,
        )
        persisted = read_evidence_meaning(
            self._store, evidence_id=evidence_id
        )
        row = {
            "record_id": self._record_id("evidence", persisted.evidence_id),
            "revision": persisted.revision,
            "semantic_summary": str(semantic_input["significance"]),
        }
        return _semantic_result(
            INTERPRET_MATERIAL,
            result={
                "records": [row],
                "semantic_summary": str(semantic_input["significance"]),
            },
        )
    def _execute_semantic_checkpoint(
        self, parsed: Mapping[str, Any], authority: Any
    ) -> Mapping[str, Any]:
        semantic_input = parsed["input"]
        snapshot = self._snapshot()
        mission = self._require_mission(snapshot)
        strategies = [
            item
            for item in snapshot.mission_bundle.document["strategies"]
            if item["mission_id"] == self._mission_id and item["is_current"] is True
        ]
        if len(strategies) != 1:
            raise WorkspaceIntegrityError("current Mission Strategy is absent or ambiguous")
        strategy = strategies[0]
        strategy_reference = prepare_checkpoint_reference(
            self._store,
            cas=self._cas,
            mission_id=self._mission_id,
            kind="strategy",
            identity=strategy["strategy_id"],
            revision=int(strategy["revision"]),
        )
        branches = [
            item
            for item in snapshot.mission_bundle.document["branches"]
            if item["branch_id"] == strategy["branch_id"]
            and item["revision"] == strategy["branch_revision"]
        ]
        if len(branches) != 1:
            raise WorkspaceIntegrityError("current Mission Branch is absent or ambiguous")

        strongest = []
        for record_id in semantic_input.get("selected_evidence", ()):
            reference = self._reference_for_record_id(record_id)
            if reference["kind"] != "evidence":
                raise ValueError("selected_evidence must identify Evidence")
            strongest.append(
                {
                    "reference": reference,
                    "significance": "Selected by the Executive as checkpoint evidence.",
                }
            )

        checkpoint = prepare_continuation_checkpoint(
            self._store,
            cas=self._cas,
            authority=authority,
            strategy={
                "reference": strategy_reference,
                "rationale": semantic_input["strategy"],
            },
            rejected_alternatives=(),
            branches=tuple(
                {
                    "reference": prepare_checkpoint_reference(
                        self._store,
                        cas=self._cas,
                        mission_id=self._mission_id,
                        kind="branch",
                        identity=branch["branch_id"],
                        revision=int(branch["revision"]),
                    ),
                    "posture": str(branch["lifecycle"]),
                    "rationale": "Current Strategy branch.",
                }
                for branch in branches
            ),
            strongest_evidence=tuple(strongest),
            objections=(),
            failed_mechanisms=(),
            proof_obligations=tuple(
                {"obligation": item, "status": "open", "reference": None}
                for item in semantic_input["open_questions"]
            ),
            candidates_and_holds=(),
            context_and_provenance=(),
            resource_posture={"executive_statement": "Within the active Executive Epoch limits."},
            stopping_conditions=tuple(
                authority.entry.record.document["stopping_conditions"]
            ),
            next_reassessment={"question": semantic_input["next_reassessment"]},
            unresolved_risks=(),
            invalidation_conditions=(
                "Reassess when the frontier, Strategy, or selected evidence materially changes.",
            ),
            terminal_fact={
                "status": "checkpointed",
                "disposition": semantic_input["disposition"],
                "frontier": semantic_input["frontier"],
                "mission_revision": mission["revision"],
            },
            authored_at=self._clock().astimezone(timezone.utc).isoformat().replace(
                "+00:00", "Z"
            ),
        )
        committed = commit_continuation_checkpoint(
            self._store,
            cas=self._cas,
            authority=authority,
            checkpoint=checkpoint,
            lease=self._writer_lease(),
            command_id="semantic-checkpoint:"
            + hashlib.sha256(canonical_json_bytes(parsed)).hexdigest(),
            actor=_ACTOR,
        )
        return _semantic_result(
            CHECKPOINT,
            result={
                "record_id": self._record_id(
                    "evidence", committed.entry.evidence_id
                ),
                "revision": committed.entry.evidence_revision,
                "semantic_summary": str(semantic_input["frontier"]),
            },
        )
    def reconstruct(self) -> Mapping[str, Any]:
        return _lean_reconstruction_value(
            deep_thaw(
                reconstruct_mission_frontier(
                    self._store,
                    cas=self._cas,
                    mission_id=self._mission_id,
                )
            )
        )

    def open_executive_epoch_from_owner(
        self, binding: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        """Open one host-bound epoch from one validated owner binding."""

        keys = {
            "role",
            "rootThreadId",
            "objective",
            "workspaceRoot",
            "openingDisposition",
        }
        if not isinstance(binding, Mapping) or set(binding) != keys:
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "open_executive_epoch owner binding has the wrong closed shape.",
            )
        role = _require_text(binding["role"], "role")
        if role not in {"predecessor", "fresh_successor"}:
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid", "role is not an executive role."
            )
        opening = _require_text(
            binding["openingDisposition"], "openingDisposition"
        )
        allowed_openings = (
            {"initial"}
            if role == "predecessor"
            else {"undecided"}
        )
        if opening not in allowed_openings:
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                (
                    "predecessor openingDisposition must be initial."
                    if role == "predecessor"
                    else (
                        "fresh_successor openingDisposition must be undecided."
                    )
                ),
            )
        expected_non_goals = (
            "No canonical RH claim, Admission, publication, or public effect.",
            "No provider, credential, authority, or destructive-effect expansion.",
            "No fixed choreography may substitute for semantic research value.",
        )
        expected_resource_limits = {
            "allowed_network_scopes": ("public_internet",),
            "allowed_filesystem_scopes": (
                _require_text(binding["workspaceRoot"], "workspaceRoot"),
            ),
            "allowed_effects": (
                "noncanonical_mission_state",
                "noncanonical_evidence",
            ),
        }
        expected_validation = (
            "Advance the mathematical frontier or identify the precise obstruction.",
            "Preserve readable child output used in the Executive judgment.",
            "Close with a concise, truthful frontier checkpoint.",
        )
        expected_stopping = (
            "Stop after a truthful checkpoint or a Goal-local failure terminal.",
        )
        epoch_id = (
            f"{self._mission_id}:{role}:"
            + hashlib.sha256(str(binding["rootThreadId"]).encode("utf-8")).hexdigest()[:16]
        )
        snapshot = self._snapshot()
        strategies = [
            item
            for item in snapshot.mission_bundle.document["strategies"]
            if item["mission_id"] == self._mission_id and item["is_current"] is True
        ]
        if len(strategies) != 1:
            raise WorkspaceIntegrityError("current Strategy is absent or ambiguous")
        current = self._latest_continuity()
        if (
            current is not None
            and current.entry_kind == "executive_epoch"
            and current.executive_epoch_id == epoch_id
        ):
            document = current.record.document
            if (
                document["goal_thread_id"] != binding["rootThreadId"]
                or document["objective"] != binding["objective"]
                or tuple(document["non_goals"]) != expected_non_goals
                or deep_thaw(document["resource_limits"])
                != deep_thaw(expected_resource_limits)
                or tuple(document["validation_criteria"]) != expected_validation
                or tuple(document["stopping_conditions"]) != expected_stopping
                or document["opening_disposition"] != opening
            ):
                raise StaleCommandError(
                    "host epoch-open replay differs from the durable Executive Epoch"
                )
            return {
                "executive_epoch_id": epoch_id,
                "opening_disposition": opening,
                "replayed": True,
                "canonical_effect": "none",
            }
        if (role == "predecessor") != (current is None):
            raise StaleCommandError("executive role does not match current continuity state")
        record = prepare_executive_epoch_record(
            self._store,
            cas=self._cas,
            mission_id=self._mission_id,
            executive_epoch_id=epoch_id,
            objective=_require_text(binding["objective"], "objective"),
            non_goals=expected_non_goals,
            resource_limits=expected_resource_limits,
            validation_criteria=expected_validation,
            stopping_conditions=expected_stopping,
            goal_thread_id=_require_text(binding["rootThreadId"], "rootThreadId"),
            opening_disposition=opening,
            strategy_id=strategies[0]["strategy_id"],
            opened_at=self._clock().astimezone(timezone.utc).isoformat().replace(
                "+00:00", "Z"
            ),
        )
        commit_executive_epoch(
            self._store,
            cas=self._cas,
            record=record,
            lease=self._writer_lease(),
            command_id="host-open-epoch:" + record.digest_sha256,
            actor=_ACTOR,
        )
        return {
            "executive_epoch_id": epoch_id,
            "opening_disposition": opening,
            "replayed": False,
            "canonical_effect": "none",
        }

    def _executive_epoch_id_for_root_thread(self, root_thread_id: str) -> str:
        """Resolve exact historical production provenance without current authority."""

        head = read_continuity_entry(
            self._store,
            cas=self._cas,
            mission_id=self._mission_id,
        )
        matching_epoch_ids: set[str] = set()
        for revision in range(1, head.evidence_revision + 1):
            entry = read_continuity_entry(
                self._store,
                cas=self._cas,
                mission_id=self._mission_id,
                revision=revision,
            )
            if (
                entry.entry_kind == "executive_epoch"
                and entry.record.document["goal_thread_id"] == root_thread_id
            ):
                matching_epoch_ids.add(entry.executive_epoch_id)
        if len(matching_epoch_ids) != 1:
            raise MissionInterfaceError(
                "mission_host_bridge_binding_mismatch",
                "native observation root has no unique historical Executive Epoch.",
            )
        return next(iter(matching_epoch_ids))

    def capture_native_material_observation(
        self, observation: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        """Durably preserve one readable child output."""

        keys = {
            "observationId",
            "materialKind",
            "content",
            "rootThreadId",
            "childThreadId",
        }
        if not isinstance(observation, Mapping) or set(observation) != keys:
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "native observation has the wrong input shape.",
            )
        root_thread_id = _require_text(observation["rootThreadId"], "rootThreadId")
        executive_epoch_id = self._executive_epoch_id_for_root_thread(
            root_thread_id
        )
        observation_id = _require_text(observation["observationId"], "observationId")
        material_kind = _require_text(observation["materialKind"], "materialKind")
        child_thread_id = _require_text(
            observation["childThreadId"], "childThreadId"
        )
        content = observation["content"]
        if not isinstance(content, str):
            raise TypeError("content must be text")
        record = prepare_raw_capture(
            self._store,
            mission_id=self._mission_id,
            executive_epoch_id=executive_epoch_id,
            capture_kind=material_kind,
            observation_id=observation_id,
            assignment_id=child_thread_id,
            provenance={
                "bridge": "native_host_observation",
                "observation_id": observation_id,
                "material_kind": material_kind,
                "root_thread_id": root_thread_id,
                "child_thread_id": child_thread_id,
            },
            artifacts=(
                RawCaptureArtifactInput(
                    role=f"native_{material_kind}",
                    logical_name=f"{observation_id}.{material_kind}.txt",
                    content_bytes=content.encode("utf-8"),
                    media_type="text/plain",
                    encoding="utf-8",
                ),
            ),
        )
        commit_raw_capture(
            self._store,
            cas=self._cas,
            record=record,
            lease=self._writer_lease(),
            actor=_ACTOR,
        )
        persisted = read_raw_capture(
            self._store, capture_id=record.capture_id
        )
        return {
            "material_id": self._record_id("capture", persisted.capture_id),
            "revision": 1,
            "custody_status": "store_cas_verified",
            "canonical_effect": "none",
        }

    def terminate_goal_from_owner(
        self, context: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        if (
            not isinstance(context, Mapping)
            or set(context) != {"threadId", "reason", "containmentScope"}
            or context["containmentScope"] != "goal_local"
        ):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "Goal termination requires a Goal-local failure context.",
            )
        return {
            "status": "goal_local_containment_observed",
            "thread_id": context["threadId"],
            "reason": context["reason"],
            "mission_fenced": False,
            "canonical_effect": "none",
        }

    def record_failed_executive_epoch_from_owner(
        self, context: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        authority = read_current_executive_epoch_authority(
            self._store, cas=self._cas, mission_id=self._mission_id
        )
        source = self._executive_context_source(authority)
        panorama = _require_operation_value(
            issue_native_context_panorama(source), "record_failed_executive_epoch"
        )
        references = []
        captures = panorama.document["sections"]["evidence_and_objections"][
            "current_native_captures"
        ]
        for item in captures:
            if item.get("executive_epoch_id") != authority.executive_epoch_id:
                continue
            references.append(
                resolve_native_context_handle_for_checkpoint(
                    self._store,
                    cas=self._cas,
                    mission_id=self._mission_id,
                    source=source,
                    handle=item["handle"],
                )
            )
        record = prepare_failed_executive_epoch_record(
            self._store,
            cas=self._cas,
            authority=authority,
            failure_stage="goal_runtime",
            failure_reason=_require_text(context["reason"], "reason"),
            committed_material_references=tuple(references),
            correction_eligible=context["reason"] not in {
                "shared_authority_loss",
                "unknown_effect",
                "mission_consistency_failure",
            },
            failed_at=self._clock().astimezone(timezone.utc).isoformat().replace(
                "+00:00", "Z"
            ),
        )
        committed = commit_failed_executive_epoch(
            self._store,
            cas=self._cas,
            authority=authority,
            record=record,
            lease=self._writer_lease(),
            actor=_ACTOR,
        )
        return {
            "failed_epoch_id": self._record_id(
                "evidence", committed.entry.evidence_id
            ),
            "terminal_scope": "executive_epoch_local",
            "canonical_effect": "none",
        }

    def fence_mission_from_owner(self, context: Mapping[str, Any]) -> Mapping[str, Any]:
        if (
            not isinstance(context, Mapping)
            or set(context) != {"threadId", "reason", "containmentScope"}
            or context["containmentScope"] != "mission_fence"
            or context["reason"]
            not in {"shared_authority_loss", "unknown_effect", "mission_consistency_failure"}
        ):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "Mission fence requires a shared or unknown-effect failure context.",
            )
        effective_at = self._clock().astimezone(timezone.utc).isoformat().replace(
            "+00:00", "Z"
        )
        snapshot = self._snapshot()
        mission = self._require_mission(snapshot)
        command_id = "host-mission-fence:" + hashlib.sha256(
            canonical_json_bytes(
                {
                    "mission_id": self._mission_id,
                    "reason": context["reason"],
                    "thread_id": context["threadId"],
                }
            )
        ).hexdigest()
        attestation = attest_current_principal()
        if mission["fence_reason"] == MissionFenceReason.REVOKED.value:
            recovered = self._store.recover_mission_stop(
                principal_attestation=attestation,
                command_id=command_id,
                actor=_ACTOR,
            )
            return {
                "status": "mission_fence_reconciled",
                "outcome": recovered.to_mapping(),
                "canonical_effect": "none",
            }
        fenced = _require_operation_value(
            fence_mission(
                snapshot.mission_bundle,
                self._mission_id,
                expected_mission_revision=int(mission["revision"]),
                reason=MissionFenceReason.REVOKED,
                effective_at=effective_at,
            ),
            "fence_mission_from_owner",
        )
        certificate = _require_operation_value(
            issue_mission_state_transition(
                snapshot.mission_bundle,
                fenced,
                transition_kind=MissionTransitionKind.FENCE_MISSION,
                parameters={
                    "mission_id": self._mission_id,
                    "expected_mission_revision": int(mission["revision"]),
                    "reason": MissionFenceReason.REVOKED.value,
                    "effective_at": effective_at,
                },
            ),
            "fence_mission_from_owner",
        )
        outcome = self._store.stop_mission(
            certificate,
            snapshot=snapshot,
            principal_attestation=attestation,
            command_id=command_id,
            actor=_ACTOR,
        )
        return {
            "status": "mission_fenced",
            "outcome": outcome.to_mapping(),
            "canonical_effect": "none",
        }

__all__ = [
    "MISSION_INTERFACE_STABILITY",
    "MissionInterface",
    "MissionInterfaceError",
    "MissionInterfaceUnavailable",
]
