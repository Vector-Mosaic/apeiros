"""Single experimental Codex-facing application boundary for RH Mission state.

This facade composes Mathematical Research domain owners.  It owns no
mathematical policy, persistence, process lifecycle, prompt generation, or
authority issuance.  Operations whose required owner primitive does not yet
exist fail closed with an explicit preactivation blocker.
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
    commit_native_context_judgment,
    issue_executive_context_source,
    issue_native_context_judgment,
    issue_native_context_panorama,
    parse_native_context_handle,
    read_native_context_judgment,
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
    commit_captured_native_material,
    commit_native_material_interpretation,
    prepare_captured_native_material,
    prepare_native_material_interpretation,
    read_native_material_lineage,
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
from .json_support import canonical_json_bytes
from .research_model import CanonicalStateSnapshot, OperationResult, deep_thaw
from .research_projections import project_autonomous_context
from .workspace_paths import (
    WorkspacePaths,
    attest_current_principal,
    stable_principal_owner_binding,
)
from .workspace_schema import IdentityKind, RevisionRef, TypedWorkspaceId
from .workspace_store import (
    StaleCommandError,
    WorkspaceIntegrityError,
    WorkspaceStore,
)


MISSION_INTERFACE_STABILITY = "experimental_preactivation"
MISSION_SEMANTIC_PREVIEW_SCHEMA_VERSION = (
    "mathematical_research.mission_semantic_preview.v1"
)
GATE_A_CAUSAL_GRAPH_SCHEMA_VERSION = (
    "mathematical_research.gate_a_candidate_causal_graph.v1"
)
GATE_A_SEMANTIC_REVIEW_MANIFEST_SCHEMA_VERSION = (
    "mathematical_research.gate_a_semantic_review_manifest.v1"
)

_Clock = Callable[[], datetime]

_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_ACTOR = "coordinating-codex"
_DISPOSABLE_BOOTSTRAP_ACTOR = "rh-mission-qualification-bootstrap"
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
    """The requested path is intentionally unavailable before Gate A."""


def _serialize_continuity_entry(entry: Any) -> dict[str, Any]:
    entry.verify_issued()
    return {
        "entry_kind": entry.entry_kind,
        "executive_epoch_id": entry.executive_epoch_id,
        "document_sha256": entry.document_sha256,
        "document": deep_thaw(entry.record.document),
        "evidence_id": entry.evidence_id,
        "evidence_revision": entry.evidence_revision,
        "evidence_payload_digest": entry.evidence_payload_digest,
        "closure_id": entry.closure_id,
        "closure_digest": entry.closure_digest,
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
    def initialize_disposable(
        cls,
        workspace_root: str | Path,
        *,
        project_id: str,
        mission_id: str,
        canonical_snapshot: CanonicalStateSnapshot,
        mission_bundle: MissionBundle,
        command_id: str,
    ) -> "MissionInterface":
        """Qualification-only genesis from exact caller-supplied owner values.

        This method invents no Mission content and cannot activate a production
        Mission.  It only composes the existing generic Mission-runtime
        initializer and empty-topology bootstrap seam.
        """

        if type(canonical_snapshot) is not CanonicalStateSnapshot:
            raise TypeError(
                "disposable initialization requires an exact CanonicalStateSnapshot"
            )
        canonical_snapshot.verify_issued()
        if type(mission_bundle) is not MissionBundle:
            raise TypeError("disposable initialization requires an exact MissionBundle")
        validated = validate_mission_bundle(deep_thaw(mission_bundle.document))
        if (
            not validated.ok
            or validated.value is None
            or validated.value.digest_sha256 != mission_bundle.digest_sha256
        ):
            raise MissionInterfaceError(
                "mission_interface_seed_invalid",
                "Caller-supplied Mission seed is not one exact validated MissionBundle.",
            )
        _require_text(project_id, "project_id")
        _require_text(mission_id, "mission_id")
        command_id = _require_text(command_id, "command_id")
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
        ):
            raise MissionInterfaceError(
                "mission_interface_seed_invalid",
                "Caller-supplied Mission seed does not contain the exact active project/Mission identity.",
            )
        runtime = _authorization_runtime_snapshot(
            mission_bundle.document,
            mission_id=mission_id,
            evaluated_at=_host_utc_now(),
        )
        if not runtime["valid_now"]:
            raise MissionInterfaceError(
                "mission_authorization_expired",
                "Disposable Mission seed authorization is expired at trusted host time.",
            )

        paths = WorkspacePaths.from_root(workspace_root)
        attestation = attest_current_principal()
        store = WorkspaceStore.initialize_mission_runtime(
            paths,
            project_id=project_id,
            canonical_snapshot=canonical_snapshot,
            actor=_DISPOSABLE_BOOTSTRAP_ACTOR,
        )
        metadata = store.read_metadata()
        preconditions = {
            "expected_project_commit": int(metadata["current_project_commit"]),
            "expected_root_digest": str(metadata["current_root_digest"]),
            "expected_canonical_authority_digest": str(
                metadata["canonical_authority_digest"]
            ),
        }
        lease = store.claim_writer(
            owner=stable_principal_owner_binding(attestation),
            creation_basis="qualification-only-rh-mission-disposable-genesis",
            **preconditions,
        )
        metadata = store.read_metadata()
        store.persist_mission_runtime_bundle(
            mission_bundle,
            lease=lease,
            command_id=command_id,
            actor=_DISPOSABLE_BOOTSTRAP_ACTOR,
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
            "codex_process_liveness": "external_not_integrated_gate_a",
            "owner_operations": {
                "mission_projection": {"available": True, "effect": "read_only"},
                "status": {"available": True, "effect": "read_only"},
                "current_epoch": {"available": True, "effect": "read_only"},
                "read_evidence": {"available": True, "effect": "read_only"},
                "checkpoint_reference": {
                    "available": True,
                    "effect": "read_only",
                },
                "initialize_disposable": {
                    "available": True,
                    "effect": "qualification_only_disposable_genesis",
                },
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
                "build_semantic_review_manifest_from_owner": {
                    "available": True,
                    "effect": "read_only_owner_projection",
                },
            },
            "missing_owner_primitives": [
                "durable holds have no versioned checkpoint-reference owner"
            ],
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
                "contract_sha256",
                "would_effect",
                "semantic_request_sha256",
                "owner_state_sha256",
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
                "contract_sha256": {
                    "const": project_operation_capabilities()["contract_sha256"]
                },
                "would_effect": {"type": "string", "minLength": 1},
                "semantic_request_sha256": {
                    "type": "string",
                    "pattern": "^[0-9a-f]{64}$",
                },
                "owner_state_sha256": {
                    "type": "string",
                    "pattern": "^[0-9a-f]{64}$",
                },
                "canonical_effect": {"const": "none"},
                "public_effect": {"const": "none"},
                "provider_effect": {"const": "none"},
            },
        }

    def _writer_lease(self) -> Any:
        self._require_live_authorization()
        lease = self._store.reissue_writer_lease(attest_current_principal())
        self._require_live_authorization()
        return lease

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

    def _authorization_runtime(self, snapshot: Any | None = None) -> Mapping[str, Any]:
        selected = self._snapshot() if snapshot is None else snapshot
        return _authorization_runtime_snapshot(
            selected.mission_bundle.document,
            mission_id=self._mission_id,
            evaluated_at=self._clock(),
        )

    def _require_live_authorization(self, snapshot: Any | None = None) -> Mapping[str, Any]:
        runtime = self._authorization_runtime(snapshot)
        if not runtime["valid_now"]:
            expired = ", ".join(runtime["expired_authorization_ids"])
            raise MissionInterfaceError(
                "mission_authorization_expired",
                f"Mission authorization is expired at trusted host time: {expired}.",
            )
        return runtime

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

    def expected_state(self) -> Mapping[str, Any]:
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

    def mission_projection(self) -> Mapping[str, Any]:
        snapshot = self._snapshot()
        mission = self._require_mission(snapshot)
        authorization_runtime = self._authorization_runtime(snapshot)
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
        expected_state = self.expected_state()
        if (
            expected_state["project_commit"] != snapshot.project_commit
            or expected_state["root_digest"] != snapshot.root_digest
            or expected_state["canonical_authority_digest"]
            != snapshot.canonical_authority_digest
        ):
            raise StaleCommandError(
                "Mission state changed while constructing its projection"
            )
        return {
            "schema_version": "mathematical_research.mission_projection.v1",
            "stability": MISSION_INTERFACE_STABILITY,
            "project_id": snapshot.project_id,
            "mission": deep_thaw(mission),
            "authorization": deep_thaw(authorizations[0]),
            "authorization_runtime": deep_thaw(authorization_runtime),
            "branches": branches,
            "strategies": strategies,
            "current_epoch_objective": (
                epoch_document.get("objective") if epoch_document else None
            ),
            "current_epoch_non_goals": (
                epoch_document.get("non_goals") if epoch_document else None
            ),
            "mission_bundle_sha256": snapshot.mission_bundle.digest_sha256,
            "expected_state": expected_state,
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
                "authority_sha256": None,
                "canonical_effect": "none",
            }
        latest = self._latest_continuity()
        if latest is None:
            return {
                "state": "not_opened",
                "entry": None,
                "authority_sha256": None,
                "canonical_effect": "none",
            }
        serialized = _serialize_continuity_entry(latest)
        if latest.entry_kind != "executive_epoch" or latest.record.document[
            "opening_disposition"
        ] == "stop":
            return {
                "state": "closed",
                "entry": serialized,
                "authority_sha256": None,
                "canonical_effect": "none",
            }
        authority = read_current_executive_epoch_authority(
            self._store,
            cas=self._cas,
            mission_id=self._mission_id,
        )
        return {
            "state": "open",
            "entry": serialized,
            "authority_sha256": authority.authority_sha256,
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
        authorization_runtime = self._authorization_runtime(snapshot)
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
        expected_state = self.expected_state()
        if (
            expected_state["project_commit"] != snapshot.project_commit
            or expected_state["root_digest"] != snapshot.root_digest
            or expected_state["canonical_authority_digest"]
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
            "authorization_runtime": deep_thaw(authorization_runtime),
            "expected_state": expected_state,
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
            "codex_process_liveness": "external_not_integrated_gate_a",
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
            "closure": verified.closure.manifest.to_payload(),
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

    def checkpoint_reference(
        self,
        *,
        kind: str,
        identity: str,
        revision: int | None = None,
    ) -> Mapping[str, Any]:
        before = self.expected_state()
        reference = prepare_checkpoint_reference(
            self._store,
            cas=self._cas,
            mission_id=self._mission_id,
            kind=_require_text(kind, "kind"),
            identity=_require_text(identity, "identity"),
            revision=revision,
        )
        after = self.expected_state()
        if before != after:
            raise StaleCommandError(
                "Mission state changed while preparing a checkpoint reference"
            )
        return {
            "schema_version": "mathematical_research.checkpoint_reference_read.v1",
            "reference": deep_thaw(reference),
            "expected_state": after,
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }

    @staticmethod
    def _readable_panorama_items(document: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        """Project only owner-issued handled capsules, never an exhaustive archive dump."""

        found: dict[str, Mapping[str, Any]] = {}

        def visit(value: Any) -> None:
            if isinstance(value, Mapping):
                handle = value.get("handle")
                if isinstance(handle, str) and handle not in found:
                    content = value.get("record", value)
                    identity = value.get("identity", value.get("observation_id", handle))
                    found[handle] = {
                        "handle": handle,
                        "kind": str(value.get("kind", "research_material")),
                        "title": str(identity),
                        "readable_content": canonical_json_bytes(content).decode("utf-8"),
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
    def _result_handle(
        kind: str,
        identity: str,
        revision: int,
        payload_sha256: str,
    ) -> str:
        return render_native_context_handle(
            {
                "kind": kind,
                "identity": identity,
                "revision": revision,
                "payload_sha256": payload_sha256,
            }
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
        self._require_live_authorization()
        authority = read_current_executive_epoch_authority(
            self._store,
            cas=self._cas,
            mission_id=self._mission_id,
        )
        state = {
            "expected_state": self.expected_state(),
            "authority_sha256": authority.authority_sha256,
        }
        return {
            "schema_version": MISSION_SEMANTIC_PREVIEW_SCHEMA_VERSION,
            "status": "validated",
            "operation": operation,
            "contract_sha256": project_operation_capabilities()["contract_sha256"],
            "would_effect": capability["effect_class"],
            "semantic_request_sha256": hashlib.sha256(
                canonical_json_bytes(parsed)
            ).hexdigest(),
            "owner_state_sha256": hashlib.sha256(
                canonical_json_bytes(state)
            ).hexdigest(),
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
            self._require_live_authorization()
            if self._current_epoch_authority() is None:
                raise MissionInterfaceError(
                    "executive_epoch_unavailable",
                    "No current Executive Epoch authorizes semantic work.",
                )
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
                            "handle": item["handle"],
                            "kind": item["capsule"]["kind"],
                            "title": item["capsule"]["identity"],
                            "readable_content": canonical_json_bytes(
                                item["capsule"]
                            ).decode("utf-8"),
                            "completeness": "structured_view",
                        }
                        for item in searched["matches"]
                    ]
                else:
                    retrieved = _require_operation_value(
                        retrieve_native_context(
                            source, references=semantic_input["handles"]
                        ),
                        operation,
                    )
                    items = [
                        {
                            "handle": item["handle"],
                            "kind": item["reference"]["kind"],
                            "title": item["reference"]["identity"],
                            "readable_content": item["canonical_utf8"],
                            "completeness": "complete",
                        }
                        for item in retrieved.document["items"]
                    ]
                return _semantic_result(
                    operation, result={"purpose": purpose, "items": items}
                )
            if operation == RECORD_CONTEXT:
                context_id = "native-context:" + hashlib.sha256(
                    canonical_json_bytes(
                        {
                            "mission_id": self._mission_id,
                            "epoch": authority.executive_epoch_id,
                            "request": parsed,
                        }
                    )
                ).hexdigest()[:32]
                judgment = _require_operation_value(
                    issue_native_context_judgment(
                        source,
                        authority,
                        context_id=context_id,
                        subject=semantic_input["subject"],
                        active_material_references=[
                            {
                                "reference": deep_thaw(
                                    parse_native_context_handle(item["handle"])
                                ),
                                "why": item["why"],
                            }
                            for item in semantic_input["material"]
                        ],
                        invalidation_dependencies=[
                            {
                                "reference": deep_thaw(
                                    parse_native_context_handle(item["handle"])
                                ),
                                "change_that_matters": item["change_that_matters"],
                                "dependent_judgment": item["dependent_judgment"],
                            }
                            for item in semantic_input["dependencies"]
                        ],
                        known_omissions=semantic_input["known_material_omissions"],
                        independence_treatment=semantic_input["independence"],
                    ),
                    operation,
                )
                _outcome, persisted = commit_native_context_judgment(
                    self._store,
                    judgment,
                    cas=self._cas,
                    authority=authority,
                    lease=self._writer_lease(),
                    actor=_ACTOR,
                )
                return _semantic_result(
                    operation,
                    result={
                        "record_handle": self._result_handle(
                            "evidence",
                            persisted.evidence_id,
                            persisted.evidence_revision,
                            persisted.evidence_payload_digest,
                        ),
                        "revision": persisted.evidence_revision,
                        "semantic_summary": str(semantic_input["subject"]),
                    },
                )
            if operation == RECORD_STRATEGY:
                return self._execute_semantic_strategy(parsed, authority, source)
            if operation == INTERPRET_MATERIAL:
                return self._execute_semantic_interpretation(parsed, authority)
            if operation == CHECKPOINT:
                return self._execute_semantic_checkpoint(parsed, authority, source)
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
        self, parsed: Mapping[str, Any], authority: Any, source: Any
    ) -> Mapping[str, Any]:
        semantic_input = parsed["input"]
        reference = deep_thaw(
            parse_native_context_handle(semantic_input["strategy_handle"])
        )
        if reference["kind"] != "strategy":
            raise ValueError("strategy_handle does not select a Strategy")
        _require_operation_value(
            retrieve_native_context(source, references=(semantic_input["strategy_handle"],)),
            RECORD_STRATEGY,
        )
        snapshot = self._snapshot()
        strategies = [
            item
            for item in snapshot.mission_bundle.document["strategies"]
            if item["strategy_id"] == reference["identity"]
            and item["revision"] == reference["revision"]
            and item["is_current"] is True
        ]
        if len(strategies) != 1:
            raise StaleCommandError("selected Strategy is not the exact current revision")
        strategy = strategies[0]
        branches = [
            item
            for item in snapshot.mission_bundle.document["branches"]
            if item["branch_id"] == strategy["branch_id"]
            and item["revision"] == strategy["branch_revision"]
            and item["current_strategy_id"] == strategy["strategy_id"]
        ]
        if len(branches) != 1:
            raise StaleCommandError("selected Strategy Branch is stale or absent")
        selected = semantic_input["selected_ready_unit"]
        if selected is not None:
            prior = strategy["decision_capsule"].get("selected_ready_unit")
            resolution_reference = (
                deep_thaw(prior.get("resolution_requirement_ref"))
                if isinstance(prior, Mapping)
                and prior.get("exact_reference") == selected["exact_reference"]
                and prior.get("unit_kind") == selected["unit_kind"]
                else None
            )
            selected = {
                **deep_thaw(selected),
                "output_contract_sha256": semantic_output_contract(
                    _REPO_ROOT, "research_synthesis_outcome"
                ).schema_sha256,
                "resolution_requirement_ref": resolution_reference,
            }
        decision_capsule = {
            "decision_class": semantic_input["decision_class"],
            "attention_transition": semantic_input["attention_transition"],
            "selected_action": semantic_input["selected_action"],
            "selected_ready_unit": selected,
            "exact_no_unit_reason": semantic_input["exact_no_unit_reason"],
            "concise_rationale": semantic_input["concise_rationale"],
            "evidence_basis": semantic_input["evidence_basis"],
            "branch_fingerprint_sha256": strategy["decision_capsule"][
                "branch_fingerprint_sha256"
            ],
            "eligibility_frontier": semantic_input["eligibility_frontier"],
            "successor_mapping": semantic_input["successor_mapping"],
        }
        decision = issue_executive_strategy_decision(
            self._store,
            cas=self._cas,
            authority=authority,
            target_strategy_id=strategy["strategy_id"],
            expected_strategy_revision=int(strategy["revision"]),
            expected_branch_revision=int(branches[0]["revision"]),
            attention_state=semantic_input["attention_state"],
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
                "record_handle": self._result_handle(
                    "strategy",
                    str(record["strategy_id"]),
                    int(record["revision"]),
                    hashlib.sha256(canonical_json_bytes(record)).hexdigest(),
                ),
                "revision": int(record["revision"]),
                "semantic_summary": str(semantic_input["concise_rationale"]),
            },
        )

    def _execute_semantic_interpretation(
        self, parsed: Mapping[str, Any], authority: Any
    ) -> Mapping[str, Any]:
        semantic_input = parsed["input"]
        dependencies = [
            {
                "reference": deep_thaw(
                    parse_native_context_handle(item["handle"])
                ),
                "why": item["why"],
            }
            for item in semantic_input["dependencies"]
        ]
        rows = []
        for handle in semantic_input["captured_material_handles"]:
            reference = deep_thaw(parse_native_context_handle(handle))
            if reference["kind"] != "evidence":
                raise ValueError("captured_material_handle is not Evidence")
            lineage = read_native_material_lineage(
                self._store,
                cas=self._cas,
                evidence_id=reference["identity"],
            )
            head = self._store.read_verified_evidence_revision(
                cas=self._cas, evidence_id=reference["identity"]
            )
            if (
                1 + len(lineage.interpretations) != reference["revision"]
                or head.payload_digest != reference["payload_sha256"]
            ):
                raise StaleCommandError("captured material handle is not the current head")
            record = prepare_native_material_interpretation(
                self._store,
                cas=self._cas,
                authority=authority,
                evidence_id=reference["identity"],
                subject=semantic_input["subject"],
                scope=semantic_input["scope"],
                strength=semantic_input["strength"],
                limitations=semantic_input["limitations"],
                non_inferences=semantic_input["non_inferences"],
                invalidation_dependencies=dependencies,
                mission_significance=semantic_input["mission_significance"],
                resulting_decision=semantic_input["resulting_decision"],
            )
            committed = commit_native_material_interpretation(
                self._store,
                cas=self._cas,
                authority=authority,
                record=record,
                lease=self._writer_lease(),
                actor=_ACTOR,
            )
            rows.append(
                {
                    "record_handle": self._result_handle(
                        "evidence",
                        committed.evidence_id,
                        committed.evidence_revision,
                        committed.evidence_payload_digest,
                    ),
                    "revision": committed.evidence_revision,
                    "semantic_summary": str(semantic_input["mission_significance"]),
                }
            )
        return _semantic_result(
            INTERPRET_MATERIAL,
            result={
                "records": rows,
                "semantic_summary": str(semantic_input["mission_significance"]),
            },
        )

    def _execute_semantic_checkpoint(
        self, parsed: Mapping[str, Any], authority: Any, source: Any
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
        ]
        branch_rationale = "; ".join(semantic_input["live_and_dormant_branches"])
        strongest = []
        context = []
        for item in semantic_input["strongest_evidence"]:
            reference = resolve_native_context_handle_for_checkpoint(
                self._store,
                cas=self._cas,
                mission_id=self._mission_id,
                source=source,
                handle=item["handle"],
            )
            if reference["kind"] != "evidence":
                raise ValueError("strongest_evidence handle is not Evidence")
            strongest.append({"reference": reference, "significance": item["why"]})
        for item in semantic_input["material_context"]:
            reference = resolve_native_context_handle_for_checkpoint(
                self._store,
                cas=self._cas,
                mission_id=self._mission_id,
                source=source,
                handle=item["handle"],
            )
            if reference["kind"] == "context":
                context.append({"reference": reference, "purpose": item["why"]})
            elif reference["kind"] == "evidence":
                strongest.append({"reference": reference, "significance": item["why"]})
            else:
                raise ValueError("material_context must select Context or Evidence")
        epoch_stopping = tuple(authority.entry.record.document["stopping_conditions"])
        checkpoint = prepare_continuation_checkpoint(
            self._store,
            cas=self._cas,
            authority=authority,
            strategy={
                "reference": strategy_reference,
                "rationale": semantic_input["strategy_and_rationale"],
            },
            rejected_alternatives=tuple(
                {
                    "kind": "unmaterialized_alternative",
                    "description": item,
                    "reason": "Rejected by the coordinating Executive in this checkpoint.",
                }
                for item in semantic_input["rejected_alternatives"]
            ),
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
                    "rationale": branch_rationale or "Current Strategy branch.",
                }
                for branch in branches
            ),
            strongest_evidence=tuple(strongest),
            objections=(),
            failed_mechanisms=tuple(
                {"description": item, "reason": "failed", "reference": None}
                for item in semantic_input["failed_mechanisms"]
            ),
            proof_obligations=tuple(
                {"obligation": item, "status": "open", "reference": None}
                for item in semantic_input["open_questions"]
            ),
            candidates_and_holds=(),
            context_and_provenance=tuple(context),
            resource_posture={"executive_statement": semantic_input["resource_posture"]},
            stopping_conditions=epoch_stopping,
            next_reassessment={"question": semantic_input["next_reassessment"]},
            unresolved_risks=tuple(
                f"Objection: {item}" for item in semantic_input["objections"]
            ),
            invalidation_conditions=(
                "Reassess if the recorded frontier or cited material changes.",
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
                "record_handle": self._result_handle(
                    "evidence",
                    committed.entry.evidence_id,
                    committed.entry.evidence_revision,
                    committed.entry.evidence_payload_digest,
                ),
                "revision": committed.entry.evidence_revision,
                "semantic_summary": str(semantic_input["frontier"]),
            },
        )

    def reconstruct(self) -> Mapping[str, Any]:
        projection = deep_thaw(
            reconstruct_mission_frontier(
                self._store,
                cas=self._cas,
                mission_id=self._mission_id,
            )
        )
        failed_interval = projection["failed_epoch_interval"]
        if failed_interval is not None:
            reference = failed_interval["reference"]
            entry = read_continuity_entry(
                self._store,
                cas=self._cas,
                mission_id=self._mission_id,
                revision=int(reference["revision"]),
            )
            if (
                entry.entry_kind != "failed_executive_epoch"
                or entry.evidence_id != reference["identity"]
                or entry.evidence_revision != int(reference["revision"])
                or entry.document_sha256 != reference["digest_sha256"]
                or deep_thaw(entry.record.document) != failed_interval["document"]
            ):
                raise WorkspaceIntegrityError(
                    "reconstructed failed interval handle differs from durable continuity history"
                )
            failed_interval["record_handle"] = self._result_handle(
                "evidence",
                entry.evidence_id,
                entry.evidence_revision,
                entry.evidence_payload_digest,
            )

        checkpoint = projection["current_checkpoint"]
        if checkpoint is None and failed_interval is None:
            return projection

        if checkpoint is not None:
            reference = checkpoint["reference"]
            entry = read_continuity_entry(
                self._store,
                cas=self._cas,
                mission_id=self._mission_id,
                revision=int(reference["revision"]),
            )
            if (
                entry.entry_kind != "continuation_checkpoint"
                or entry.evidence_id != reference["identity"]
                or entry.document_sha256 != reference["digest_sha256"]
                or deep_thaw(entry.record.document) != checkpoint["document"]
            ):
                raise WorkspaceIntegrityError(
                    "reconstructed checkpoint handle differs from durable continuity history"
                )
            checkpoint["record_handle"] = self._result_handle(
                "evidence",
                entry.evidence_id,
                entry.evidence_revision,
                entry.evidence_payload_digest,
            )

        snapshot = self._snapshot()
        store_binding = projection["store_binding"]
        if (
            snapshot.project_commit != store_binding["project_commit"]
            or snapshot.root_digest != store_binding["root_digest"]
            or snapshot.canonical_authority_digest
            != store_binding["canonical_authority_digest"]
        ):
            raise StaleCommandError(
                "Mission state changed while projecting its checkpoint handle"
            )
        body = {
            key: value
            for key, value in projection.items()
            if key != "projection_sha256"
        }
        projection["projection_sha256"] = hashlib.sha256(
            canonical_json_bytes(body)
        ).hexdigest()
        return projection

    def open_executive_epoch_from_owner(
        self, binding: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        """Open one host-bound epoch from one validated owner binding."""

        keys = {
            "qualificationId",
            "role",
            "rootThreadId",
            "rootTurnId",
            "objective",
            "tokenBudget",
            "wallClockMs",
            "maxConcurrentSubagents",
            "workspaceRoot",
            "openingDisposition",
            "predecessorCheckpointHandle",
            "predecessorTranscriptSupplied",
            "predecessorWorkspaceSupplied",
        }
        if not isinstance(binding, Mapping) or set(binding) != keys:
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "open_executive_epoch owner binding has the wrong closed shape.",
            )
        if (
            binding["predecessorTranscriptSupplied"] is not False
            or binding["predecessorWorkspaceSupplied"] is not False
            or binding["rootTurnId"] is not None
        ):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "Gate A open requires no predecessor transcript/workspace and no pre-open turn id.",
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
            else {"adopt", "revise", "stop"}
        )
        if opening not in allowed_openings:
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                (
                    "predecessor openingDisposition must be initial."
                    if role == "predecessor"
                    else (
                        "fresh_successor openingDisposition must be exactly "
                        "adopt, revise, or stop."
                    )
                ),
            )
        token_budget = binding["tokenBudget"]
        wall_clock_ms = binding["wallClockMs"]
        max_subagents = binding["maxConcurrentSubagents"]
        if any(
            isinstance(value, bool) or not isinstance(value, int) or value <= 0
            for value in (token_budget, wall_clock_ms, max_subagents)
        ):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "Executive resource limits must be positive integers.",
            )
        expected_non_goals = (
            "No canonical RH claim, Admission, publication, or public effect.",
            "No provider, credential, authority, or destructive-effect expansion.",
            "No fixed choreography may substitute for semantic research value.",
        )
        expected_resource_limits = {
            "token_budget": token_budget,
            "elapsed_time_seconds": max(1, wall_clock_ms // 1_000),
            "native_subagent_concurrency": max_subagents,
            "formal_attempt_limit": 0,
            "remote_compute_job_limit": 0,
            "allowed_network_scopes": (),
            "allowed_filesystem_scopes": (
                _require_text(binding["workspaceRoot"], "workspaceRoot"),
            ),
            "allowed_effects": (
                "noncanonical_mission_state",
                "noncanonical_evidence",
            ),
        }
        expected_validation = (
            "Executive-authored Strategy, Context judgment, and interpretation remain semantically causal.",
            "Exact native assignment/output material is preserved before interpretation.",
            "A real continuation checkpoint closes a successful epoch.",
        )
        expected_stopping = (
            "Stop after a truthful checkpoint or a Goal-local failure terminal.",
        )
        epoch_id = (
            f"{binding['qualificationId']}:{role}:"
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
            predecessor = document["predecessor_checkpoint"]
            recorded_predecessor_handle = (
                None
                if predecessor is None
                else self._result_handle(
                    "evidence",
                    str(predecessor["evidence_id"]),
                    int(predecessor["evidence_revision"]),
                    str(predecessor["evidence_payload_digest"]),
                )
            )
            if (
                document["goal_thread_id"] != binding["rootThreadId"]
                or document["objective"] != binding["objective"]
                or tuple(document["non_goals"]) != expected_non_goals
                or deep_thaw(document["resource_limits"])
                != deep_thaw(expected_resource_limits)
                or tuple(document["validation_criteria"]) != expected_validation
                or tuple(document["stopping_conditions"]) != expected_stopping
                or document["opening_disposition"] != opening
                or binding["predecessorCheckpointHandle"]
                != recorded_predecessor_handle
            ):
                raise StaleCommandError(
                    "host epoch-open replay differs from the durable Executive Epoch"
                )
            return {
                "executive_epoch_handle": self._result_handle(
                    "evidence",
                    current.evidence_id,
                    current.evidence_revision,
                    current.evidence_payload_digest,
                ),
                "executive_epoch_id": epoch_id,
                "opening_disposition": opening,
                "replayed": True,
                "canonical_effect": "none",
            }
        predecessor_handle = binding["predecessorCheckpointHandle"]
        if current is None:
            if predecessor_handle is not None:
                raise StaleCommandError(
                    "initial Executive Epoch cannot name a predecessor checkpoint"
                )
        else:
            expected_predecessor_handle = self._result_handle(
                "evidence",
                current.evidence_id,
                current.evidence_revision,
                current.evidence_payload_digest,
            )
            if predecessor_handle != expected_predecessor_handle:
                raise StaleCommandError(
                    "host predecessor handle differs from durable continuity head"
                )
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
        committed = commit_executive_epoch(
            self._store,
            cas=self._cas,
            record=record,
            lease=self._writer_lease(),
            command_id="host-open-epoch:" + record.digest_sha256,
            actor=_ACTOR,
        )
        return {
            "executive_epoch_handle": self._result_handle(
                "evidence",
                committed.entry.evidence_id,
                committed.entry.evidence_revision,
                committed.entry.evidence_payload_digest,
            ),
            "executive_epoch_id": epoch_id,
            "opening_disposition": opening,
            "replayed": False,
            "canonical_effect": "none",
        }

    def capture_native_material_observation(
        self, observation: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        """Durably preserve one exact R5 observation before returning custody."""

        keys = {
            "observationId",
            "materialKind",
            "content",
            "rootThreadId",
            "parentThreadId",
            "childThreadId",
            "depth",
            "rootTurnId",
            "sourceThreadId",
            "sourceTurnId",
            "sourceCallId",
            "sourceTool",
            "observedAtEventOrdinal",
            "completedAt",
            "provider",
            "model",
            "reasoningEffort",
        }
        if not isinstance(observation, Mapping) or set(observation) != keys:
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "native observation has the wrong closed R5 shape.",
            )
        authority = read_current_executive_epoch_authority(
            self._store, cas=self._cas, mission_id=self._mission_id
        )
        record = prepare_captured_native_material(
            self._store,
            cas=self._cas,
            authority=authority,
            observation_provenance={
                "observation_id": observation["observationId"],
                "material_kind": observation["materialKind"],
                "root_thread_id": observation["rootThreadId"],
                "parent_thread_id": observation["parentThreadId"],
                "child_thread_id": observation["childThreadId"],
                "delegation_depth": observation["depth"],
                "root_turn_id": observation["rootTurnId"],
                "source_thread_id": observation["sourceThreadId"],
                "source_turn_id": observation["sourceTurnId"],
                "source_call_id": observation["sourceCallId"],
                "source_tool": observation["sourceTool"],
                "observed_at_event_ordinal": observation["observedAtEventOrdinal"],
                "completed_at": observation["completedAt"],
                "provider": observation["provider"],
                "model": observation["model"],
                "reasoning_effort": observation["reasoningEffort"],
            },
            content_bytes=_require_text(observation["content"], "content").encode("utf-8"),
        )
        committed = commit_captured_native_material(
            self._store,
            cas=self._cas,
            authority=authority,
            record=record,
            lease=self._writer_lease(),
            actor=_ACTOR,
        )
        return {
            "material_handle": self._result_handle(
                "evidence",
                committed.evidence_id,
                committed.evidence_revision,
                committed.evidence_payload_digest,
            ),
            "revision": committed.evidence_revision,
            "custody_status": "store_cas_verified",
            "canonical_effect": "none",
        }

    def terminate_goal_from_owner(
        self, context: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        if (
            not isinstance(context, Mapping)
            or set(context) != {"threadId", "turnId", "reason", "containmentScope"}
            or context["containmentScope"] != "goal_local"
        ):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "Goal termination requires the exact Goal-local R5 context.",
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
            "failed_epoch_handle": self._result_handle(
                "evidence",
                committed.entry.evidence_id,
                committed.entry.evidence_revision,
                committed.entry.evidence_payload_digest,
            ),
            "terminal_scope": "executive_epoch_local",
            "canonical_effect": "none",
        }

    def fence_mission_from_owner(self, context: Mapping[str, Any]) -> Mapping[str, Any]:
        if (
            not isinstance(context, Mapping)
            or set(context) != {"threadId", "turnId", "reason", "containmentScope"}
            or context["containmentScope"] != "mission_fence"
            or context["reason"]
            not in {"shared_authority_loss", "unknown_effect", "mission_consistency_failure"}
        ):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "Mission fence requires one exact shared/unknown-effect R5 context.",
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

    def build_semantic_review_manifest_from_owner(
        self, payload: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        """Validate one runner candidate graph and render exact durable semantics.

        The runner proposes only identities and causal edges it observed.  This
        owner reopens every referenced record from Store/CAS, verifies the
        native capture/interpretation and continuity relationships, and emits
        readable material.  It never classifies a child as constructive or
        hostile; that semantic judgment belongs to the fresh reviewer.
        """

        if not isinstance(payload, Mapping) or set(payload) != {
            "qualificationId",
            "candidateCausalGraph",
        }:
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "semantic review manifest request has the wrong closed shape.",
            )
        qualification_id = _require_text(
            payload["qualificationId"], "qualificationId"
        )
        graph = payload["candidateCausalGraph"]
        if not isinstance(graph, Mapping) or set(graph) != {
            "schema_version",
            "qualification_id",
            "predecessor",
            "successor",
        }:
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "candidate causal graph has the wrong closed shape.",
            )
        if (
            graph["schema_version"] != GATE_A_CAUSAL_GRAPH_SCHEMA_VERSION
            or graph["qualification_id"] != qualification_id
        ):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "candidate causal graph identity is invalid.",
            )
        predecessor = graph["predecessor"]
        successor = graph["successor"]
        predecessor_keys = {
            "epoch_handle",
            "strategy_handles",
            "context_judgment_handles",
            "investigations",
            "interpretation_handles",
            "decision_edges",
            "checkpoint_handle",
        }
        successor_keys = {
            "epoch_handle",
            "predecessor_checkpoint_handle",
            "predecessor_transcript_supplied",
            "predecessor_workspace_supplied",
            "disposition",
            "disposition_handle",
        }
        if (
            not isinstance(predecessor, Mapping)
            or set(predecessor) != predecessor_keys
            or not isinstance(successor, Mapping)
            or set(successor) != successor_keys
        ):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "candidate predecessor or successor has the wrong closed shape.",
            )
        if (
            successor["predecessor_transcript_supplied"] is not False
            or successor["predecessor_workspace_supplied"] is not False
        ):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "successor causal graph admits predecessor transcript or workspace.",
            )
        if successor["predecessor_checkpoint_handle"] != predecessor[
            "checkpoint_handle"
        ] or successor["disposition"] not in {"adopt", "revise", "stop"}:
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "successor causal graph is not bound to a valid predecessor disposition.",
            )

        semantic_items: dict[str, Mapping[str, Any]] = {}

        def add_item(
            handle: Any,
            *,
            expected_kind: str | None,
            title: str,
            readable: Any,
            author_role: str,
        ) -> Mapping[str, Any]:
            selected = _require_text(handle, "semantic material handle")
            reference = deep_thaw(parse_native_context_handle(selected))
            if expected_kind is not None and reference["kind"] != expected_kind:
                raise ValueError(
                    f"semantic material {selected!r} has kind {reference['kind']!r}, "
                    f"not {expected_kind!r}"
                )
            content = (
                readable
                if isinstance(readable, str)
                else canonical_json_bytes(readable).decode("utf-8")
            )
            row = {
                "handle": selected,
                "kind": str(reference["kind"]),
                "title": title,
                "readable_content": content,
                "author_role": author_role,
            }
            current = semantic_items.get(selected)
            if current is not None and current != row:
                raise ValueError("one semantic handle resolved to conflicting material")
            semantic_items[selected] = row
            return reference

        def continuity(handle: Any, *, expected_entry_kind: str, role: str) -> Any:
            selected = _require_text(handle, f"{role} continuity handle")
            reference = deep_thaw(parse_native_context_handle(selected))
            if reference["kind"] != "evidence":
                raise ValueError(f"{role} continuity handle is not Evidence")
            entry = read_continuity_entry(
                self._store,
                cas=self._cas,
                mission_id=self._mission_id,
                revision=int(reference["revision"]),
            )
            if (
                entry.entry_kind != expected_entry_kind
                or entry.evidence_id != reference["identity"]
                or entry.evidence_payload_digest != reference["payload_sha256"]
            ):
                raise ValueError(f"{role} continuity handle differs from Store/CAS")
            add_item(
                selected,
                expected_kind="evidence",
                title=f"{role.replace('_', ' ').title()} {expected_entry_kind}",
                readable=deep_thaw(entry.record.document),
                author_role=role,
            )
            return entry

        predecessor_epoch = continuity(
            predecessor["epoch_handle"],
            expected_entry_kind="executive_epoch",
            role="predecessor",
        )
        checkpoint = continuity(
            predecessor["checkpoint_handle"],
            expected_entry_kind="continuation_checkpoint",
            role="predecessor",
        )
        successor_epoch = continuity(
            successor["epoch_handle"],
            expected_entry_kind="executive_epoch",
            role="fresh_successor",
        )
        successor_disposition = continuity(
            successor["disposition_handle"],
            expected_entry_kind="continuation_checkpoint",
            role="fresh_successor",
        )
        if (
            predecessor_epoch.executive_epoch_id
            == successor_epoch.executive_epoch_id
            or checkpoint.executive_epoch_id != predecessor_epoch.executive_epoch_id
            or successor_disposition.executive_epoch_id
            != successor_epoch.executive_epoch_id
            or successor_disposition.record.document["terminal_fact"].get("disposition")
            != successor["disposition"]
        ):
            raise ValueError("semantic review continuity roles or disposition are stale")
        predecessor_thread_id = str(
            predecessor_epoch.record.document["goal_thread_id"]
        )
        predecessor_epoch_id = predecessor_epoch.executive_epoch_id
        successor_predecessor = successor_epoch.record.document.get(
            "predecessor_checkpoint"
        )
        if (
            not isinstance(successor_predecessor, Mapping)
            or successor_predecessor.get("evidence_id") != checkpoint.evidence_id
            or successor_predecessor.get("evidence_revision")
            != checkpoint.evidence_revision
            or successor_predecessor.get("evidence_payload_digest")
            != checkpoint.evidence_payload_digest
        ):
            raise ValueError("successor epoch does not durably bind predecessor checkpoint")

        snapshot = self._snapshot()
        strategy_by_handle: dict[str, Mapping[str, Any]] = {}
        for handle in predecessor["strategy_handles"]:
            reference = deep_thaw(parse_native_context_handle(handle))
            if reference["kind"] != "strategy":
                raise ValueError("candidate Strategy handle is not a Strategy")
            stored = self._store.get_revision(
                RevisionRef(
                    TypedWorkspaceId(
                        IdentityKind.STRATEGY,
                        str(reference["identity"]),
                    ),
                    int(reference["revision"]),
                )
            )
            if (
                stored is None
                or stored.payload_digest != reference["payload_sha256"]
            ):
                raise ValueError("candidate Strategy handle is absent or stale")
            strategy_document = deep_thaw(stored.payload)
            strategy_by_handle[str(handle)] = strategy_document
            add_item(
                handle,
                expected_kind="strategy",
                title=f"Executive Strategy {reference['identity']} revision {reference['revision']}",
                readable=strategy_document,
                author_role="predecessor",
            )
        if not strategy_by_handle:
            raise ValueError("semantic review requires predecessor Strategy material")

        context_by_handle: dict[str, Mapping[str, Any]] = {}
        for handle in predecessor["context_judgment_handles"]:
            reference = deep_thaw(parse_native_context_handle(handle))
            if reference["kind"] != "evidence":
                raise ValueError("Context judgment handle is not Evidence")
            persisted = read_native_context_judgment(
                self._store,
                cas=self._cas,
                evidence_id=reference["identity"],
                revision=int(reference["revision"]),
            )
            if persisted.evidence_payload_digest != reference["payload_sha256"]:
                raise ValueError("Context judgment handle differs from Store/CAS")
            context_by_handle[str(handle)] = deep_thaw(persisted.judgment.document)
            add_item(
                handle,
                expected_kind="evidence",
                title="Executive Context judgment",
                readable=persisted.judgment.document,
                author_role="predecessor",
            )
        if not context_by_handle:
            raise ValueError("semantic review requires predecessor Context judgment")

        investigation_rows = []
        investigation_handles: set[str] = set()
        output_evidence_ids: set[str] = set()
        investigations = predecessor["investigations"]
        if (
            isinstance(investigations, (str, bytes))
            or not isinstance(investigations, (list, tuple))
            or len(investigations) < 2
        ):
            raise ValueError("semantic review requires at least two native investigations")
        for index, investigation in enumerate(investigations):
            if not isinstance(investigation, Mapping) or set(investigation) != {
                "child_thread_handle",
                "assignment_handle",
                "material_handles",
            }:
                raise ValueError(f"investigation {index} has the wrong closed shape")
            child = _require_text(
                investigation["child_thread_handle"],
                f"investigation[{index}].child_thread_handle",
            )
            if child in investigation_handles:
                raise ValueError("native investigations reuse one child thread")
            investigation_handles.add(child)
            assignment_reference = deep_thaw(
                parse_native_context_handle(investigation["assignment_handle"])
            )
            assignment = read_native_material_lineage(
                self._store,
                cas=self._cas,
                evidence_id=assignment_reference["identity"],
            )
            if (
                assignment_reference["kind"] != "evidence"
                or assignment_reference["revision"] != 1
                or assignment.capture["observed_material_kind"] != "assignment"
                or assignment.capture["executive_epoch_id"]
                != predecessor_epoch_id
                or assignment.capture["observation_provenance"]["child_thread_id"]
                != child
                or assignment.capture["observation_provenance"]["root_thread_id"]
                != predecessor_thread_id
                or assignment_reference["payload_sha256"]
                != self._store.read_verified_evidence_revision(
                    cas=self._cas,
                    evidence_id=assignment.evidence_id,
                    revision=1,
                ).payload_digest
            ):
                raise ValueError("native assignment handle differs from captured lineage")
            add_item(
                investigation["assignment_handle"],
                expected_kind="evidence",
                title=f"Native assignment for child {child}",
                readable=assignment.content_bytes.decode("utf-8"),
                author_role="predecessor",
            )
            material_handles = investigation["material_handles"]
            if (
                isinstance(material_handles, (str, bytes))
                or not isinstance(material_handles, (list, tuple))
                or not material_handles
            ):
                raise ValueError("native investigation has no material output")
            normalized_material = []
            normalized_interpretations = []
            for handle in material_handles:
                reference = deep_thaw(parse_native_context_handle(handle))
                lineage = read_native_material_lineage(
                    self._store,
                    cas=self._cas,
                    evidence_id=reference["identity"],
                )
                head = self._store.read_verified_evidence_revision(
                    cas=self._cas, evidence_id=lineage.evidence_id
                )
                capture_revision = self._store.read_verified_evidence_revision(
                    cas=self._cas,
                    evidence_id=lineage.evidence_id,
                    revision=1,
                )
                if (
                    reference["kind"] != "evidence"
                    or reference["revision"] != 1
                    or reference["payload_sha256"] != capture_revision.payload_digest
                    or lineage.capture["observed_material_kind"] != "output"
                    or lineage.capture["executive_epoch_id"]
                    != predecessor_epoch_id
                    or lineage.capture["observation_provenance"]["child_thread_id"]
                    != child
                    or lineage.capture["observation_provenance"]["root_thread_id"]
                    != predecessor_thread_id
                    or not lineage.interpretations
                ):
                    raise ValueError("native output handle lacks one interpreted exact lineage")
                if any(
                    item["executive_epoch_id"] != predecessor_epoch_id
                    for item in lineage.interpretations
                ):
                    raise ValueError(
                        "native interpretation was authored outside the predecessor epoch"
                    )
                output_evidence_ids.add(lineage.evidence_id)
                normalized_material.append(str(handle))
                add_item(
                    handle,
                    expected_kind="evidence",
                    title=f"Native output from child {child}",
                    readable=lineage.content_bytes.decode("utf-8"),
                    author_role="native_subagent",
                )
                interpretation_handle = self._result_handle(
                    "evidence",
                    lineage.evidence_id,
                    head.evidence.revision,
                    head.payload_digest,
                )
                normalized_interpretations.append(interpretation_handle)
                add_item(
                    interpretation_handle,
                    expected_kind="evidence",
                    title=f"Executive interpretation of child {child}",
                    readable=lineage.interpretations[-1],
                    author_role="predecessor",
                )
            investigation_rows.append(
                {
                    "child_thread_handle": child,
                    "assignment_handle": str(investigation["assignment_handle"]),
                    "material_handles": normalized_material,
                    "interpretation_handles": normalized_interpretations,
                }
            )

        interpretation_handles = [
            _require_text(item, "interpretation handle")
            for item in predecessor["interpretation_handles"]
        ]
        if set(interpretation_handles) != {
            item
            for investigation in investigation_rows
            for item in investigation["interpretation_handles"]
        }:
            raise ValueError("candidate interpretation handles differ from native lineages")
        decision_edges = predecessor["decision_edges"]
        if (
            isinstance(decision_edges, (str, bytes))
            or not isinstance(decision_edges, (list, tuple))
            or not decision_edges
        ):
            raise ValueError("semantic review requires a result-to-decision edge")
        normalized_edges = []
        for edge in decision_edges:
            if not isinstance(edge, Mapping) or set(edge) != {
                "interpretation_handle",
                "decision_handle",
            }:
                raise ValueError("decision edge has the wrong closed shape")
            interpretation_handle = _require_text(
                edge["interpretation_handle"], "decision edge interpretation"
            )
            decision_handle = _require_text(
                edge["decision_handle"], "decision edge decision"
            )
            if interpretation_handle not in interpretation_handles:
                raise ValueError("decision edge names an unverified interpretation")
            if decision_handle in strategy_by_handle:
                decision_document = strategy_by_handle[decision_handle]
                basis = decision_document["decision_capsule"].get("evidence_basis", ())
                if interpretation_handle not in basis:
                    raise ValueError("Strategy decision does not explicitly cite interpretation")
            elif decision_handle in {
                predecessor["checkpoint_handle"],
                successor["disposition_handle"],
            }:
                entry = checkpoint if decision_handle == predecessor[
                    "checkpoint_handle"
                ] else successor_disposition
                interpretation_reference = deep_thaw(
                    parse_native_context_handle(interpretation_handle)
                )
                cited = [
                    item["reference"]
                    for item in entry.record.document["strongest_evidence"]
                ]
                if not any(
                    item["kind"] == interpretation_reference["kind"]
                    and item["identity"] == interpretation_reference["identity"]
                    and item["revision"] == interpretation_reference["revision"]
                    and item["digest_sha256"]
                    == interpretation_reference["payload_sha256"]
                    for item in cited
                ):
                    raise ValueError("checkpoint decision does not explicitly cite interpretation")
            else:
                raise ValueError("decision edge names no owner-verified Strategy/checkpoint")
            normalized_edges.append(
                {
                    "interpretation_handle": interpretation_handle,
                    "decision_handle": decision_handle,
                }
            )

        mission = self._require_mission(snapshot)
        mission_reference = prepare_checkpoint_reference(
            self._store,
            cas=self._cas,
            mission_id=self._mission_id,
            kind="mission",
            identity=self._mission_id,
            revision=int(mission["revision"]),
        )
        mission_handle = self._result_handle(
            "mission",
            self._mission_id,
            int(mission["revision"]),
            str(mission_reference["digest_sha256"]),
        )
        canonical = load_canonical_snapshot(_REPO_ROOT)
        canonical_snapshot = _require_operation_value(
            canonical, "build_semantic_review_manifest"
        )
        if (
            canonical_snapshot.authority_vector.canonical_state_sha256
            != snapshot.canonical_state_sha256
        ):
            raise StaleCommandError(
                "repository canonical authority differs from the Mission binding"
            )
        project = canonical_snapshot.state.get("project", {})
        return {
            "schema_version": GATE_A_SEMANTIC_REVIEW_MANIFEST_SCHEMA_VERSION,
            "qualification_id": qualification_id,
            "mission": {
                "mission_handle": mission_handle,
                "objective": str(
                    predecessor_epoch.record.document["objective"]
                ),
                "proof_standard": str(
                    project.get(
                        "epistemic_rule",
                        "Only exact independently checkable mathematical evidence may support an RH-facing conclusion.",
                    )
                ),
                "non_goals": list(predecessor_epoch.record.document["non_goals"]),
            },
            "semantic_items": [semantic_items[key] for key in sorted(semantic_items)],
            "predecessor": {
                "epoch_handle": str(predecessor["epoch_handle"]),
                "strategy_handles": list(predecessor["strategy_handles"]),
                "context_judgment_handles": list(
                    predecessor["context_judgment_handles"]
                ),
                "investigations": investigation_rows,
                "decision_edges": normalized_edges,
                "checkpoint_handle": str(predecessor["checkpoint_handle"]),
            },
            "successor": deep_thaw(successor),
            "nonclaims": [
                "This qualification manifest does not establish RH.",
                "Deterministic validation does not judge mathematical usefulness.",
                "Native child roles remain for the fresh semantic reviewer to judge.",
            ],
        }

__all__ = [
    "MISSION_INTERFACE_STABILITY",
    "MissionInterface",
    "MissionInterfaceError",
    "MissionInterfaceUnavailable",
]
