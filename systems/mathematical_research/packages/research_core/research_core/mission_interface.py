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
from .candidate_contract import (
    commit_candidate_revision,
    prepare_candidate_revision,
    read_candidate_revision,
)
from .context_catalog import (
    commit_context_revision,
    issue_context_catalog,
    issue_context_revision,
    issue_executive_context_source,
    issue_native_context_panorama,
    parse_native_context_handle,
    read_context_revision,
    resolve_native_context_handle_for_checkpoint,
)
from .evidence_store import EvidenceCAS
from .mission_executive import (
    DirectExecutiveEpochAuthority,
    OwnerRevisionRef,
    ResolvedOwnerRevision,
    commit_executive_epoch,
    commit_failed_executive_epoch,
    issue_executive_strategy_decision,
    owner_revision_ref_from_mapping,
    prepare_checkpoint_reference,
    prepare_direct_continuation_checkpoint,
    prepare_direct_executive_epoch_authorized_event,
    prepare_direct_executive_epoch_bound_event,
    prepare_direct_executive_epoch_checkpointed_event,
    prepare_direct_executive_epoch_failed_before_checkpoint_event,
    prepare_executive_epoch_record,
    prepare_failed_executive_epoch_record,
    read_continuity_entry,
    read_current_executive_epoch_authority,
    reissue_direct_executive_epoch_authority,
)
from .mission_evidence import (
    CaptureScope,
    InterpretedOwnerReference,
    RawCaptureArtifactInput,
    commit_capture_scope_annotation,
    commit_evidence_meaning,
    commit_raw_capture,
    prepare_capture_scope_annotation,
    prepare_evidence_meaning,
    prepare_raw_capture,
    read_capture_scope_annotation,
    read_evidence_meaning,
    read_raw_capture,
    read_raw_capture_artifact,
)
from .mission_frontier import (
    commit_branch_revision,
    commit_strategy_revision,
    derive_opportunity_portfolio,
    list_mission_branch_heads,
    prepare_branch_revision,
    prepare_strategy_revision,
    project_successor_genesis_frontier,
    read_branch_revision,
    read_mission_strategy_head,
    read_strategy_revision,
)
from .mission_model import (
    MissionBundle,
    MissionFenceReason,
    MissionTransitionKind,
    apply_executive_strategy_decision,
    direct_mission_fence_successor,
    executive_strategy_transition_parameters,
    issue_mission_state_transition,
    successor_mission_contract,
    validate_mission_bundle,
)
from .mission_operation_contract import (
    CHECKPOINT,
    INTERPRET_MATERIAL,
    MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
    ORIENT,
    RECORD_BRANCH,
    RECORD_CANDIDATE,
    RECORD_CONTEXT,
    RECORD_STRATEGY,
    RETRIEVE,
    SYNTHESIZE,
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
from .workspace_schema import IdentityKind, RevisionRef, TypedWorkspaceId


MISSION_INTERFACE_STABILITY = "noncanonical_runtime"
MISSION_SEMANTIC_PREVIEW_SCHEMA_VERSION = (
    "mathematical_research.mission_semantic_preview.v1"
)
_Clock = Callable[[], datetime]

_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_ACTOR = "coordinating-codex"
_OWNER_BOOTSTRAP_ACTOR = "rh-mission-owner-genesis"
_REPO_ROOT = Path(__file__).resolve().parents[5]

_RECOVERY_OWNER_SUMMARY_FIELDS = {
    "mission": (
        "lifecycle",
        "effective",
        "autonomous",
        "fence_reason",
        "fenced_at",
        "strategy_ids",
        "purpose",
        "execution_policy",
    ),
    "strategy": (
        "mission_continuation",
        "integrated_comparison",
    ),
    "branch": (
        "question",
        "leverage_fingerprint",
        "target_hook",
    ),
    "candidate": (
        "proposal_kind",
        "exact_statement",
        "standing",
    ),
    "context": (
        "purpose",
        "question",
    ),
    "evidence": (
        "exact_scope",
        "rigor",
        "limitations",
        "non_inferences",
    ),
}

_RECOVERY_TYPED_OWNER_KINDS = {
    "mission": IdentityKind.MISSION,
    "strategy": IdentityKind.STRATEGY,
    "branch": IdentityKind.BRANCH,
    "candidate": IdentityKind.CANDIDATE,
    "context": IdentityKind.CONTEXT,
}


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


def _validated_successor_mission_contract(
    mission: Mapping[str, Any],
) -> Mapping[str, Any]:
    try:
        return successor_mission_contract(
            {
                "purpose": mission["purpose"],
                "execution_policy": mission["execution_policy"],
            }
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise MissionInterfaceError(
            "successor_mission_contract_invalid",
            "The active direct successor Mission is missing or has drifted from "
            "its Mission-owned purpose/execution contract.",
        ) from exc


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


def _same_evidence_meaning(left: Any, right: Any) -> bool:
    """Compare Evidence meaning while ignoring only its revision ordinal."""

    left_payload = deep_thaw(left.evidence.to_payload())
    right_payload = deep_thaw(right.evidence.to_payload())
    left_payload.pop("revision", None)
    right_payload.pop("revision", None)
    return (
        canonical_json_bytes(left_payload) == canonical_json_bytes(right_payload)
        and left.sources == right.sources
        and left.interpreted_inputs == right.interpreted_inputs
    )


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
        RECORD_CANDIDATE: "mission_candidate_rejected",
        RECORD_BRANCH: "mission_branch_rejected",
        SYNTHESIZE: "mission_synthesis_rejected",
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
        try:
            project_successor_genesis_frontier(
                mission_bundle.document,
                mission_id=mission_id,
            )
        except (TypeError, ValueError) as exc:
            raise MissionInterfaceError(
                "mission_interface_seed_invalid",
                "Owner Mission genesis cannot be preserved as direct Branch and Strategy owners.",
            ) from exc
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
        metadata = store.read_metadata()
        store.materialize_successor_genesis_frontier(
            mission_bundle,
            mission_id=mission_id,
            lease=lease,
            command_id=f"{owner_command_id}:successor-genesis-frontier",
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
                "authorize_executive_epoch_from_owner": {
                    "available": True,
                    "effect": "noncanonical_mission_state",
                },
                "bind_executive_epoch_from_owner": {
                    "available": True,
                    "effect": "goal_local_binding",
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
                "record_direct_failed_executive_epoch_from_owner": {
                    "available": True,
                    "effect": "goal_local_continuity",
                },
                "fence_mission_from_owner": {
                    "available": True,
                    "effect": "mission_semantic_fence_with_reconciliation_writer_retained",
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
        del snapshot
        stored = self._store.get_head(
            TypedWorkspaceId(IdentityKind.MISSION, self._mission_id)
        )
        if stored is None or stored.payload.get("mission_id") != self._mission_id:
            raise MissionInterfaceError(
                "mission_interface_identity_mismatch",
                "Expected current Mission owner is absent in the workspace.",
            )
        return deep_thaw(stored.payload)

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

    def _direct_epoch_authority(
        self,
        executive_epoch_id: str | None = None,
    ) -> DirectExecutiveEpochAuthority | None:
        """Reissue the exact active direct authority from Store-owned facts."""

        snapshot = self._snapshot()
        mission = self._require_mission(snapshot)
        if mission["lifecycle"] != "active" or not mission["effective"]:
            return None
        event_readbacks = self._store.read_active_executive_epoch(self._mission_id)
        if event_readbacks is None:
            return None
        if (
            len(event_readbacks) != 2
            or event_readbacks[-1]["event_kind"] != "bound"
        ):
            return None
        metadata = self._store.read_metadata()
        authority = reissue_direct_executive_epoch_authority(
            event_readbacks=event_readbacks,
            project_id=self._store.project_id,
            root_identity=str(metadata["root_identity"]),
            canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        if (
            executive_epoch_id is not None
            and authority.executive_epoch_id != _require_text(
                executive_epoch_id, "executive_epoch_id"
            )
        ):
            raise StaleCommandError(
                "Host Executive Epoch binding differs from the active Store authority"
            )
        return authority

    def _current_epoch_authority(self) -> DirectExecutiveEpochAuthority | None:
        return self._direct_epoch_authority()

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
        chain = self._store.read_latest_executive_epoch_events(self._mission_id)
        if chain is None:
            entry = None
        else:
            authorized = chain[0]["event"]
            bound = (
                chain[1]["event"]
                if len(chain) > 1 and chain[1]["event_kind"] == "bound"
                else None
            )
            terminal = chain[-1]["event"] if len(chain) > 1 else None
            entry = {
                "executive_epoch_id": chain[0]["executive_epoch_id"],
                "mission_id": self._mission_id,
                "state": chain[-1]["event_kind"],
                "mission_root": deep_thaw(authorized["mission_root"]),
                "predecessor_checkpoint": deep_thaw(
                    authorized["predecessor_checkpoint"]
                ),
                "goal_thread_id": (
                    None if bound is None else bound["goal_thread_id"]
                ),
                "workspace_root": (
                    None if bound is None else bound["workspace_root"]
                ),
                "terminal": (
                    None
                    if terminal is None
                    or chain[-1]["event_kind"] == "bound"
                    else deep_thaw(terminal)
                ),
                "canonical_effect": "none",
            }
        if mission["lifecycle"] != "active" or not mission["effective"]:
            return {
                "state": "mission_fenced",
                "entry": entry,
                "canonical_effect": "none",
            }
        if chain is None:
            return {
                "state": "not_opened",
                "entry": None,
                "canonical_effect": "none",
            }
        if chain[-1]["event_kind"] in {
            "checkpointed",
            "failed_before_checkpoint",
        }:
            return {
                "state": "closed",
                "entry": entry,
                "canonical_effect": "none",
            }
        state = "authorized" if chain[-1]["event_kind"] == "authorized" else "open"
        if state == "open" and self._direct_epoch_authority() is None:
            raise WorkspaceIntegrityError(
                "bound direct Executive Epoch did not reissue current authority"
            )
        return {
            "state": state,
            "entry": entry,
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

    def _resolve_owner_selector(
        self,
        value: Mapping[str, Any],
        *,
        allowed_kinds: frozenset[str] | None = None,
    ) -> tuple[Mapping[str, Any], tuple[str, tuple[int, str]] | None]:
        """Resolve one model selector to an exact direct-owner revision.

        Omitting ``revision`` selects and dependency-binds the current head.
        Supplying ``revision`` deliberately selects immutable historical meaning
        and therefore does not pretend that revision is the current head.
        """

        if not isinstance(value, Mapping):
            raise ValueError("owner selector must be an object")
        kind, identity = self._parse_record_id(value["id"])
        if allowed_kinds is not None and kind not in allowed_kinds:
            raise ValueError(
                f"record {kind}:{identity} is not an allowed owner kind here"
            )
        revision = value.get("revision")
        if revision is not None:
            revision = _require_int_or_none(revision, "owner selector revision")

        if kind == "context":
            persisted = read_context_revision(
                self._store, context_id=identity, revision=revision
            )
            if persisted.record.document["mission_id"] != self._mission_id:
                raise ValueError("Context belongs to another Mission")
            selected_revision = persisted.revision
            payload_digest = persisted.payload_digest
        elif kind == "evidence":
            persisted_evidence = read_evidence_meaning(
                self._store, evidence_id=identity, revision=revision
            )
            if persisted_evidence.evidence.subject.get("mission_id") != self._mission_id:
                raise ValueError("Evidence belongs to another Mission")
            selected_revision = persisted_evidence.revision
            payload_digest = persisted_evidence.payload_digest
        elif kind == "candidate":
            persisted_candidate = read_candidate_revision(
                self._store,
                mission_id=self._mission_id,
                candidate_id=identity,
                revision=revision,
            )
            selected_revision = persisted_candidate.revision
            payload_digest = persisted_candidate.payload_digest
        elif kind == "branch":
            persisted_branch = read_branch_revision(
                self._store,
                mission_id=self._mission_id,
                branch_id=identity,
                revision=revision,
            )
            selected_revision = persisted_branch.revision
            payload_digest = persisted_branch.record.payload_sha256
        elif kind == "strategy":
            persisted_strategy = read_strategy_revision(
                self._store,
                mission_id=self._mission_id,
                strategy_id=identity,
                revision=revision,
            )
            selected_revision = persisted_strategy.revision
            payload_digest = persisted_strategy.record.payload_sha256
        elif kind == "mission":
            if identity != self._mission_id:
                raise ValueError("Mission selector identifies another Mission")
            object_id = TypedWorkspaceId(IdentityKind.MISSION, identity)
            stored = (
                self._store.get_head(object_id)
                if revision is None
                else self._store.get_revision(RevisionRef(object_id, revision))
            )
            if stored is None:
                raise StaleCommandError(
                    f"Mission revision is absent: {identity}"
                    + ("" if revision is None else f"@{revision}")
                )
            selected_revision = stored.reference.revision
            payload_digest = stored.payload_digest
        else:
            raise ValueError(f"record kind {kind!r} is not a direct semantic owner")

        exact = {
            "kind": kind,
            "identity": identity,
            "revision": selected_revision,
            "payload_sha256": payload_digest,
        }
        dependency = (
            (f"{kind}:{identity}", (selected_revision, payload_digest))
            if revision is None
            else None
        )
        return exact, dependency

    def _resolve_owner_selectors(
        self,
        values: list[Mapping[str, Any]],
        *,
        allowed_kinds: frozenset[str] | None = None,
    ) -> tuple[list[Mapping[str, Any]], dict[str, tuple[int, str]]]:
        references: list[Mapping[str, Any]] = []
        dependencies: dict[str, tuple[int, str]] = {}
        for value in values:
            reference, dependency = self._resolve_owner_selector(
                value, allowed_kinds=allowed_kinds
            )
            references.append(reference)
            if dependency is not None:
                key, head = dependency
                previous = dependencies.get(key)
                if previous is not None and previous != head:
                    raise ValueError(f"selector set cites conflicting current heads for {key}")
                dependencies[key] = head
        return references, dependencies

    @staticmethod
    def _candidate_owner_reference(reference: Mapping[str, Any]) -> Mapping[str, Any]:
        if reference["kind"] not in {"evidence", "context", "branch", "candidate"}:
            raise ValueError("Candidate references must identify an interpreted owner")
        return {
            "kind": reference["kind"],
            "id": reference["identity"],
            "revision": reference["revision"],
            "digest_sha256": reference["payload_sha256"],
        }

    @staticmethod
    def _candidate_genealogy_reference(
        reference: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        if reference["kind"] != "candidate":
            raise ValueError("Candidate genealogy must identify another Candidate")
        return {
            "candidate_id": reference["identity"],
            "revision": reference["revision"],
            "digest_sha256": reference["payload_sha256"],
        }

    @staticmethod
    def _merge_dependency_heads(
        *values: Mapping[str, tuple[int, str]],
    ) -> dict[str, tuple[int, str]]:
        merged: dict[str, tuple[int, str]] = {}
        for value in values:
            for key, head in value.items():
                if key in merged and merged[key] != tuple(head):
                    raise ValueError(f"semantic input cites conflicting current heads for {key}")
                merged[key] = (int(head[0]), str(head[1]))
        return merged

    @classmethod
    def _parse_retrieval_id(cls, value: Any) -> tuple[str, str, int | None]:
        kind, identity_with_revision = cls._parse_record_id(value)
        identity, marker, suffix = identity_with_revision.rpartition("@")
        if not marker:
            return kind, identity_with_revision, None
        if not identity or not suffix.isdecimal() or int(suffix) < 1:
            raise ValueError(
                "historical record ids must have the form <kind>:<identity>@<revision>"
            )
        return kind, identity, int(suffix)

    @staticmethod
    def _parse_raw_capture_artifact_identity(value: str) -> tuple[str, int]:
        capture_id, separator, ordinal_text = value.rpartition("#")
        if (
            not separator
            or not capture_id
            or not ordinal_text.isdecimal()
            or str(int(ordinal_text)) != ordinal_text
        ):
            raise ValueError(
                "raw artifact ids must have the exact form "
                "capture-artifact:<capture_id>#<ordinal>"
            )
        return capture_id, int(ordinal_text)

    @staticmethod
    def _lossless_raw_artifact_content(artifact: Any) -> str:
        """Render bytes reversibly without turning custody into Evidence meaning."""

        raw = artifact.content_bytes
        decoded: str | None = None
        if artifact.encoding is not None:
            try:
                candidate = raw.decode(artifact.encoding)
                if candidate.encode(artifact.encoding) == raw:
                    decoded = candidate
            except (LookupError, UnicodeError):
                decoded = None
        if decoded is not None:
            transfer = {
                "representation": "text",
                "media_type": artifact.media_type,
                "text_encoding": artifact.encoding,
                "content": decoded,
            }
        else:
            transfer = {
                "representation": "base64_rfc4648",
                "media_type": artifact.media_type,
                "content": base64.b64encode(raw).decode("ascii"),
            }
        return canonical_json_bytes(transfer).decode("utf-8")

    def _direct_readable_item(self, value: Any) -> Mapping[str, Any] | None:
        kind, identity, revision = self._parse_retrieval_id(value)
        title = identity
        literal_readable_content: str | None = None
        if kind == "candidate":
            persisted = read_candidate_revision(
                self._store,
                mission_id=self._mission_id,
                candidate_id=identity,
                revision=revision,
            )
            document = persisted.record.document
            selected_revision = persisted.revision
        elif kind == "branch":
            persisted_branch = read_branch_revision(
                self._store,
                mission_id=self._mission_id,
                branch_id=identity,
                revision=revision,
            )
            document = persisted_branch.record.document
            selected_revision = persisted_branch.revision
        elif kind == "strategy":
            persisted_strategy = read_strategy_revision(
                self._store,
                mission_id=self._mission_id,
                strategy_id=identity,
                revision=revision,
            )
            document = persisted_strategy.record.document
            selected_revision = persisted_strategy.revision
        elif kind == "context":
            persisted_context = read_context_revision(
                self._store, context_id=identity, revision=revision
            )
            if persisted_context.record.document["mission_id"] != self._mission_id:
                raise ValueError("Context belongs to another Mission")
            document = persisted_context.record.document
            selected_revision = persisted_context.revision
        elif kind == "evidence":
            persisted_evidence = read_evidence_meaning(
                self._store, evidence_id=identity, revision=revision
            )
            if persisted_evidence.evidence.subject.get("mission_id") != self._mission_id:
                raise ValueError("Evidence belongs to another Mission")
            document = persisted_evidence.evidence.to_payload()
            selected_revision = persisted_evidence.revision
        elif kind == "capture-annotation":
            persisted_annotation = read_capture_scope_annotation(
                self._store,
                annotation_id=identity,
                revision=revision,
            )
            annotation_capture = read_raw_capture(
                self._store, capture_id=persisted_annotation.capture_id
            )
            if annotation_capture.mission_id != self._mission_id:
                raise ValueError(
                    "capture annotation belongs to another Mission"
                )
            document = {
                "annotation_id": persisted_annotation.annotation_id,
                "annotation_kind": persisted_annotation.annotation_kind,
                "capture_id": persisted_annotation.capture_id,
                "exact_scope": deep_thaw(persisted_annotation.exact_scope),
                "lifecycle": persisted_annotation.lifecycle,
            }
            selected_revision = persisted_annotation.revision
        elif kind == "capture-artifact":
            if revision is not None:
                raise ValueError("immutable raw Capture artifact has no revision selector")
            capture_id, artifact_ordinal = (
                self._parse_raw_capture_artifact_identity(identity)
            )
            artifact = read_raw_capture_artifact(
                self._store,
                cas=self._cas,
                mission_id=self._mission_id,
                capture_id=capture_id,
                artifact_ordinal=artifact_ordinal,
            )
            document = {}
            selected_revision = None
            title = artifact.artifact.logical_name
            literal_readable_content = self._lossless_raw_artifact_content(artifact)
        elif kind == "capture":
            if revision is not None:
                raise ValueError("immutable raw Capture has no revision selector")
            capture = read_raw_capture(self._store, capture_id=identity)
            if capture.mission_id != self._mission_id:
                raise ValueError("raw Capture belongs to another Mission")
            document = capture.to_payload()
            selected_revision = None
        else:
            return None
        outward_id = self._record_id(kind, identity)
        if selected_revision is not None:
            outward_id += f"@{selected_revision}"
        return {
            "id": outward_id,
            "kind": kind,
            "title": title,
            "readable_content": (
                literal_readable_content
                if literal_readable_content is not None
                else _readable_content(document)
            ),
            "completeness": "complete",
        }

    @staticmethod
    def _exact_references_in(value: Any) -> tuple[Mapping[str, Any], ...]:
        found: dict[bytes, Mapping[str, Any]] = {}

        def visit(item: Any) -> None:
            if isinstance(item, Mapping):
                if set(item) == {
                    "kind",
                    "identity",
                    "revision",
                    "payload_sha256",
                }:
                    found.setdefault(canonical_json_bytes(item), item)
                else:
                    for nested in item.values():
                        visit(nested)
            elif isinstance(item, (list, tuple)):
                for nested in item:
                    visit(nested)

        visit(value)
        return tuple(found[key] for key in sorted(found))

    @staticmethod
    def _direct_owner_refs(
        values: tuple[Mapping[str, Any], ...] | list[Mapping[str, Any]],
    ) -> tuple[OwnerRevisionRef, ...]:
        direct_kinds = {
            "mission",
            "strategy",
            "branch",
            "context",
            "candidate",
            "evidence",
        }
        return tuple(
            owner_revision_ref_from_mapping(value)
            for value in values
            if value.get("kind") in direct_kinds
        )

    def _resolve_direct_checkpoint_owner(
        self,
        reference: OwnerRevisionRef,
    ) -> ResolvedOwnerRevision:
        """Resolve one exact direct owner through its canonical domain reader."""

        if type(reference) is not OwnerRevisionRef:
            raise TypeError("checkpoint resolution requires OwnerRevisionRef")
        if reference.kind == "mission":
            if reference.identity != self._mission_id:
                raise LookupError("Mission owner belongs to another Mission")
            stored = self._store.get_revision(
                RevisionRef(
                    TypedWorkspaceId(IdentityKind.MISSION, reference.identity),
                    reference.revision,
                )
            )
            if stored is None:
                raise LookupError("Mission owner revision is absent")
            current = self._store.get_head(
                TypedWorkspaceId(IdentityKind.MISSION, reference.identity)
            )
            document = stored.payload
            mission_id = str(document.get("mission_id", reference.identity))
            outgoing: tuple[OwnerRevisionRef, ...] = ()
            is_current = current is not None and current.reference == stored.reference
        elif reference.kind == "strategy":
            persisted = read_strategy_revision(
                self._store,
                mission_id=self._mission_id,
                strategy_id=reference.identity,
                revision=reference.revision,
            )
            current_strategy = read_mission_strategy_head(
                self._store, mission_id=self._mission_id
            )
            document = persisted.record.document
            mission_id = str(document["mission_id"])
            outgoing = self._direct_owner_refs(
                list(self._exact_references_in(document))
            )
            is_current = (
                current_strategy.record.document["strategy_id"]
                == reference.identity
                and current_strategy.revision == reference.revision
                and current_strategy.record.payload_sha256
                == reference.payload_sha256
            )
        elif reference.kind == "branch":
            persisted_branch = read_branch_revision(
                self._store,
                mission_id=self._mission_id,
                branch_id=reference.identity,
                revision=reference.revision,
            )
            document = persisted_branch.record.document
            mission_id = str(document["mission_id"])
            outgoing = self._direct_owner_refs(
                list(self._exact_references_in(document))
            )
            current_branches = {
                str(item.record.document["branch_id"]): item
                for item in list_mission_branch_heads(
                    self._store, mission_id=self._mission_id
                )
            }
            current_branch = current_branches.get(reference.identity)
            is_current = (
                current_branch is not None
                and current_branch.revision == reference.revision
                and current_branch.record.payload_sha256
                == reference.payload_sha256
            )
        elif reference.kind == "context":
            persisted_context = read_context_revision(
                self._store,
                context_id=reference.identity,
                revision=reference.revision,
            )
            document = persisted_context.record.document
            mission_id = str(document["mission_id"])
            outgoing = self._direct_owner_refs(
                list(persisted_context.record.dependency_heads)
            )
            is_current = persisted_context.is_current_head
        elif reference.kind == "candidate":
            persisted_candidate = read_candidate_revision(
                self._store,
                mission_id=self._mission_id,
                candidate_id=reference.identity,
                revision=reference.revision,
            )
            document = persisted_candidate.record.document
            mission_id = str(document["mission_id"])
            candidate_refs = [
                {
                    "kind": item["kind"],
                    "identity": item["id"],
                    "revision": item["revision"],
                    "payload_sha256": item["digest_sha256"],
                }
                for item in persisted_candidate.record.dependency_heads
            ]
            outgoing = self._direct_owner_refs(candidate_refs)
            is_current = persisted_candidate.is_current_head
        elif reference.kind == "evidence":
            persisted_evidence = read_evidence_meaning(
                self._store,
                evidence_id=reference.identity,
                revision=reference.revision,
            )
            document = persisted_evidence.evidence.to_payload()
            mission_id = str(document["subject"]["mission_id"])
            interpreted_refs = [
                item.to_payload() for item in persisted_evidence.interpreted_inputs
            ]
            dependency_refs = list(
                self._exact_references_in(
                    document["subject"].get("dependencies", ())
                )
            )
            outgoing = self._direct_owner_refs(
                interpreted_refs + dependency_refs
            )
            current_evidence = read_evidence_meaning(
                self._store, evidence_id=reference.identity
            )
            is_current = (
                current_evidence.revision == reference.revision
                and current_evidence.payload_digest == reference.payload_sha256
            )
        else:  # pragma: no cover - OwnerRevisionRef already closes this set
            raise LookupError(f"unsupported direct owner kind {reference.kind!r}")

        resolved = ResolvedOwnerRevision(
            reference=reference,
            mission_id=mission_id,
            validated_document=document,
            outgoing_refs=outgoing,
            is_current_head=is_current,
        )
        return resolved

    @staticmethod
    def _strategy_checkpoint_pointers(
        strategy_ref: OwnerRevisionRef,
        strategy_document: Mapping[str, Any],
    ) -> tuple[
        tuple[Mapping[str, Any], ...],
        tuple[Mapping[str, Any], ...],
    ]:
        owner_ref = strategy_ref.to_mapping()
        causal = tuple(
            {"owner_ref": owner_ref, "json_pointer": f"/causal_inputs/{index}"}
            for index, _item in enumerate(strategy_document["causal_inputs"])
        )
        # Reconsideration, reversal, and revival conditions are authored
        # decision rules, not assertions that their subject is unresolved.
        # Until an owner explicitly authors an unresolved relation, the
        # proof-neutral cut must not manufacture one from those conditions.
        return causal, ()

    @staticmethod
    def _declares_complete_capture_artifact(value: Any) -> bool:
        if not isinstance(value, Mapping):
            return False
        declared = value.get("coverage")
        return (
            isinstance(declared, str)
            and declared.strip().casefold().replace("_", " ")
            == "complete artifact"
        )

    def _pending_capture_locators(self) -> tuple[Mapping[str, Any], ...]:
        """Derive exact pending artifacts only from explicit complete coverage."""

        covered: set[tuple[str, int]] = set()
        for evidence in self._store.list_mission_evidence_meaning_heads(
            self._mission_id
        ):
            for source in evidence["sources"]:
                if self._declares_complete_capture_artifact(
                    source["exact_scope"]
                ):
                    covered.add(
                        (
                            str(source["capture_id"]),
                            int(source["artifact_ordinal"]),
                        )
                    )

        for annotation in (
            self._store.list_mission_capture_scope_annotation_heads(
                self._mission_id
            )
        ):
            exact_scope = annotation["exact_scope"]
            if (
                annotation["lifecycle"] == "active"
                and self._declares_complete_capture_artifact(exact_scope)
                and isinstance(exact_scope.get("artifact_ordinal"), int)
                and not isinstance(exact_scope["artifact_ordinal"], bool)
                and exact_scope["artifact_ordinal"] >= 0
            ):
                covered.add(
                    (
                        str(annotation["capture_id"]),
                        int(exact_scope["artifact_ordinal"]),
                    )
                )

        pending = {
            (str(capture["record"]["capture_id"]), int(artifact["ordinal"]))
            for capture in self._store.list_mission_raw_captures(
                self._mission_id
            )
            for artifact in capture["artifacts"]
            if (
                str(capture["record"]["capture_id"]),
                int(artifact["ordinal"]),
            )
            not in covered
        }
        return tuple(
            {"capture_id": capture_id, "artifact_ordinal": artifact_ordinal}
            for capture_id, artifact_ordinal in sorted(pending)
        )

    def _direct_frontier_panorama_items(self) -> list[Mapping[str, Any]]:
        """Read direct current frontier owners and the pure portfolio view."""

        try:
            strategy = read_mission_strategy_head(
                self._store, mission_id=self._mission_id
            )
        except (StaleCommandError, ValueError):
            return []
        branches = list_mission_branch_heads(
            self._store, mission_id=self._mission_id
        )
        candidate_rows = self._store.list_mission_candidate_heads(self._mission_id)
        items: list[Mapping[str, Any]] = [
            {
                "id": self._record_id(
                    "strategy", strategy.record.document["strategy_id"]
                ),
                "kind": "strategy",
                "title": str(strategy.record.document["strategy_id"]),
                "readable_content": _readable_content(strategy.record.document),
                "completeness": "structured_view",
            }
        ]
        items.extend(
            {
                "id": self._record_id(
                    "branch", branch.record.document["branch_id"]
                ),
                "kind": "branch",
                "title": str(branch.record.document["branch_id"]),
                "readable_content": _readable_content(branch.record.document),
                "completeness": "structured_view",
            }
            for branch in branches
        )
        candidate_refs: list[Mapping[str, Any]] = []
        for row in candidate_rows:
            document = row["payload"]
            candidate_refs.append(
                {
                    "kind": "candidate",
                    "identity": row["candidate_id"],
                    "revision": row["revision"],
                    "payload_sha256": row["payload_digest"],
                }
            )
            items.append(
                {
                    "id": self._record_id("candidate", row["candidate_id"]),
                    "kind": "candidate",
                    "title": str(row["candidate_id"]),
                    "readable_content": _readable_content(document),
                    "completeness": "structured_view",
                }
            )
        for row in self._store.list_mission_context_heads(self._mission_id):
            items.append(
                {
                    "id": self._record_id("context", str(row["context_id"])),
                    "kind": "context",
                    "title": str(row["context_id"]),
                    "readable_content": _readable_content(row["payload"]),
                    "completeness": "structured_view",
                }
            )
        for row in self._store.list_mission_evidence_meaning_heads(
            self._mission_id
        ):
            evidence_id = str(row["record"]["evidence_id"])
            items.append(
                {
                    "id": self._record_id("evidence", evidence_id),
                    "kind": "evidence",
                    "title": evidence_id,
                    "readable_content": _readable_content(row["record"]),
                    "completeness": "structured_view",
                }
            )
        for row in self._store.list_mission_raw_captures(self._mission_id):
            capture_id = str(row["record"]["capture_id"])
            items.append(
                {
                    "id": self._record_id("capture", capture_id),
                    "kind": "capture",
                    "title": capture_id,
                    "readable_content": _readable_content(row),
                    "completeness": "complete",
                }
            )
        for row in self._store.list_mission_capture_scope_annotation_heads(
            self._mission_id
        ):
            if row["lifecycle"] != "active":
                continue
            annotation_id = str(row["annotation_id"])
            items.append(
                {
                    "id": self._record_id(
                        "capture-annotation", annotation_id
                    ),
                    "kind": "capture_scope_annotation",
                    "title": annotation_id,
                    "readable_content": _readable_content(row),
                    "completeness": "complete",
                }
            )
        incorporated = {
            canonical_json_bytes(item)
            for item in self._exact_references_in(strategy.record.document)
        }
        frontier_refs = [branch.to_reference() for branch in branches] + candidate_refs
        unincorporated = [
            item
            for item in frontier_refs
            if canonical_json_bytes(item) not in incorporated
        ]
        portfolio = derive_opportunity_portfolio(
            strategy=strategy,
            branch_heads=branches,
            unincorporated_owner_refs=unincorporated,
        )
        items.append(
            {
                "id": "view:opportunity-portfolio",
                "kind": "opportunity_portfolio_view",
                "title": "Current opportunity portfolio",
                "readable_content": _readable_content(portfolio),
                "completeness": "structured_view",
            }
        )
        return sorted(items, key=lambda item: str(item["id"]))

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

    def execute_semantic_operation(
        self,
        request: Mapping[str, Any],
        *,
        executive_epoch_id: str,
    ) -> Mapping[str, Any]:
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
            if operation == CHECKPOINT:
                replayed_checkpoint = self._store.read_continuation_checkpoint(
                    executive_epoch_id=_require_text(
                        executive_epoch_id, "executive_epoch_id"
                    )
                )
                if replayed_checkpoint is not None:
                    if replayed_checkpoint["mission_id"] != self._mission_id:
                        raise StaleCommandError(
                            "checkpoint replay belongs to another Mission"
                        )
                    return _semantic_result(
                        CHECKPOINT,
                        result={
                            "checkpoint_id": replayed_checkpoint["checkpoint_id"],
                            "executive_epoch_id": executive_epoch_id,
                            "state": "checkpointed",
                        },
                    )
            mission = self._require_mission()
            if mission["lifecycle"] != "active" or mission["effective"] is not True:
                raise MissionInterfaceError(
                    "mission_interface_mission_fenced",
                    "Mission is fenced or no longer effective.",
                )
            authority = self._direct_epoch_authority(executive_epoch_id)
            if authority is None:
                raise MissionInterfaceError(
                    "executive_epoch_unavailable",
                    "No current Executive Epoch authorizes semantic work.",
                )
            if operation == ORIENT:
                items = self._direct_frontier_panorama_items()
                if not items:
                    raise WorkspaceIntegrityError(
                        "Owner panorama contains no handled current material"
                    )
                return _semantic_result(
                    operation,
                    result={
                        "panorama": items,
                        "retrieval_routes": [
                            "exact id: retrieve the current owner revision",
                            "exact id@revision: retrieve one historical owner revision",
                            (
                                "capture-artifact:<capture_id>#<ordinal>: retrieve "
                                "exact committed raw bytes"
                            ),
                            "search: search current readable owner material",
                        ],
                        "material_uncertainties": [
                            "Raw Capture is factual custody until interpreted into an Evidence meaning."
                        ],
                    },
                )
            if operation == RETRIEVE:
                purpose = str(semantic_input["purpose"])
                if semantic_input["mode"] == "search":
                    query = str(semantic_input["query"]).casefold()
                    items = list(
                        item
                        for item in self._direct_frontier_panorama_items()
                        if query
                        in (
                            str(item["title"])
                            + "\n"
                            + str(item["readable_content"])
                        ).casefold()
                    )
                else:
                    items = []
                    for record_id in semantic_input["ids"]:
                        direct = self._direct_readable_item(record_id)
                        if direct is None:
                            raise ValueError(
                                f"record {record_id!r} is not a direct Mission owner"
                            )
                        items.append(direct)
                return _semantic_result(
                    operation, result={"purpose": purpose, "items": items}
                )
            if operation == RECORD_CONTEXT:
                material = list(semantic_input.get("material", ()))
                context_dependencies = list(
                    semantic_input.get("dependencies", ())
                )
                record_ids = [item["id"] for item in material] + [
                    item["id"] for item in context_dependencies
                ]
                direct_kinds = {
                    "mission",
                    "strategy",
                    "branch",
                    "candidate",
                    "context",
                    "evidence",
                }
                exact_references: list[Mapping[str, Any]] = []
                for record_id in record_ids:
                    kind, _identity = self._parse_record_id(record_id)
                    if kind not in direct_kinds:
                        raise ValueError(
                            "record_context requires an exact direct owner; first "
                            "capture any external or historical source material"
                        )
                    reference, _dependency = self._resolve_owner_selector(
                        {"id": record_id}
                    )
                    exact_references.append(reference)
                material_references = exact_references[: len(material)]
                dependency_references = exact_references[len(material) :]
                context_kind, context_id = self._parse_record_id(
                    semantic_input["context_id"]
                )
                if context_kind != "context":
                    raise ValueError("context_id must identify a Context owner")

                reference_inputs = list(
                    zip(
                        material + context_dependencies,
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
                            "provenance": "current owner resolution",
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
                            context_dependencies, dependency_references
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
            if operation == INTERPRET_MATERIAL:
                if (
                    semantic_input.get("judgment")
                    == "reviewed_no_current_semantic_delta"
                ):
                    return self._execute_semantic_capture_annotation(
                        parsed, authority
                    )
                return self._execute_semantic_interpretation(parsed, authority)
            if operation == RECORD_CANDIDATE:
                return self._execute_semantic_candidate(parsed, authority)
            if operation == RECORD_BRANCH:
                return self._execute_semantic_branch(parsed, authority)
            if operation == SYNTHESIZE:
                return self._execute_semantic_synthesis(parsed, authority)
            if operation == RECORD_STRATEGY:
                return self._execute_semantic_strategy(parsed, authority)
            if operation == CHECKPOINT:
                lease = self._writer_lease()
                with self._store.direct_checkpoint_write_scope():
                    return self._execute_semantic_checkpoint(
                        parsed,
                        authority,
                        lease=lease,
                        pending_capture_locators=(
                            self._pending_capture_locators()
                        ),
                    )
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

    def _commit_candidate_input(
        self,
        semantic_input: Mapping[str, Any],
        authority: Any,
        *,
        command_id: str,
        extra_owner_refs: tuple[Mapping[str, Any], ...] = (),
        extra_dependency_heads: Mapping[str, tuple[int, str]] | None = None,
    ) -> Any:
        candidate_kind, candidate_id = self._parse_record_id(
            semantic_input["candidate_id"]
        )
        if candidate_kind != "candidate":
            raise ValueError("candidate_id must identify a Candidate owner")
        try:
            current = read_candidate_revision(
                self._store,
                mission_id=self._mission_id,
                candidate_id=candidate_id,
            )
        except StaleCommandError:
            current = None

        dependencies: dict[str, tuple[int, str]] = dict(
            extra_dependency_heads or {}
        )
        supporting, selected_dependencies = self._resolve_owner_selectors(
            list(semantic_input.get("supporting_refs", ())),
            allowed_kinds=frozenset({"evidence", "context", "branch", "candidate"}),
        )
        dependencies = self._merge_dependency_heads(
            dependencies, selected_dependencies
        )
        supporting.extend(extra_owner_refs)
        supporting = [
            loads_strict_json(item.decode("utf-8"))
            for item in sorted(
                {canonical_json_bytes(item) for item in supporting}
            )
        ]

        argument_edges: list[Mapping[str, Any]] = []
        for edge in semantic_input.get("argument_edges", ()):
            edge_refs, edge_dependencies = self._resolve_owner_selectors(
                list(edge["authority"].get("refs", ())),
                allowed_kinds=frozenset(
                    {"evidence", "context", "branch", "candidate"}
                ),
            )
            dependencies = self._merge_dependency_heads(
                dependencies, edge_dependencies
            )
            edge_authority = {"class": edge["authority"]["class"]}
            if edge_refs:
                edge_authority["refs"] = [
                    self._candidate_owner_reference(item) for item in edge_refs
                ]
            argument_edges.append(
                {
                    "edge_id": edge["edge_id"],
                    "edge_kind": edge["edge_kind"],
                    "premises": edge["premises"],
                    "conclusion": edge["conclusion"],
                    "authority": edge_authority,
                }
            )

        genealogy: list[Mapping[str, Any]] = []
        for link in semantic_input.get("genealogy", ()):
            linked, linked_dependency = self._resolve_owner_selector(
                link["candidate"], allowed_kinds=frozenset({"candidate"})
            )
            if linked_dependency is not None:
                dependencies = self._merge_dependency_heads(
                    dependencies, {linked_dependency[0]: linked_dependency[1]}
                )
            genealogy.append(
                {
                    "relation": link["relation"],
                    "candidate_ref": self._candidate_genealogy_reference(linked),
                }
            )

        predecessor = current
        predecessor_selector = semantic_input.get("predecessor")
        if predecessor_selector is not None:
            predecessor_ref, predecessor_dependency = self._resolve_owner_selector(
                predecessor_selector, allowed_kinds=frozenset({"candidate"})
            )
            selected_predecessor = read_candidate_revision(
                self._store,
                mission_id=self._mission_id,
                candidate_id=str(predecessor_ref["identity"]),
                revision=int(predecessor_ref["revision"]),
            )
            if not selected_predecessor.is_current_head:
                raise ValueError("Candidate predecessor must be its current head")
            if current is not None and (
                selected_predecessor.record.document["candidate_id"] != candidate_id
                or selected_predecessor.revision != current.revision
                or selected_predecessor.payload_digest != current.payload_digest
            ):
                raise ValueError(
                    "an existing Candidate can revise only its own current head"
                )
            predecessor = selected_predecessor
            if predecessor_dependency is not None:
                dependencies = self._merge_dependency_heads(
                    dependencies,
                    {predecessor_dependency[0]: predecessor_dependency[1]},
                )

        optional_fields = (
            "mechanism",
            "scope_and_reach",
            "objects",
            "hypotheses",
            "domain",
            "quantifiers",
            "normalization",
            "obligations",
            "gaps",
            "objections",
            "circularity_risks",
            "falsifiers",
            "discriminators",
            "limitations",
            "non_inferences",
        )
        candidate_kwargs = {
            key: semantic_input[key]
            for key in optional_fields
            if key in semantic_input
        }
        if argument_edges:
            candidate_kwargs["argument_edges"] = argument_edges
        if supporting:
            candidate_kwargs["supporting_refs"] = [
                self._candidate_owner_reference(item) for item in supporting
            ]
        if genealogy:
            candidate_kwargs["genealogy"] = genealogy
        record = prepare_candidate_revision(
            authority=authority,
            candidate_id=candidate_id,
            proposal_kind=semantic_input["proposal_kind"],
            exact_statement=semantic_input["exact_statement"],
            standing=semantic_input["standing"],
            predecessor=predecessor,
            repo_root=_REPO_ROOT,
            **candidate_kwargs,
        )
        if current is not None and current.payload_digest == record.digest_sha256:
            return current
        commit_candidate_revision(
            self._store,
            authority=authority,
            record=record,
            lease=self._writer_lease(),
            actor=_ACTOR,
            expected_head_revision=None if current is None else current.revision,
            expected_head_payload_digest=(
                None if current is None else current.payload_digest
            ),
            expected_dependency_heads=dependencies,
            command_id=command_id,
        )
        return read_candidate_revision(
            self._store,
            mission_id=self._mission_id,
            candidate_id=candidate_id,
        )

    def _execute_semantic_candidate(
        self, parsed: Mapping[str, Any], authority: Any
    ) -> Mapping[str, Any]:
        persisted = self._commit_candidate_input(
            parsed["input"],
            authority,
            command_id="semantic-candidate:"
            + hashlib.sha256(canonical_json_bytes(parsed)).hexdigest(),
        )
        return _semantic_result(
            RECORD_CANDIDATE,
            result={
                "record_id": self._record_id(
                    "candidate", persisted.record.document["candidate_id"]
                ),
                "revision": persisted.revision,
                "semantic_summary": str(persisted.record.document["exact_statement"]),
            },
        )

    def _execute_semantic_branch(
        self, parsed: Mapping[str, Any], authority: Any
    ) -> Mapping[str, Any]:
        semantic_input = parsed["input"]
        branch_kind, branch_id = self._parse_record_id(semantic_input["branch_id"])
        if branch_kind != "branch":
            raise ValueError("branch_id must identify a Discovery Branch owner")
        dependencies: dict[str, tuple[int, str]] = {}

        def resolved_rows(
            rows: Any,
            *,
            reference_field: str = "owner_refs",
        ) -> list[Mapping[str, Any]]:
            nonlocal dependencies
            result: list[Mapping[str, Any]] = []
            for row in rows:
                references, row_dependencies = self._resolve_owner_selectors(
                    list(row.get(reference_field, ()))
                )
                dependencies = self._merge_dependency_heads(
                    dependencies, row_dependencies
                )
                projected = {
                    key: value
                    for key, value in row.items()
                    if key != reference_field
                }
                if references:
                    projected[reference_field] = references
                else:
                    projected[reference_field] = []
                result.append(projected)
            return result

        genealogy: list[Mapping[str, Any]] = []
        for link in semantic_input.get("genealogy", ()):
            reference, dependency = self._resolve_owner_selector(
                link["branch"], allowed_kinds=frozenset({"branch"})
            )
            if dependency is not None:
                dependencies = self._merge_dependency_heads(
                    dependencies, {dependency[0]: dependency[1]}
                )
            genealogy.append(
                {"relationship": link["relationship"], "branch": reference}
            )
        owner_refs, owner_dependencies = self._resolve_owner_selectors(
            list(semantic_input.get("owner_refs", ()))
        )
        dependencies = self._merge_dependency_heads(
            dependencies, owner_dependencies
        )
        prepared = prepare_branch_revision(
            self._store,
            project_id=self._store.project_id,
            mission_id=self._mission_id,
            branch_id=branch_id,
            question=semantic_input["question"],
            leverage_fingerprint=semantic_input["leverage_fingerprint"],
            target_hook=semantic_input["target_hook"],
            genealogy=genealogy,
            scoped_failures=resolved_rows(
                semantic_input.get("scoped_failures", ())
            ),
            non_exclusions=resolved_rows(
                semantic_input.get("non_exclusions", ())
            ),
            retained_residue=resolved_rows(
                semantic_input.get("retained_residue", ())
            ),
            composition_interfaces=resolved_rows(
                semantic_input.get("composition_interfaces", ())
            ),
            recombination_interfaces=resolved_rows(
                semantic_input.get("recombination_interfaces", ())
            ),
            revival_conditions=resolved_rows(
                semantic_input.get("revival_conditions", ())
            ),
            nonclaims=semantic_input.get("nonclaims", ()),
            owner_refs=owner_refs,
        )
        commit_branch_revision(
            self._store,
            authority=authority,
            prepared=prepared,
            lease=self._writer_lease(),
            actor=_ACTOR,
            expected_dependency_heads=dependencies,
            command_id="semantic-branch:"
            + hashlib.sha256(canonical_json_bytes(parsed)).hexdigest(),
        )
        persisted = read_branch_revision(
            self._store, mission_id=self._mission_id, branch_id=branch_id
        )
        return _semantic_result(
            RECORD_BRANCH,
            result={
                "record_id": self._record_id("branch", branch_id),
                "revision": persisted.revision,
                "semantic_summary": str(persisted.record.document["question"]),
            },
        )

    def _execute_semantic_synthesis(
        self, parsed: Mapping[str, Any], authority: Any
    ) -> Mapping[str, Any]:
        semantic_input = parsed["input"]
        exact_inputs, dependency_heads = self._resolve_owner_selectors(
            list(semantic_input["inputs"]),
            allowed_kinds=frozenset({"evidence", "candidate"}),
        )
        exact_keys = {canonical_json_bytes(item) for item in exact_inputs}
        if len(exact_keys) < 2:
            raise ValueError(
                "synthesis requires two distinct interpreted owner revisions"
            )
        interpreted_inputs = tuple(
            InterpretedOwnerReference(
                kind=str(item["kind"]),
                identity=str(item["identity"]),
                revision=int(item["revision"]),
                payload_sha256=str(item["payload_sha256"]),
            )
            for item in exact_inputs
        )
        relation = {
            "relation_question": semantic_input["relation_question"],
            "input_roles": [
                {"reference": reference, "role": selected["role"]}
                for selected, reference in zip(
                    semantic_input["inputs"], exact_inputs, strict=True
                )
            ],
            "compatibility_analysis": semantic_input["compatibility_analysis"],
            "derivation_or_incompatibility": semantic_input[
                "derivation_or_incompatibility"
            ],
            "scope": semantic_input["scope"],
            "strength": semantic_input["strength"],
            "edge_survival": semantic_input["edge_survival"],
            "non_inferences": semantic_input.get("non_inferences", ()),
        }
        records: list[Mapping[str, Any]] = []
        rejections: list[Mapping[str, Any]] = []
        request_digest = hashlib.sha256(canonical_json_bytes(parsed)).hexdigest()
        for index, consequence in enumerate(
            semantic_input.get("consequences", ())
        ):
            try:
                if consequence["kind"] == "evidence":
                    evidence_kind, evidence_id = self._parse_record_id(
                        consequence["evidence_id"]
                    )
                    if evidence_kind != "evidence":
                        raise ValueError(
                            "synthesis Evidence consequence must identify Evidence"
                        )
                    try:
                        current = read_evidence_meaning(
                            self._store, evidence_id=evidence_id
                        )
                    except StaleCommandError:
                        current = None
                    prepared = prepare_evidence_meaning(
                        authority=authority,
                        evidence_id=evidence_id,
                        statement=consequence["statement"],
                        exact_scope=consequence["scope"],
                        strength=consequence["strength"],
                        semantic_role=consequence["semantic_role"],
                        authority_basis=(
                            "executive synthesis of exact interpreted owner meanings"
                        ),
                        sources=(),
                        interpreted_inputs=interpreted_inputs,
                        dependencies=(relation,),
                        limitations=consequence.get("limitations", ()),
                        non_inferences=consequence["non_inferences"],
                        decision_consequence=consequence.get(
                            "decision_consequence"
                        ),
                        expected_head_revision=(
                            None if current is None else current.revision
                        ),
                        expected_head_payload_digest=(
                            None if current is None else current.payload_digest
                        ),
                        expected_dependency_heads=dependency_heads,
                    )
                    if current is not None and _same_evidence_meaning(
                        current, prepared
                    ):
                        persisted = current
                    else:
                        commit_evidence_meaning(
                            self._store,
                            record=prepared,
                            lease=self._writer_lease(),
                            actor=_ACTOR,
                            command_id=(
                                f"semantic-synthesis:{request_digest}:{index}"
                            ),
                        )
                        persisted = read_evidence_meaning(
                            self._store, evidence_id=evidence_id
                        )
                    records.append(
                        {
                            "record_id": self._record_id("evidence", evidence_id),
                            "revision": persisted.revision,
                            "semantic_summary": str(consequence["statement"]),
                        }
                    )
                elif consequence["kind"] == "candidate":
                    persisted_candidate = self._commit_candidate_input(
                        consequence["candidate"],
                        authority,
                        command_id=f"semantic-synthesis:{request_digest}:{index}",
                        extra_owner_refs=tuple(exact_inputs),
                        extra_dependency_heads=dependency_heads,
                    )
                    records.append(
                        {
                            "record_id": self._record_id(
                                "candidate",
                                persisted_candidate.record.document["candidate_id"],
                            ),
                            "revision": persisted_candidate.revision,
                            "semantic_summary": str(
                                persisted_candidate.record.document["exact_statement"]
                            ),
                        }
                    )
                else:
                    raise ValueError("synthesis consequence kind is unsupported")
            except (
                MissionInterfaceError,
                StaleCommandError,
                WorkspaceIntegrityError,
                KeyError,
                TypeError,
                ValueError,
            ) as exc:
                rejections.append(
                    {
                        "consequence_index": index,
                        "message": str(exc) or type(exc).__name__,
                    }
                )
        return _semantic_result(
            SYNTHESIZE,
            result={
                "records": records,
                "rejections": rejections,
                "semantic_summary": str(semantic_input["relation_question"]),
            },
        )

    def _execute_semantic_strategy(
        self, parsed: Mapping[str, Any], authority: Any
    ) -> Mapping[str, Any]:
        semantic_input = parsed["input"]
        current = read_mission_strategy_head(
            self._store, mission_id=self._mission_id
        )
        dependencies: dict[str, tuple[int, str]] = {}

        def exact(selector: Mapping[str, Any], *, kind: str | None = None) -> Any:
            nonlocal dependencies
            reference, dependency = self._resolve_owner_selector(
                selector,
                allowed_kinds=None if kind is None else frozenset({kind}),
            )
            if dependency is not None:
                dependencies = self._merge_dependency_heads(
                    dependencies, {dependency[0]: dependency[1]}
                )
            return reference

        def with_refs(rows: Any) -> list[Mapping[str, Any]]:
            nonlocal dependencies
            result: list[Mapping[str, Any]] = []
            for row in rows:
                refs, row_dependencies = self._resolve_owner_selectors(
                    list(row.get("owner_refs", ()))
                )
                dependencies = self._merge_dependency_heads(
                    dependencies, row_dependencies
                )
                projected = {
                    key: value
                    for key, value in row.items()
                    if key not in {"owner_refs", "formal_request"}
                }
                if "formal_request" in row:
                    formal_request = row["formal_request"]
                    projected["formal_request"] = {
                        "purpose": formal_request["purpose"],
                        "context_ref": exact(
                            formal_request["context"], kind="context"
                        ),
                    }
                projected["owner_refs"] = refs
                result.append(projected)
            return result

        causal_inputs = [
            {
                "source_ref": exact(item["source"]),
                "decision_consequence": item["decision_consequence"],
            }
            for item in semantic_input.get("causal_inputs", ())
        ]
        serious_opportunities = [
            {
                "relationship": item["relationship"],
                "opportunity_ref": exact(item["opportunity"]),
                "qualitative_opportunity_cost": item[
                    "qualitative_opportunity_cost"
                ],
            }
            for item in semantic_input.get("serious_opportunities", ())
        ]
        attention_actions = [
            {
                "branch_ref": exact(item["branch"], kind="branch"),
                "attention": item["attention"],
                "consequence": item["consequence"],
            }
            for item in semantic_input.get("attention_actions", ())
        ]
        context_treatment = [
            {
                "context_ref": exact(item["context"], kind="context"),
                "treatment": item["treatment"],
            }
            for item in semantic_input.get("context_treatment", ())
        ]
        owner_refs, owner_dependencies = self._resolve_owner_selectors(
            list(semantic_input.get("owner_refs", ()))
        )
        dependencies = self._merge_dependency_heads(
            dependencies, owner_dependencies
        )
        prepared = prepare_strategy_revision(
            self._store,
            project_id=self._store.project_id,
            mission_id=self._mission_id,
            strategy_id=str(current.record.document["strategy_id"]),
            mission_continuation=semantic_input["mission_continuation"],
            integrated_comparison=semantic_input["integrated_comparison"],
            causal_inputs=causal_inputs,
            serious_opportunities=serious_opportunities,
            selected_bets=with_refs(semantic_input.get("selected_bets", ())),
            attention_actions=attention_actions,
            context_treatment=context_treatment,
            creativity_treatment=with_refs(
                semantic_input.get("creativity_treatment", ())
            ),
            reconsideration_conditions=with_refs(
                semantic_input["reconsideration_conditions"]
            ),
            reversal_conditions=with_refs(
                semantic_input.get("reversal_conditions", ())
            ),
            revival_conditions=with_refs(
                semantic_input.get("revival_conditions", ())
            ),
            owner_refs=owner_refs,
        )
        commit_strategy_revision(
            self._store,
            authority=authority,
            prepared=prepared,
            lease=self._writer_lease(),
            actor=_ACTOR,
            expected_dependency_heads=dependencies,
            command_id="semantic-strategy:"
            + hashlib.sha256(canonical_json_bytes(parsed)).hexdigest(),
        )
        persisted = read_mission_strategy_head(
            self._store, mission_id=self._mission_id
        )
        return _semantic_result(
            RECORD_STRATEGY,
            result={
                "record_id": self._record_id(
                    "strategy", persisted.record.document["strategy_id"]
                ),
                "revision": persisted.revision,
                "semantic_summary": str(
                    persisted.record.document["integrated_comparison"]
                ),
            },
        )

    def _execute_legacy_semantic_strategy(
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
    def _execute_semantic_capture_annotation(
        self,
        parsed: Mapping[str, Any],
        authority: DirectExecutiveEpochAuthority,
    ) -> Mapping[str, Any]:
        semantic_input = parsed["input"]
        annotation_kind, annotation_id = self._parse_record_id(
            semantic_input["annotation_id"]
        )
        if annotation_kind != "capture-annotation":
            raise ValueError(
                "annotation_id must identify a capture-annotation record"
            )
        capture_kind, capture_id = self._parse_record_id(
            semantic_input["captured_material_id"]
        )
        if capture_kind != "capture":
            raise ValueError(
                "captured_material_id must identify an immutable raw Capture"
            )
        capture = read_raw_capture(self._store, capture_id=capture_id)
        if capture.mission_id != self._mission_id:
            raise ValueError("captured material belongs to another Mission")
        artifact_ordinal = int(semantic_input["artifact_ordinal"])
        if artifact_ordinal >= len(capture.artifacts):
            raise ValueError("captured artifact ordinal is absent")
        exact_scope = {
            "artifact_ordinal": artifact_ordinal,
            "coverage": "complete artifact",
            "description": str(semantic_input["exact_scope"]),
        }
        lifecycle = str(semantic_input["lifecycle"])
        try:
            prior = read_capture_scope_annotation(
                self._store, annotation_id=annotation_id
            )
        except StaleCommandError:
            if lifecycle == "removed":
                raise ValueError(
                    "cannot remove an absent capture-scope annotation"
                ) from None
            expected_revision = None
            expected_digest = None
        else:
            if (
                prior.capture_id != capture_id
                or deep_thaw(prior.exact_scope) != exact_scope
            ):
                raise ValueError(
                    "capture-scope annotation identity cannot move to another exact scope"
                )
            expected_revision = prior.revision
            expected_digest = prior.payload_digest
        record = prepare_capture_scope_annotation(
            authority=authority,
            annotation_id=annotation_id,
            capture_id=capture_id,
            exact_scope=exact_scope,
            lifecycle=lifecycle,
            expected_head_revision=expected_revision,
            expected_head_payload_digest=expected_digest,
        )
        commit_capture_scope_annotation(
            self._store,
            record=record,
            lease=self._writer_lease(),
            actor=_ACTOR,
        )
        persisted = read_capture_scope_annotation(
            self._store, annotation_id=annotation_id
        )
        return _semantic_result(
            INTERPRET_MATERIAL,
            result={
                "records": [
                    {
                        "record_id": self._record_id(
                            "capture-annotation", annotation_id
                        ),
                        "revision": persisted.revision,
                        "semantic_summary": (
                            "complete artifact reviewed with no current semantic delta"
                        ),
                    }
                ],
                "semantic_summary": (
                    "complete artifact reviewed with no current semantic delta"
                ),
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
                    exact_scope={
                        "description": source_input["exact_scope"],
                        "coverage": source_input["coverage"].replace("_", " "),
                    },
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
        self,
        parsed: Mapping[str, Any],
        authority: DirectExecutiveEpochAuthority,
        *,
        lease: Any,
        pending_capture_locators: tuple[Mapping[str, Any], ...],
    ) -> Mapping[str, Any]:
        if parsed["input"] != {}:
            raise ValueError("checkpoint carries no model-authored semantic fields")
        authority.verify_integrity()
        mission_mapping, _mission_dependency = self._resolve_owner_selector(
            {"id": self._record_id("mission", self._mission_id)}
        )
        mission_root = owner_revision_ref_from_mapping(mission_mapping)
        if mission_root.to_mapping() != authority.mission_root:
            raise StaleCommandError(
                "active Executive Epoch Mission root is no longer current"
            )
        strategy = read_mission_strategy_head(
            self._store, mission_id=self._mission_id
        )
        strategy_root = OwnerRevisionRef(
            "strategy",
            str(strategy.record.document["strategy_id"]),
            strategy.revision,
            strategy.record.payload_sha256,
        )
        causal_pointers, unresolved_pointers = (
            self._strategy_checkpoint_pointers(
                strategy_root,
                strategy.record.document,
            )
        )
        metadata = self._store.read_metadata()
        checkpoint = prepare_direct_continuation_checkpoint(
            mission_root=mission_root,
            strategy_root=strategy_root,
            resolver=self._resolve_direct_checkpoint_owner,
            causal_pointers=causal_pointers,
            unresolved_pointers=unresolved_pointers,
            pending_capture_locators=pending_capture_locators,
            predecessor_checkpoint=authority.predecessor_checkpoint,
            authoring_epoch_id=authority.executive_epoch_id,
            project_commit=int(metadata["current_project_commit"]) + 1,
        )
        event = prepare_direct_executive_epoch_checkpointed_event(checkpoint)
        self._store.commit_direct_continuation_checkpoint(
            mission_id=self._mission_id,
            executive_epoch_id=authority.executive_epoch_id,
            checkpoint_document=checkpoint,
            event=event,
            expected_event_ordinal=authority.bound_event_ordinal,
            expected_event_digest=authority.bound_event_digest,
            lease=lease,
            command_id="semantic-checkpoint:"
            + hashlib.sha256(
                canonical_json_bytes(
                    {
                        "request": parsed,
                        "executive_epoch_id": authority.executive_epoch_id,
                    }
                )
            ).hexdigest(),
            actor=_ACTOR,
            expected_canonical_authority_digest=(
                authority.canonical_authority_digest
            ),
        )
        return _semantic_result(
            CHECKPOINT,
            result={
                "checkpoint_id": checkpoint.document["checkpoint_id"],
                "executive_epoch_id": authority.executive_epoch_id,
                "state": "checkpointed",
            },
        )
    def _read_recovery_owner_revision(
        self,
        *,
        kind: str,
        identity: str,
        revision: int,
    ) -> Mapping[str, Any]:
        """Read one exact owner revision without projecting its whole document."""

        if kind == "evidence":
            stored = self._store.read_evidence_meaning_revision(
                identity, revision=revision
            )
            document = deep_thaw(stored["record"])
            payload_sha256 = str(stored["payload_digest"])
            subject = document.get("subject")
            mission_id = (
                subject.get("mission_id") if isinstance(subject, Mapping) else None
            )
        else:
            identity_kind = _RECOVERY_TYPED_OWNER_KINDS.get(kind)
            if identity_kind is None:
                raise WorkspaceIntegrityError(
                    f"direct recovery encountered unsupported owner kind {kind!r}"
                )
            stored_revision = self._store.get_revision(
                RevisionRef(TypedWorkspaceId(identity_kind, identity), revision)
            )
            if stored_revision is None:
                raise WorkspaceIntegrityError(
                    f"direct recovery owner revision disappeared: {kind}:{identity}@{revision}"
                )
            document = deep_thaw(stored_revision.payload)
            payload_sha256 = str(stored_revision.payload_digest)
            mission_id = document.get("mission_id")

        if not isinstance(mission_id, str) or not mission_id:
            raise WorkspaceIntegrityError(
                f"direct recovery owner lacks its Mission identity: {kind}:{identity}@{revision}"
            )
        if hashlib.sha256(canonical_json_bytes(document)).hexdigest() != payload_sha256:
            raise WorkspaceIntegrityError(
                f"direct recovery owner payload digest drifted: {kind}:{identity}@{revision}"
            )
        return {
            "mission_id": mission_id,
            "reference": {
                "kind": kind,
                "identity": identity,
                "revision": revision,
                "payload_sha256": payload_sha256,
            },
            "document": document,
        }

    @staticmethod
    def _recovery_owner_summary(owner: Mapping[str, Any]) -> Mapping[str, Any]:
        reference = deep_thaw(owner["reference"])
        kind = str(reference["kind"])
        document = owner["document"]
        if kind == "mission":
            _validated_successor_mission_contract(document)
        summary = {
            field: deep_thaw(document[field])
            for field in _RECOVERY_OWNER_SUMMARY_FIELDS[kind]
            if field in document
        }
        if kind == "evidence":
            subject = document["subject"]
            summary["subject"] = {
                field: deep_thaw(subject[field])
                for field in (
                    "statement",
                    "semantic_role",
                    "decision_consequence",
                    "standing",
                )
                if field in subject
            }
        return summary

    @staticmethod
    def _recovery_decision_connections_by_owner(
        current_owners: Mapping[tuple[str, str], Mapping[str, Any]],
    ) -> Mapping[tuple[str, str], list[Mapping[str, Any]]]:
        """Index exact current Strategy citations and authored Evidence consequences."""

        connections = {key: [] for key in current_owners}

        def visit(
            value: Any,
            *,
            source_ref: Mapping[str, Any],
            pointer: str,
        ) -> None:
            if isinstance(value, Mapping):
                if set(value) == {
                    "kind",
                    "identity",
                    "revision",
                    "payload_sha256",
                }:
                    target_key = (str(value["kind"]), str(value["identity"]))
                    if target_key in connections:
                        connections[target_key].append(
                            {
                                "source_owner_ref": deep_thaw(source_ref),
                                "json_pointer": pointer,
                            }
                        )
                    return
                for key, child in value.items():
                    escaped = str(key).replace("~", "~0").replace("/", "~1")
                    visit(
                        child,
                        source_ref=source_ref,
                        pointer=f"{pointer}/{escaped}",
                    )
            elif isinstance(value, (list, tuple)):
                for index, child in enumerate(value):
                    visit(
                        child,
                        source_ref=source_ref,
                        pointer=f"{pointer}/{index}",
                    )

        strategy_fields = (
            "causal_inputs",
            "serious_opportunities",
            "selected_bets",
            "attention_actions",
            "context_treatment",
            "creativity_treatment",
            "reconsideration_conditions",
            "reversal_conditions",
            "revival_conditions",
        )
        for key, owner in sorted(current_owners.items()):
            kind, _identity = key
            reference = owner["reference"]
            document = owner["document"]
            if kind == "strategy":
                for field in strategy_fields:
                    visit(
                        document.get(field, ()),
                        source_ref=reference,
                        pointer=f"/{field}",
                    )
            elif kind == "evidence":
                subject = document.get("subject")
                if isinstance(subject, Mapping) and (
                    "decision_consequence" in subject
                ):
                    connections[key].append(
                        {
                            "source_owner_ref": deep_thaw(reference),
                            "json_pointer": "/subject/decision_consequence",
                        }
                    )
        return connections

    def _recovery_authored_hooks(
        self,
        current_owners: Mapping[tuple[str, str], Mapping[str, Any]],
        *,
        checkpoint_unresolved: Any,
    ) -> Mapping[str, Any]:
        """Project the five accepted authored hook classes without inference."""

        result: dict[str, list[Mapping[str, Any]]] = {
            "unresolved": [],
            "revival": [],
            "recombination": [],
            "reconsideration": [],
            "reversal": [],
        }

        def append(
            bucket: str,
            owner: Mapping[str, Any],
            *,
            json_pointer: str,
            semantic_field: str,
            value: Any,
        ) -> None:
            reference = deep_thaw(owner["reference"])
            result[bucket].append(
                {
                    "owner_ref": reference,
                    "json_pointer": json_pointer,
                    "semantic_field": semantic_field,
                    "value": deep_thaw(value),
                    "retrieval_handle": (
                        f"{reference['kind']}:{reference['identity']}@"
                        f"{reference['revision']}"
                    ),
                }
            )

        for (kind, _identity), owner in sorted(current_owners.items()):
            document = owner["document"]
            if kind == "branch":
                for index, value in enumerate(document["revival_conditions"]):
                    append(
                        "revival",
                        owner,
                        json_pointer=f"/revival_conditions/{index}",
                        semantic_field="revival_conditions",
                        value=value,
                    )
                for field in (
                    "composition_interfaces",
                    "recombination_interfaces",
                ):
                    for index, value in enumerate(document[field]):
                        append(
                            "recombination",
                            owner,
                            json_pointer=f"/{field}/{index}",
                            semantic_field=field,
                            value=value,
                        )
            elif kind == "strategy":
                for bucket, field in (
                    ("revival", "revival_conditions"),
                    ("reconsideration", "reconsideration_conditions"),
                    ("reversal", "reversal_conditions"),
                ):
                    for index, value in enumerate(document[field]):
                        append(
                            bucket,
                            owner,
                            json_pointer=f"/{field}/{index}",
                            semantic_field=field,
                            value=value,
                        )
            elif kind == "candidate":
                for field in (
                    "obligations",
                    "gaps",
                    "objections",
                    "circularity_risks",
                ):
                    for index, value in enumerate(document.get(field, ())):
                        append(
                            "unresolved",
                            owner,
                            json_pointer=f"/{field}/{index}",
                            semantic_field=field,
                            value=value,
                        )
                for index, value in enumerate(document.get("genealogy", ())):
                    if value["relation"] == "recombines":
                        append(
                            "recombination",
                            owner,
                            json_pointer=f"/genealogy/{index}",
                            semantic_field="genealogy",
                            value=value,
                        )
            elif kind == "context":
                for index, value in enumerate(document["known_omissions"]):
                    append(
                        "unresolved",
                        owner,
                        json_pointer=f"/known_omissions/{index}",
                        semantic_field="known_omissions",
                        value=value,
                    )

        for pointer in checkpoint_unresolved:
            owner_ref = pointer["owner_ref"]
            owner = self._read_recovery_owner_revision(
                kind=str(owner_ref["kind"]),
                identity=str(owner_ref["identity"]),
                revision=int(owner_ref["revision"]),
            )
            if (
                owner["mission_id"] != self._mission_id
                or owner["reference"] != owner_ref
            ):
                raise WorkspaceIntegrityError(
                    "checkpoint unresolved pointer owner drifted"
                )
            json_pointer = str(pointer["json_pointer"])
            if not json_pointer.startswith("/"):
                raise WorkspaceIntegrityError(
                    "checkpoint unresolved pointer is not absolute"
                )
            pointed: Any = owner["document"]
            tokens = json_pointer[1:].split("/")
            try:
                for encoded in tokens:
                    token = encoded.replace("~1", "/").replace("~0", "~")
                    pointed = (
                        pointed[int(token)]
                        if isinstance(pointed, (list, tuple))
                        else pointed[token]
                    )
            except (KeyError, IndexError, TypeError, ValueError) as exc:
                raise WorkspaceIntegrityError(
                    "checkpoint unresolved pointer no longer resolves"
                ) from exc
            append(
                "unresolved",
                owner,
                json_pointer=json_pointer,
                semantic_field=(
                    tokens[0].replace("~1", "/").replace("~0", "~")
                ),
                value=pointed,
            )
        deduplicated: dict[str, list[Mapping[str, Any]]] = {}
        for bucket, values in result.items():
            seen: set[bytes] = set()
            deduplicated[bucket] = []
            for value in values:
                encoded = canonical_json_bytes(value)
                if encoded in seen:
                    continue
                seen.add(encoded)
                deduplicated[bucket].append(value)
        return deduplicated

    @staticmethod
    def _compact_latest_executive_epoch(
        epoch_chain: Any,
    ) -> Mapping[str, Any] | None:
        if epoch_chain is None:
            return None
        if not epoch_chain:
            raise WorkspaceIntegrityError(
                "latest Executive Epoch read returned an empty chain"
            )
        authorized = epoch_chain[0]
        bound = next(
            (item for item in epoch_chain if item["event_kind"] == "bound"),
            None,
        )
        latest = epoch_chain[-1]
        state = str(latest["event_kind"])
        return {
            "executive_epoch_id": str(authorized["executive_epoch_id"]),
            "state": state,
            "goal_thread_id": (
                None
                if bound is None
                else str(bound["event"]["goal_thread_id"])
            ),
            "last_event_project_commit": int(latest["project_commit_no"]),
            "checkpoint_ref": (
                deep_thaw(latest["event"]["checkpoint_ref"])
                if state == "checkpointed"
                else None
            ),
            "reconciliation": (
                deep_thaw(latest["event"]["reconciliation"])
                if state == "failed_before_checkpoint"
                else None
            ),
        }

    def reconstruct(self) -> Mapping[str, Any]:
        """Compose one factual, purpose-shaped recovery opening from one snapshot."""

        with self._store.direct_recovery_read_scope():
            checkpoint_row = self._store.read_continuation_checkpoint(
                latest_mission_id=self._mission_id
            )
            cut_project_commit = (
                None
                if checkpoint_row is None
                else int(checkpoint_row["project_commit_no"])
            )
            facts = self._store.read_direct_recovery_facts(
                cut_project_commit=cut_project_commit
            )
            observed_project_commit = int(facts["observed_project_commit"])
            if facts["cut_project_commit"] != cut_project_commit:
                raise WorkspaceIntegrityError(
                    "direct recovery facts changed their checkpoint cut"
                )

            checkpoint_cut = None
            checkpoint_pending: set[tuple[str, int]] = set()
            checkpoint_unresolved: Any = ()
            if checkpoint_row is not None:
                checkpoint_document = checkpoint_row["document"]
                if (
                    checkpoint_row["mission_id"] != self._mission_id
                    or checkpoint_document.get("project_commit")
                    != cut_project_commit
                    or checkpoint_document.get("checkpoint_id")
                    != checkpoint_row["checkpoint_id"]
                    or checkpoint_document.get("authoring_epoch_id")
                    != checkpoint_row["executive_epoch_id"]
                ):
                    raise WorkspaceIntegrityError(
                        "latest checkpoint identity or factual cut drifted"
                    )
                checkpoint_pending = {
                    (
                        str(item["capture_id"]),
                        int(item["artifact_ordinal"]),
                    )
                    for item in checkpoint_document["pending_capture_locators"]
                }
                checkpoint_unresolved = checkpoint_document[
                    "unresolved_pointers"
                ]
                checkpoint_cut = {
                    "reference": {
                        "checkpoint_id": str(checkpoint_row["checkpoint_id"]),
                        "payload_sha256": str(checkpoint_row["payload_digest"]),
                    },
                    "document": deep_thaw(checkpoint_document),
                }

            current_owners: dict[tuple[str, str], Mapping[str, Any]] = {}
            owner_delta_material: list[
                tuple[str, str, str, Mapping[str, Any] | None, Mapping[str, Any]]
            ] = []
            for history in facts["head_history"]:
                kind = str(history["kind"])
                identity = str(history["identity"])
                current_revision = int(history["current_revision"])
                current = self._read_recovery_owner_revision(
                    kind=kind,
                    identity=identity,
                    revision=current_revision,
                )
                if current["mission_id"] != self._mission_id:
                    continue
                key = (kind, identity)
                if key in current_owners:
                    raise WorkspaceIntegrityError(
                        "direct recovery enumerated a duplicate current owner"
                    )
                current_owners[key] = current
                revisions = {
                    int(item["revision"]): int(item["project_commit"])
                    for item in history["revisions"]
                }
                if current_revision not in revisions:
                    raise WorkspaceIntegrityError(
                        "direct recovery current owner lacks a journal origin"
                    )
                at_cut_revision = history["at_cut_revision"]
                if at_cut_revision is None:
                    before_reference = None
                    relation = (
                        "no_prior_cut"
                        if cut_project_commit is None
                        else "new"
                    )
                else:
                    at_cut_revision = int(at_cut_revision)
                    if (
                        at_cut_revision not in revisions
                        or at_cut_revision > current_revision
                    ):
                        raise WorkspaceIntegrityError(
                            "direct recovery owner cut revision is invalid"
                        )
                    cut_owner = self._read_recovery_owner_revision(
                        kind=kind,
                        identity=identity,
                        revision=at_cut_revision,
                    )
                    if cut_owner["mission_id"] != self._mission_id:
                        raise WorkspaceIntegrityError(
                            "direct recovery owner crossed its Mission boundary"
                        )
                    before_reference = deep_thaw(cut_owner["reference"])
                    relation = (
                        "unchanged"
                        if at_cut_revision == current_revision
                        else "advanced"
                    )
                owner_delta_material.append(
                    (
                        kind,
                        identity,
                        relation,
                        before_reference,
                        current,
                    )
                )

            mission_owner = current_owners.get(("mission", self._mission_id))
            if mission_owner is None:
                raise WorkspaceIntegrityError(
                    "current Mission head disappeared during recovery"
                )

            strategy = read_mission_strategy_head(
                self._store, mission_id=self._mission_id
            )
            branches = list_mission_branch_heads(
                self._store, mission_id=self._mission_id
            )
            strategy_key = (
                "strategy",
                str(strategy.record.document["strategy_id"]),
            )
            strategy_owner = current_owners.get(strategy_key)
            if strategy_owner is None or strategy_owner["reference"] != (
                strategy.to_reference()
            ):
                raise WorkspaceIntegrityError(
                    "current Strategy differs from direct recovery head history"
                )
            for branch in branches:
                branch_key = (
                    "branch",
                    str(branch.record.document["branch_id"]),
                )
                branch_owner = current_owners.get(branch_key)
                if branch_owner is None or branch_owner["reference"] != (
                    branch.to_reference()
                ):
                    raise WorkspaceIntegrityError(
                        "current Branch differs from direct recovery head history"
                    )

            incorporated = {
                canonical_json_bytes(item)
                for item in self._exact_references_in(strategy.record.document)
            }
            frontier_refs = [
                deep_thaw(branch.to_reference()) for branch in branches
            ] + [
                deep_thaw(owner["reference"])
                for (kind, _identity), owner in current_owners.items()
                if kind == "candidate"
            ]
            unincorporated = [
                item
                for item in frontier_refs
                if canonical_json_bytes(item) not in incorporated
            ]
            opportunity_portfolio = deep_thaw(
                derive_opportunity_portfolio(
                    strategy=strategy,
                    branch_heads=branches,
                    unincorporated_owner_refs=unincorporated,
                )
            )
            decision_connections = self._recovery_decision_connections_by_owner(
                current_owners
            )
            owner_deltas = [
                {
                    "before_reference": before_reference,
                    "current_reference": deep_thaw(current["reference"]),
                    "relation": relation,
                    "retrieval_handle": (
                        f"{kind}:{identity}@{current['reference']['revision']}"
                    ),
                    "decision_connections": decision_connections[(kind, identity)],
                    "summary": self._recovery_owner_summary(current),
                }
                for (
                    kind,
                    identity,
                    relation,
                    before_reference,
                    current,
                ) in owner_delta_material
            ]

            current_pending = {
                (str(item["capture_id"]), int(item["artifact_ordinal"]))
                for item in self._pending_capture_locators()
            }
            capture_rows = tuple(
                self._store.list_mission_raw_captures(self._mission_id)
            )
            capture_origins = {
                str(item["capture_id"]): item
                for item in facts["raw_capture_origins"]
                if item["mission_id"] == self._mission_id
            }
            if len(capture_origins) != sum(
                item["mission_id"] == self._mission_id
                for item in facts["raw_capture_origins"]
            ) or set(capture_origins) != {
                str(item["record"]["capture_id"]) for item in capture_rows
            }:
                raise WorkspaceIntegrityError(
                    "direct recovery raw Capture inventory differs from journal origins"
                )

            raw_captures: list[Mapping[str, Any]] = []
            artifact_keys: set[tuple[str, int]] = set()
            artifacts_at_cut: set[tuple[str, int]] = set()
            terminal_by_epoch: dict[str, Mapping[str, Any]] = {}
            for terminal in facts["terminal_epochs"]:
                if terminal["mission_id"] != self._mission_id:
                    continue
                epoch_id = str(terminal["executive_epoch_id"])
                if epoch_id in terminal_by_epoch:
                    raise WorkspaceIntegrityError(
                        "direct recovery found multiple terminal facts for one epoch"
                    )
                terminal_by_epoch[epoch_id] = terminal
            for capture in capture_rows:
                record = capture["record"]
                capture_id = str(record["capture_id"])
                origin = capture_origins[capture_id]
                origin_commit = int(origin["project_commit"])
                if (
                    record["project_id"] != self._store.project_id
                    or record["mission_id"] != self._mission_id
                    or record["executive_epoch_id"]
                    != origin["executive_epoch_id"]
                    or record["capture_kind"] != origin["capture_kind"]
                    or origin_commit > observed_project_commit
                ):
                    raise WorkspaceIntegrityError(
                        "direct recovery raw Capture descriptor drifted from its origin"
                    )
                bound_epoch_id = record["executive_epoch_id"]
                if bound_epoch_id is None:
                    late_classification = "unbound_to_epoch"
                else:
                    terminal = terminal_by_epoch.get(str(bound_epoch_id))
                    if terminal is None:
                        late_classification = "epoch_not_terminal"
                    elif origin_commit <= int(terminal["project_commit"]):
                        late_classification = "at_or_before_terminal"
                    elif terminal["terminal_kind"] == "checkpointed":
                        late_classification = "after_checkpoint_terminal"
                    elif terminal["terminal_kind"] == "failed_before_checkpoint":
                        late_classification = "after_failed_terminal"
                    else:  # pragma: no cover - Store closes the terminal enum
                        raise WorkspaceIntegrityError(
                            "direct recovery found an unsupported epoch terminal fact"
                        )
                projected_artifacts: list[Mapping[str, Any]] = []
                for artifact in capture["artifacts"]:
                    ordinal = int(artifact["ordinal"])
                    key = (capture_id, ordinal)
                    if key in artifact_keys:
                        raise WorkspaceIntegrityError(
                            "direct recovery raw Capture artifact identity is duplicated"
                        )
                    artifact_keys.add(key)
                    existed_at_cut = (
                        cut_project_commit is not None
                        and origin_commit <= cut_project_commit
                    )
                    if existed_at_cut:
                        artifacts_at_cut.add(key)
                    projected_artifacts.append(
                        {
                            "ordinal": ordinal,
                            "role": str(artifact["role"]),
                            "logical_name": str(artifact["logical_name"]),
                            "blob_sha256": str(artifact["blob_sha256"]),
                            "retrieval_handle": (
                                f"capture-artifact:{capture_id}#{ordinal}"
                            ),
                            "pending_at_cut": (
                                None
                                if not existed_at_cut
                                else key in checkpoint_pending
                            ),
                            "pending_current": key in current_pending,
                        }
                    )
                raw_captures.append(
                    {
                        "capture_id": capture_id,
                        "capture_kind": str(record["capture_kind"]),
                        "executive_epoch_id": record["executive_epoch_id"],
                        "observation_id": str(record["observation_id"]),
                        "assignment_id": str(record["assignment_id"]),
                        "project_commit": origin_commit,
                        "retrieval_handle": f"capture:{capture_id}",
                        "late_classification": late_classification,
                        "artifacts": projected_artifacts,
                    }
                )
            if (
                not checkpoint_pending.issubset(artifacts_at_cut)
                or not current_pending.issubset(artifact_keys)
            ):
                raise WorkspaceIntegrityError(
                    "direct recovery pending Capture scope is absent from custody"
                )

            post_cut_transitions = [
                {
                    "project_commit": int(item["project_commit"]),
                    "command_kind": str(item["command_kind"]),
                    "changed_owner_refs": [
                        deep_thaw(change) for change in item["head_changes"]
                    ],
                    "evidence_head_advances": [
                        deep_thaw(change)
                        for change in item["evidence_head_advances"]
                    ],
                    "auxiliary_facts": [
                        deep_thaw(write) for write in item["auxiliary_writes"]
                    ],
                }
                for item in facts["post_cut_transitions"]
            ]
            epoch_chain = self._store.read_latest_executive_epoch_events(
                self._mission_id
            )

            return {
                "schema_version": (
                    "mathematical_research.direct_mission_reconstruction.v2"
                ),
                "project_id": self._store.project_id,
                "mission_id": self._mission_id,
                "observed_project_commit": observed_project_commit,
                "recovery_opening": {
                    "cut": checkpoint_cut,
                    "owner_deltas": owner_deltas,
                    "hooks": self._recovery_authored_hooks(
                        current_owners,
                        checkpoint_unresolved=checkpoint_unresolved,
                    ),
                    "opportunity_portfolio": opportunity_portfolio,
                    "raw_captures": raw_captures,
                    "post_cut_transitions": post_cut_transitions,
                },
                "latest_executive_epoch": (
                    self._compact_latest_executive_epoch(epoch_chain)
                ),
            }

    def authorize_executive_epoch_from_owner(
        self,
        binding: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Authorize one direct epoch before any Goal/thread is created."""

        if not isinstance(binding, Mapping) or binding:
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "direct epoch authorization carries no caller-authored fields.",
            )
        mission = self._require_mission()
        _validated_successor_mission_contract(mission)
        if mission["lifecycle"] != "active" or mission["effective"] is not True:
            raise StaleCommandError("cannot authorize an epoch for a fenced Mission")
        active = self._store.read_active_executive_epoch(self._mission_id)
        if active is not None:
            return {
                "executive_epoch_id": active[0]["executive_epoch_id"],
                "state": str(active[-1]["event_kind"]),
            }

        mission_mapping, _dependency = self._resolve_owner_selector(
            {"id": self._record_id("mission", self._mission_id)}
        )
        mission_root = owner_revision_ref_from_mapping(mission_mapping)
        predecessor_row = self._store.read_continuation_checkpoint(
            latest_mission_id=self._mission_id
        )
        predecessor_checkpoint = (
            None
            if predecessor_row is None
            else {
                "checkpoint_id": predecessor_row["checkpoint_id"],
                "payload_sha256": predecessor_row["payload_digest"],
            }
        )
        latest = self._store.read_latest_executive_epoch_events(
            self._mission_id
        )
        prior_terminal_row_digest = None if latest is None else latest[-1]["row_digest"]
        executive_epoch_id = "epoch:" + hashlib.sha256(
            canonical_json_bytes(
                {
                    "mission_root": mission_root.to_mapping(),
                    "predecessor_checkpoint": predecessor_checkpoint,
                    "prior_terminal_row_digest": prior_terminal_row_digest,
                }
            )
        ).hexdigest()
        event = prepare_direct_executive_epoch_authorized_event(
            executive_epoch_id=executive_epoch_id,
            mission_root=mission_root,
            predecessor_checkpoint=predecessor_checkpoint,
        )
        metadata = self._store.read_metadata()
        self._store.authorize_executive_epoch(
            mission_id=self._mission_id,
            executive_epoch_id=executive_epoch_id,
            event=event,
            lease=self._writer_lease(),
            command_id="host-authorize-epoch:" + event.digest_sha256,
            actor=_ACTOR,
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        return {
            "executive_epoch_id": executive_epoch_id,
            "state": "authorized",
        }

    def bind_executive_epoch_from_owner(
        self,
        binding: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Bind one already-authorized epoch to its materialized Goal/thread."""

        expected_keys = {"executiveEpochId", "rootThreadId", "workspaceRoot"}
        if not isinstance(binding, Mapping) or set(binding) != expected_keys:
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "direct epoch binding has the wrong closed shape.",
            )
        epoch_id = _require_text(binding["executiveEpochId"], "executiveEpochId")
        goal_thread_id = _require_text(binding["rootThreadId"], "rootThreadId")
        workspace_text = _require_text(binding["workspaceRoot"], "workspaceRoot")
        supplied_workspace = Path(workspace_text)
        if not supplied_workspace.is_absolute():
            raise MissionInterfaceError(
                "mission_host_bridge_binding_mismatch",
                "Goal workspaceRoot must be an absolute path.",
            )
        try:
            resolved_workspace = supplied_workspace.resolve(strict=True)
        except OSError as exc:
            raise MissionInterfaceError(
                "mission_host_bridge_binding_mismatch",
                "Goal workspaceRoot does not resolve to an existing directory.",
            ) from exc
        if not resolved_workspace.is_dir():
            raise MissionInterfaceError(
                "mission_host_bridge_binding_mismatch",
                "Goal workspaceRoot is not a directory.",
            )
        if resolved_workspace == self.workspace_root.resolve(strict=True):
            raise MissionInterfaceError(
                "mission_host_bridge_binding_mismatch",
                "Goal workspaceRoot must remain distinct from the Mission workspace.",
            )
        workspace_root = str(resolved_workspace)
        chain = self._store.read_executive_epoch_events(
            executive_epoch_id=epoch_id,
            mission_id=self._mission_id,
        )
        if not chain:
            raise StaleCommandError("Executive Epoch authorization is absent")
        if len(chain) == 2 and chain[-1]["event_kind"] == "bound":
            document = chain[-1]["event"]
            if (
                document["goal_thread_id"] != goal_thread_id
                or document["workspace_root"] != workspace_root
            ):
                raise StaleCommandError(
                    "Host binding replay differs from the durable bound event"
                )
        elif len(chain) == 1 and chain[0]["event_kind"] == "authorized":
            event = prepare_direct_executive_epoch_bound_event(
                executive_epoch_id=epoch_id,
                mission_id=self._mission_id,
                goal_thread_id=goal_thread_id,
                workspace_root=workspace_root,
            )
            metadata = self._store.read_metadata()
            self._store.bind_executive_epoch(
                mission_id=self._mission_id,
                executive_epoch_id=epoch_id,
                event=event,
                expected_event_ordinal=int(chain[0]["event_ordinal"]),
                expected_event_digest=str(chain[0]["event_digest"]),
                lease=self._writer_lease(),
                command_id="host-bind-epoch:" + event.digest_sha256,
                actor=_ACTOR,
                expected_canonical_authority_digest=str(
                    metadata["canonical_authority_digest"]
                ),
            )
        else:
            raise StaleCommandError(
                "Executive Epoch is already terminal or has an invalid binding chain"
            )
        authority = self._direct_epoch_authority(epoch_id)
        if authority is None:
            raise WorkspaceIntegrityError(
                "bound Executive Epoch did not reissue direct authority"
            )
        return {
            "executive_epoch_id": authority.executive_epoch_id,
            "state": "bound",
        }

    def record_direct_failed_executive_epoch_from_owner(
        self,
        binding: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Record one reconciled failed-before-checkpoint terminal fact."""

        if not isinstance(binding, Mapping) or set(binding) != {
            "executiveEpochId",
            "reconciliation",
        }:
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "failed direct epoch binding has the wrong closed shape.",
            )
        epoch_id = _require_text(binding["executiveEpochId"], "executiveEpochId")
        reconciliation = binding["reconciliation"]
        if (
            not isinstance(reconciliation, Mapping)
            or set(reconciliation) != {"stage", "failure_reason"}
            or reconciliation["stage"] not in {"authorization_only", "goal_runtime"}
            or not isinstance(reconciliation["failure_reason"], str)
            or not reconciliation["failure_reason"].strip()
        ):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "failed direct epoch requires an exact factual stage and reason.",
            )
        chain = self._store.read_executive_epoch_events(
            executive_epoch_id=epoch_id,
            mission_id=self._mission_id,
        )
        if not chain:
            raise StaleCommandError("Executive Epoch authorization is absent")
        if chain[-1]["event_kind"] == "failed_before_checkpoint":
            if deep_thaw(chain[-1]["event"]["reconciliation"]) != deep_thaw(
                reconciliation
            ):
                raise StaleCommandError(
                    "failed Executive Epoch replay differs from durable reconciliation"
                )
        elif chain[-1]["event_kind"] in {"authorized", "bound"}:
            event = prepare_direct_executive_epoch_failed_before_checkpoint_event(
                executive_epoch_id=epoch_id,
                mission_id=self._mission_id,
                reconciliation=reconciliation,
            )
            metadata = self._store.read_metadata()
            self._store.fail_executive_epoch_before_checkpoint(
                mission_id=self._mission_id,
                executive_epoch_id=epoch_id,
                event=event,
                expected_event_ordinal=int(chain[-1]["event_ordinal"]),
                expected_event_digest=str(chain[-1]["event_digest"]),
                lease=self._writer_lease(),
                command_id="host-fail-epoch:" + event.digest_sha256,
                actor=_ACTOR,
                expected_canonical_authority_digest=str(
                    metadata["canonical_authority_digest"]
                ),
            )
        else:
            raise StaleCommandError(
                "checkpointed Executive Epoch cannot become failed-before-checkpoint"
            )
        return {
            "executive_epoch_id": epoch_id,
            "state": "failed_before_checkpoint",
        }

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

        chain = self._store.read_executive_epoch_events_by_goal_thread(
            mission_id=self._mission_id,
            goal_thread_id=_require_text(root_thread_id, "root_thread_id"),
        )
        if chain is None:
            raise MissionInterfaceError(
                "mission_host_bridge_binding_mismatch",
                "native observation root has no historical direct Executive Epoch.",
            )
        return str(chain[0]["executive_epoch_id"])

    def capture_native_material_observation(
        self,
        observation: Mapping[str, Any],
        *,
        executive_epoch_id: str,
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
        historical_epoch_id = self._executive_epoch_id_for_root_thread(
            root_thread_id
        )
        if historical_epoch_id != _require_text(
            executive_epoch_id, "executive_epoch_id"
        ):
            raise MissionInterfaceError(
                "mission_host_bridge_binding_mismatch",
                "native observation Epoch differs from its historical Goal binding.",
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

    def fence_mission_from_owner(
        self,
        context: Mapping[str, Any],
        *,
        executive_epoch_id: str,
    ) -> Mapping[str, Any]:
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
        epoch_id = _require_text(executive_epoch_id, "executive_epoch_id")
        goal_thread_id = _require_text(context["threadId"], "threadId")
        chain = self._store.read_executive_epoch_events(
            executive_epoch_id=epoch_id,
            mission_id=self._mission_id,
        )
        bound = [item for item in chain if item["event_kind"] == "bound"]
        if (
            len(bound) != 1
            or bound[0]["event"].get("goal_thread_id") != goal_thread_id
            or not chain
            or chain[-1]["event_kind"] not in {"bound", "failed_before_checkpoint"}
        ):
            raise StaleCommandError(
                "Mission fence Goal thread differs from the durable Executive Epoch binding"
            )
        current = self._store.get_head(
            TypedWorkspaceId(IdentityKind.MISSION, self._mission_id)
        )
        if current is None or current.payload.get("mission_id") != self._mission_id:
            raise WorkspaceIntegrityError("current Mission owner is absent")
        mission = deep_thaw(current.payload)
        command_id = "host-mission-fence:" + hashlib.sha256(
            canonical_json_bytes(
                {
                    "mission_id": self._mission_id,
                    "reason": context["reason"],
                    "thread_id": goal_thread_id,
                }
            )
        ).hexdigest()
        if mission["fence_reason"] == MissionFenceReason.REVOKED.value:
            return {
                "mission_id": self._mission_id,
                "state": "fenced",
            }
        fenced_mission = direct_mission_fence_successor(
            mission,
            fenced_at=effective_at,
        )
        metadata = self._store.read_metadata()
        self._store.fence_mission_revision(
            executive_epoch_id=epoch_id,
            mission_id=self._mission_id,
            payload=fenced_mission,
            expected_head_revision=current.reference.revision,
            expected_head_payload_digest=current.payload_digest,
            lease=self._writer_lease(),
            command_id=command_id,
            actor=_ACTOR,
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
        )
        return {
            "mission_id": self._mission_id,
            "state": "fenced",
        }

__all__ = [
    "MISSION_INTERFACE_STABILITY",
    "MissionInterface",
    "MissionInterfaceError",
    "MissionInterfaceUnavailable",
]
