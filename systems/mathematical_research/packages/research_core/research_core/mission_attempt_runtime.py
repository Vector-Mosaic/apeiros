"""Generic Mission Session to Workstation Attempt execution composition.

This module composes existing owners without claiming mathematical or
canonical authority.  It executes one caller-authored branch-work Session,
persists every cross-boundary fact before the next effect, materializes exact
Workstation output as ordinary Evidence, and settles only after that Evidence
is durably bound.  Strategy creation, Context construction, Session admission,
retry policy, and mathematical synthesis remain outside this slice.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from .attempt_contract import (
    AttemptEvidenceBinding,
    PreparedAttemptBinding,
    ResearchAttemptResultEnvelope,
    ResearchSessionExecutionIntent,
    derive_mission_intent_bindings,
    execution_configuration_digest,
    execution_policy_requirements_digest,
    issue_attempt_settlement_transition,
    sealed_artifact_set_digest,
    session_semantic_intent_digest,
    validate_attempt_result_envelope,
    validate_intent_against_research_control,
    validate_session_execution_intent,
)
from .evidence_store import (
    BlobRecord,
    ClosureMember,
    ClosureReference,
    EvidenceCAS,
    EvidenceItemRevision,
    build_closure_manifest,
)
from .json_support import canonical_json_bytes, loads_strict_json_object
from .mission_model import (
    MissionBundle,
    append_workstation_attempt_reference,
    settle_session_once,
)
from .research_model import deep_freeze, deep_thaw
from .workspace_schema import IdentityKind, TypedWorkspaceId
from .workspace_store import (
    MissionAttemptStoreSnapshot,
    RevisionWrite,
    WorkspaceIntegrityError,
    WorkspaceStore,
    WriterLease,
)


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_TERMINAL_LIFECYCLES = frozenset({"succeeded", "failed", "cancelled"})


class MissionAttemptRuntimeError(RuntimeError):
    """Fail-closed runtime error with a stable machine-readable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _require_digest(value: str, label: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise ValueError(f"{label} must be a lowercase SHA-256")
    return value


@dataclass(frozen=True, slots=True)
class MissionAttemptExecutionConfiguration:
    """Caller-owned frozen operational configuration for one Session."""

    configuration_id: str
    source_commit: str
    source_tree_sha256: str
    provider_id: str
    provider_profile: str
    model_profile: str
    sandbox_policy: str
    resource_request: Mapping[str, int]
    allowed_tools: tuple[str, ...]
    network_policy: str
    network_allowlist: tuple[str, ...]
    cancellation_policy: Mapping[str, Any]
    execution_policy_requirements: Mapping[str, str]
    working_directory: str
    prompt_path: str
    prompt_digest: str
    output_root: str
    created_at: str
    intent_id: str | None = None

    def __post_init__(self) -> None:
        for label in (
            "configuration_id",
            "provider_id",
            "provider_profile",
            "model_profile",
            "working_directory",
            "prompt_path",
            "output_root",
            "created_at",
        ):
            if not isinstance(getattr(self, label), str) or not getattr(self, label):
                raise ValueError(f"{label} must be non-empty")
        if _COMMIT_RE.fullmatch(self.source_commit) is None:
            raise ValueError("source_commit must be an exact 40-hex commit")
        _require_digest(self.source_tree_sha256, "source_tree_sha256")
        _require_digest(self.prompt_digest, "prompt_digest")
        resources = dict(self.resource_request)
        if set(resources) != {
            "vcpu",
            "memory_mb",
            "disk_mb",
            "timeout_seconds",
            "max_output_bytes",
        } or any(
            isinstance(value, bool) or not isinstance(value, int) or value <= 0
            for value in resources.values()
        ):
            raise ValueError("resource_request is not the closed positive vector")
        if self.sandbox_policy not in {"read-only", "workspace-write"}:
            raise ValueError("sandbox_policy is invalid")
        if self.network_policy not in {"denied", "allowlisted"}:
            raise ValueError("network_policy is invalid")
        if self.network_policy == "denied" and self.network_allowlist:
            raise ValueError("denied network requires an empty allowlist")
        if self.network_policy == "allowlisted" and not self.network_allowlist:
            raise ValueError("allowlisted network requires destinations")
        cancellation = dict(self.cancellation_policy)
        if cancellation != {
            "authorization_bound": True,
            "coordination_bound": True,
            "on_pause": "request_cancel",
            "on_revoke": "request_cancel",
            "retry_on_unknown": False,
        }:
            raise ValueError("cancellation_policy is not the restrictive contract")
        requirements = dict(self.execution_policy_requirements)
        if set(requirements) != {
            "resource_minimum",
            "tool_minimum",
            "network_minimum",
            "sandbox_minimum",
        } or any(
            value not in {"unsupported", "best_effort", "hard"}
            for value in requirements.values()
        ):
            raise ValueError("execution_policy_requirements are invalid")
        object.__setattr__(self, "resource_request", deep_freeze(resources))
        object.__setattr__(self, "allowed_tools", tuple(self.allowed_tools))
        object.__setattr__(
            self,
            "network_allowlist",
            tuple(self.network_allowlist),
        )
        object.__setattr__(self, "cancellation_policy", deep_freeze(cancellation))
        object.__setattr__(
            self,
            "execution_policy_requirements",
            deep_freeze(requirements),
        )


@dataclass(frozen=True, slots=True)
class MissionAttemptRuntimeOutcome:
    """Bounded identity-only outcome safe for a thin external wrapper."""

    status: str
    project_id: str
    session_id: str
    intent_id: str
    intent_digest: str
    attempt_id: str
    prepared_binding_id: str
    prepared_binding_digest: str
    result_digest: str | None
    evidence_binding_id: str | None
    evidence_binding_digest: str | None
    settlement_id: str | None
    settlement_transition_digest: str | None
    project_commit: int
    root_digest: str
    provider_launch_performed: bool
    canonical_effect: str = "none"
    mathematical_effect: str = "none"
    strategy_effect: str = "none"

    def __post_init__(self) -> None:
        if self.status not in {
            "prepared",
            "awaiting_reconciliation",
            "blocked_unknown",
            "evidence_only",
            "settled",
            "fenced",
        }:
            raise ValueError("Mission Attempt outcome status is invalid")
        for digest in (
            self.intent_digest,
            self.prepared_binding_digest,
            self.root_digest,
        ):
            _require_digest(digest, "runtime outcome digest")
        for digest in (
            self.result_digest,
            self.evidence_binding_digest,
            self.settlement_transition_digest,
        ):
            if digest is not None:
                _require_digest(digest, "runtime outcome optional digest")
        if (
            self.project_commit < 0
            or self.canonical_effect != "none"
            or self.mathematical_effect != "none"
            or self.strategy_effect != "none"
        ):
            raise ValueError("Mission Attempt outcome is not proof-neutral")

    def to_mapping(self) -> Mapping[str, Any]:
        return MappingProxyType(
            {
                name: getattr(self, name)
                for name in self.__dataclass_fields__
            }
        )


@dataclass(frozen=True, slots=True)
class _EvidenceMaterialization:
    evidence: EvidenceItemRevision
    blobs: tuple[BlobRecord, ...]
    provenance: Mapping[str, Any]
    independence: Mapping[str, Any]
    closure: Any
    binding: AttemptEvidenceBinding


def build_mission_session_execution_intent(
    mission_bundle: MissionBundle,
    *,
    session_id: str,
    configuration: MissionAttemptExecutionConfiguration,
    repo_root: Path | str,
    provider_fence_id: str | None = None,
) -> ResearchSessionExecutionIntent:
    """Build and validate one exact generic v3 Session intent."""

    bindings = derive_mission_intent_bindings(mission_bundle, session_id)
    if not bindings.ok or bindings.value is None:
        assert bindings.failure is not None
        raise MissionAttemptRuntimeError(
            bindings.failure.code,
            bindings.failure.message,
        )
    sessions = [
        item
        for item in mission_bundle.document["sessions"]
        if item["session_id"] == session_id
    ]
    if len(sessions) != 1 or sessions[0]["topology"] != "branch_work":
        raise MissionAttemptRuntimeError(
            "unsupported_session_topology",
            "the bounded runtime currently composes one branch_work Session",
        )
    session = sessions[0]
    configuration_material = {
        "configuration_id": configuration.configuration_id,
        "source_commit": configuration.source_commit,
        "source_tree_sha256": configuration.source_tree_sha256,
        "provider_id": configuration.provider_id,
        "provider_profile": configuration.provider_profile,
        "model_profile": configuration.model_profile,
        "sandbox_policy": configuration.sandbox_policy,
        "resource_request": deep_thaw(configuration.resource_request),
        "allowed_tools": list(configuration.allowed_tools),
        "network_policy": configuration.network_policy,
        "network_allowlist": list(configuration.network_allowlist),
        "cancellation_policy": deep_thaw(configuration.cancellation_policy),
        "execution_policy_requirements": deep_thaw(
            configuration.execution_policy_requirements
        ),
        "working_directory": configuration.working_directory,
        "prompt_path": configuration.prompt_path,
        "prompt_digest": configuration.prompt_digest,
        "output_root": configuration.output_root,
        "result_schema_version": 3,
    }
    document: dict[str, Any] = {
        "schema_version": 3,
        "kind": "research_session_execution_intent",
        **deep_thaw(bindings.value),
        "mission_revision": session["mission_revision"],
        "authorization_revision": session["authorization_revision"],
        "control_revision": session["control_revision"],
        "strategy_revision": session["strategy_revision"],
        "branch_revision": session["branch_revision"],
        "context_revision": next(
            item["revision"]
            for item in mission_bundle.document["contexts"]
            if item["context_id"] == session["context_id"]
        ),
        "session_revision": session["revision"],
        **configuration_material,
        "candidate_revisions": deep_thaw(session["candidate_revisions"]),
        "explicit_no_candidate": session["explicit_no_candidate"],
        "semantic_intent_sha256": "0" * 64,
        "requested_action": session["requested_action"],
        "role": session["role"],
        "question": session["question"],
        "output_contract_sha256": session["output_contract_sha256"],
        "created_at": configuration.created_at,
        "canonical_effect": "none",
        "mathematical_effect": "none",
        "strategy_effect": "none",
    }
    document["configuration_digest"] = execution_configuration_digest(document)
    document["intent_id"] = configuration.intent_id or (
        f"intent.{session_id}.{document['configuration_digest'][:16]}"
    )
    document["provider_fence_id"] = provider_fence_id or (
        f"fence.{document['intent_id']}"
    )
    document["semantic_intent_sha256"] = session_semantic_intent_digest(document)
    validated = validate_session_execution_intent(document, repo_root=repo_root)
    if not validated.ok or validated.value is None:
        assert validated.failure is not None
        raise MissionAttemptRuntimeError(
            validated.failure.code,
            f"{validated.failure.location}: {validated.failure.message}",
        )
    return validated.value


def _workstation_contracts() -> Mapping[str, Any]:
    try:
        from research_attempt_adapter import (
            AttemptIntent,
            CancellationPolicy,
            ExecutionFence,
            ExecutionPolicyRequirements,
            NetworkPolicy,
            ResourceRequest,
            SandboxPolicy,
        )
    except ImportError as exc:
        raise MissionAttemptRuntimeError(
            "workstation_adapter_unavailable",
            "the Workstation research_attempt_adapter package is unavailable",
        ) from exc
    return {
        "AttemptIntent": AttemptIntent,
        "CancellationPolicy": CancellationPolicy,
        "ExecutionFence": ExecutionFence,
        "ExecutionPolicyRequirements": ExecutionPolicyRequirements,
        "NetworkPolicy": NetworkPolicy,
        "ResourceRequest": ResourceRequest,
        "SandboxPolicy": SandboxPolicy,
    }


def workstation_attempt_intent(intent: ResearchSessionExecutionIntent) -> Any:
    """Map the exact MR v3 envelope into Workstation's public v3 binding."""

    if intent.document.get("schema_version") != 3:
        raise MissionAttemptRuntimeError(
            "attempt_contract_version_unsupported",
            "Workstation execution requires a generic v3 intent",
        )
    contracts = _workstation_contracts()
    document = intent.document
    return contracts["AttemptIntent"](
        intent_id=document["intent_id"],
        intent_digest=intent.digest_sha256,
        project_id=document["project_id"],
        project_digest=document["project_digest"],
        mission_id=document["mission_id"],
        mission_digest=document["mission_digest"],
        branch_id=document["branch_id"],
        branch_digest=document["branch_digest"],
        strategy_id=document["strategy_id"],
        strategy_digest=document["strategy_digest"],
        session_id=document["session_id"],
        session_digest=document["session_digest"],
        context_id=document["context_id"],
        context_digest=document["context_digest"],
        semantic_work_unit_id=document["semantic_work_unit_id"],
        semantic_work_unit_digest=document["semantic_work_unit_digest"],
        configuration_id=document["configuration_id"],
        configuration_digest=document["configuration_digest"],
        coordination_id=document["coordination_id"],
        coordination_digest=document["coordination_digest"],
        authorization_id=document["authorization_id"],
        authorization_digest=document["authorization_digest"],
        source_commit=document["source_commit"],
        source_digest=document["source_tree_sha256"],
        provider_id=document["provider_id"],
        provider_profile=document["provider_profile"],
        model_profile=document["model_profile"],
        sandbox_policy=contracts["SandboxPolicy"](document["sandbox_policy"]),
        resource_request=contracts["ResourceRequest"](**deep_thaw(document["resource_request"])),
        allowed_tools=tuple(document["allowed_tools"]),
        network_policy=contracts["NetworkPolicy"](document["network_policy"]),
        network_allowlist=tuple(document["network_allowlist"]),
        cancellation_policy=contracts["CancellationPolicy"](
            **deep_thaw(document["cancellation_policy"])
        ),
        execution_policy_requirements=contracts["ExecutionPolicyRequirements"](
            **deep_thaw(document["execution_policy_requirements"])
        ),
        working_directory=document["working_directory"],
        prompt_path=document["prompt_path"],
        prompt_digest=document["prompt_digest"],
        output_root=document["output_root"],
    )


def workstation_execution_fence(
    intent: ResearchSessionExecutionIntent,
    *,
    fence_id: str,
) -> Any:
    contracts = _workstation_contracts()
    document = intent.document
    return contracts["ExecutionFence"](
        fence_id=fence_id,
        provider_id=document["provider_id"],
        coordination_id=document["coordination_id"],
        coordination_digest=document["coordination_digest"],
        authorization_id=document["authorization_id"],
        authorization_digest=document["authorization_digest"],
        source_commit=document["source_commit"],
        source_digest=document["source_tree_sha256"],
    )


def _validated_workstation_fence_for_record(
    intent: ResearchSessionExecutionIntent,
    *,
    adapter: Any,
    record: Any,
    prepared: PreparedAttemptBinding | None = None,
    required_fence: Any | None = None,
) -> Any:
    """Load one journal-owned fence and prove its exact intent binding."""

    workstation_intent = workstation_attempt_intent(intent)
    expected_fence_id = intent.document["provider_fence_id"]
    if (
        record.intent.binding_digest != workstation_intent.binding_digest
        or record.fence_id != expected_fence_id
        or (prepared is not None and prepared.fence_id != expected_fence_id)
        or (
            required_fence is not None
            and required_fence.fence_id != expected_fence_id
        )
    ):
        raise MissionAttemptRuntimeError(
            "workstation_fence_binding_mismatch",
            "Workstation Attempt and persisted Mission binding disagree on fence identity",
        )
    journal_fence, _active = adapter.journal.get_fence(expected_fence_id)
    intent_fence = workstation_execution_fence(
        intent,
        fence_id=expected_fence_id,
    )
    if (
        journal_fence.binding_digest != intent_fence.binding_digest
        or (
            required_fence is not None
            and required_fence.binding_digest != journal_fence.binding_digest
        )
        or (
            prepared is not None
            and prepared.fence_digest != journal_fence.binding_digest
        )
        or (
            prepared is not None
            and prepared.prepared_record_digest != _attempt_record_digest(record)
        )
    ):
        raise MissionAttemptRuntimeError(
            "workstation_fence_binding_mismatch",
            "Workstation fence is not the exact fence bound to the persisted intent",
        )
    return journal_fence


def _attempt_record_digest(record: Any) -> str:
    return _sha256(
        canonical_json_bytes(
            {
                "schema": "mathematical_research.prepared_attempt_record.v1",
                "attempt_id": record.attempt_id,
                "chain_id": record.chain_id,
                "attempt_sequence": record.attempt_sequence,
                "previous_attempt_id": record.previous_attempt_id,
                "fence_id": record.fence_id,
                "intent_binding_digest": record.intent.binding_digest,
                "state": "prepared",
                "provider_ref": None,
                "created_at": record.created_at,
                "last_event_at": record.created_at,
            }
        )
    )


def _prepared_binding(
    intent: ResearchSessionExecutionIntent,
    fence: Any,
    record: Any,
) -> PreparedAttemptBinding:
    if (
        record.fence_id != fence.fence_id
        or record.intent.binding_digest
        != workstation_attempt_intent(intent).binding_digest
    ):
        raise MissionAttemptRuntimeError(
            "workstation_fence_binding_mismatch",
            "prepared Attempt record is not bound to the supplied exact fence and intent",
        )
    return PreparedAttemptBinding(
        binding_id=f"attempt-binding.{record.attempt_id}",
        intent_id=intent.document["intent_id"],
        intent_digest=intent.digest_sha256,
        project_id=intent.document["project_id"],
        mission_id=intent.document["mission_id"],
        session_id=intent.document["session_id"],
        session_revision=intent.document["session_revision"],
        attempt_id=record.attempt_id,
        attempt_chain_id=record.chain_id,
        attempt_sequence=record.attempt_sequence,
        fence_id=fence.fence_id,
        fence_digest=fence.binding_digest,
        coordination_id=intent.document["coordination_id"],
        coordination_digest=intent.document["coordination_digest"],
        authorization_id=intent.document["authorization_id"],
        authorization_digest=intent.document["authorization_digest"],
        prepared_record_digest=_attempt_record_digest(record),
    )


def _event_payload(events: Sequence[Any]) -> tuple[dict[str, Any], ...]:
    return tuple(
        {
            "sequence": event.sequence,
            "attempt_id": event.attempt_id,
            "operation_key": event.operation_key,
            "event_type": event.event_type,
            "state": event.state.value,
            "recorded_at": event.recorded_at,
            "provider_ref": event.provider_ref,
            "provider_state": (
                event.provider_state.value
                if event.provider_state is not None
                else None
            ),
            "detail_code": event.detail_code,
            "evidence_only": event.evidence_only,
            "exit_code": event.exit_code,
            "artifacts": [artifact.as_dict() for artifact in event.artifacts],
        }
        for event in events
    )


def _result_from_workstation(
    intent: ResearchSessionExecutionIntent,
    *,
    record: Any,
    events: Sequence[Any],
    fence: Any,
    repo_root: Path | str,
) -> tuple[ResearchAttemptResultEnvelope, bytes, tuple[Any, ...]]:
    if not events:
        raise MissionAttemptRuntimeError(
            "workstation_journal_incomplete",
            "Attempt journal has no lifecycle evidence",
        )
    payload = _event_payload(events)
    lifecycle_bytes = canonical_json_bytes(
        {
            "schema": "mathematical_research.workstation_lifecycle_evidence.v1",
            "attempt_id": record.attempt_id,
            "events": payload,
        }
    )
    lifecycle_digest = _sha256(lifecycle_bytes)
    late_event = next(
        (
            event
            for event in reversed(events)
            if event.evidence_only
            and event.provider_state is not None
            and event.provider_state.value in _TERMINAL_LIFECYCLES
        ),
        None,
    )
    lifecycle = (
        late_event.provider_state.value
        if late_event is not None
        else record.state.value
    )
    late = late_event is not None
    terminal = lifecycle in _TERMINAL_LIFECYCLES
    unknown = lifecycle == "unknown"
    artifact_event = late_event or next(
        (event for event in reversed(events) if event.artifacts),
        None,
    )
    artifacts = tuple(artifact_event.artifacts) if artifact_event is not None else ()
    sealed = [artifact.as_dict() for artifact in artifacts]
    started_at = next(
        (
            event.recorded_at
            for event in events
            if event.event_type == "launch_requested"
        ),
        None,
    )
    finished_at = (
        (late_event or events[-1]).recorded_at
        if terminal
        else None
    )
    receipt_sha256 = (
        _sha256(
            canonical_json_bytes(
                {
                    "attempt_id": record.attempt_id,
                    "lifecycle": lifecycle,
                    "lifecycle_evidence_sha256": lifecycle_digest,
                    "sealed_artifacts": sealed,
                }
            )
        )
        if terminal or unknown or lifecycle == "fenced"
        else None
    )
    raw_refs: list[dict[str, Any]] = [
        {
            "kind": "events",
            "uri": f"workstation-journal://{record.attempt_id}/events",
            "sha256": lifecycle_digest,
            "byte_length": len(lifecycle_bytes),
        }
    ]
    raw_refs.extend(
        {
            "kind": "final_output",
            "uri": (
                f"workstation-artifact://{record.attempt_id}/{artifact.sha256}"
            ),
            "sha256": artifact.sha256,
            "byte_length": artifact.size_bytes,
        }
        for artifact in artifacts
    )
    document = {
        "schema_version": 3,
        "kind": "research_attempt_result_envelope",
        "attempt_owner": "workstation_control",
        "attempt_id": record.attempt_id,
        "attempt_chain_id": record.chain_id,
        "attempt_sequence": record.attempt_sequence,
        "retry_of_attempt_id": record.previous_attempt_id,
        "execution_intent_id": intent.document["intent_id"],
        "project_id": intent.document["project_id"],
        "mission_id": intent.document["mission_id"],
        "branch_id": intent.document["branch_id"],
        "strategy_id": intent.document["strategy_id"],
        "context_id": intent.document["context_id"],
        "session_id": intent.document["session_id"],
        "semantic_work_unit_id": intent.document["semantic_work_unit_id"],
        "configuration_id": intent.document["configuration_id"],
        "coordination_id": intent.document["coordination_id"],
        "coordination_digest": intent.document["coordination_digest"],
        "authorization_id": intent.document["authorization_id"],
        "authorization_digest": intent.document["authorization_digest"],
        "provider_fence_id": fence.fence_id,
        "provider_fence_digest": fence.binding_digest,
        "provider_id": intent.document["provider_id"],
        "provider_attempt_ref": (
            late_event.provider_ref if late_event is not None else record.provider_ref
        ),
        "lifecycle": lifecycle,
        "terminal": terminal,
        "late": late,
        "unknown_effect": unknown,
        "provider_effect": (
            "unknown" if unknown else "known_terminal" if terminal else "none"
        ),
        "input_artifact_sha256": intent.document["source_tree_sha256"],
        "output_artifact_sha256": sealed_artifact_set_digest(sealed),
        "receipt_sha256": receipt_sha256,
        "raw_measurement_refs": raw_refs,
        "sealed_artifacts": sealed,
        "lifecycle_evidence_sha256": lifecycle_digest,
        "execution_policy_requirements_sha256": (
            execution_policy_requirements_digest(intent.document)
        ),
        "semantic_intent_sha256": intent.document["semantic_intent_sha256"],
        "started_at": started_at,
        "finished_at": finished_at,
        "settlement_state": (
            "evidence_only"
            if late or lifecycle == "fenced"
            else "blocked_unknown"
            if unknown
            else "eligible"
            if terminal
            else "reserved"
        ),
        "canonical_effect": "none",
        "mathematical_effect": "none",
        "strategy_effect": "none",
    }
    validated = validate_attempt_result_envelope(
        document,
        repo_root=repo_root,
        intent=intent,
    )
    if not validated.ok or validated.value is None:
        assert validated.failure is not None
        raise MissionAttemptRuntimeError(
            validated.failure.code,
            f"{validated.failure.location}: {validated.failure.message}",
        )
    return validated.value, lifecycle_bytes, artifacts


def _preconditions(store: WorkspaceStore) -> dict[str, Any]:
    metadata = store.read_metadata()
    return {
        "expected_project_commit": int(metadata["current_project_commit"]),
        "expected_root_digest": str(metadata["current_root_digest"]),
        "expected_canonical_authority_digest": str(
            metadata["canonical_authority_digest"]
        ),
    }


def _materialize_evidence(
    *,
    store: WorkspaceStore,
    adapter: Any,
    intent: ResearchSessionExecutionIntent,
    result: ResearchAttemptResultEnvelope,
    lifecycle_bytes: bytes,
    artifacts: Sequence[Any],
    lease: WriterLease,
    actor: str,
) -> _EvidenceMaterialization:
    # This call reopens and rehashes the adapter-owned seals.  No result
    # envelope or provider path is trusted as ordinary Evidence on its own.
    verified_artifacts = adapter.verify_sealed_artifacts(
        result.document["attempt_id"],
        artifacts,
    )
    if [artifact.as_dict() for artifact in verified_artifacts] != deep_thaw(
        result.document["sealed_artifacts"]
    ):
        raise MissionAttemptRuntimeError(
            "artifact_binding_changed",
            "Workstation sealed artifacts changed before Evidence materialization",
        )
    verified_payloads: list[tuple[Any, bytes]] = []
    for artifact in verified_artifacts:
        try:
            payload = Path(artifact.path).read_bytes()
        except OSError as exc:
            raise MissionAttemptRuntimeError(
                "artifact_ingest_binding_changed",
                "Workstation sealed artifact became unreadable before CAS ingestion",
            ) from exc
        if len(payload) != artifact.size_bytes or _sha256(payload) != artifact.sha256:
            raise MissionAttemptRuntimeError(
                "artifact_ingest_binding_changed",
                "Workstation sealed artifact bytes changed between verification and CAS ingestion",
            )
        verified_payloads.append((artifact, payload))
    cas = EvidenceCAS(store.paths)
    installed = [
        cas.ingest_bytes(
            lifecycle_bytes,
            original_name=f"{result.document['attempt_id']}-events.json",
            media_type="application/json",
            encoding="utf-8",
        )
    ]
    installed.extend(
        cas.ingest_bytes(
            payload,
            original_name=f"{artifact.name}.artifact",
            media_type="application/octet-stream",
        )
        for artifact, payload in verified_payloads
    )
    records = tuple(
        replace(item.record, availability_state="verified_available")
        for item in installed
    )
    if len({record.sha256 for record in records}) != len(records):
        raise MissionAttemptRuntimeError(
            "duplicate_evidence_blob",
            "Attempt lifecycle and output must have distinct Blob identities",
        )
    attempt_id = str(result.document["attempt_id"])
    evidence_id = f"evidence.attempt.{attempt_id}"
    provenance_id = f"provenance.attempt.{attempt_id}"
    disclosure_id = f"independence.attempt.{attempt_id}"
    dependency_id = f"dependency.attempt.{attempt_id}"
    roles = [("lifecycle_receipt", records[0].sha256)]
    roles.extend(
        (f"sealed_output.{index}.{artifact.name}", record.sha256)
        for index, (artifact, record) in enumerate(
            zip(verified_artifacts, records[1:], strict=True)
        )
    )
    evidence = EvidenceItemRevision(
        evidence_id=evidence_id,
        revision=1,
        subtype="research_attempt_result",
        subject={
            "attempt_id": attempt_id,
            "session_id": str(result.document["session_id"]),
            "result_digest": result.digest_sha256,
            "lifecycle": str(result.document["lifecycle"]),
        },
        exact_scope="exact Workstation lifecycle and sealed output for one Attempt",
        rigor="exact_byte_and_lifecycle_binding",
        limitations=(
            "provider output is retained as evidence, not accepted mathematics",
        ),
        non_inferences=(
            "does not establish the Riemann Hypothesis or alter canonical mathematics",
        ),
        security_classification="internal",
        retention="retain",
        blob_roles=tuple(roles),
        availability_state="verified_available",
    )
    evidence_digest = _sha256(canonical_json_bytes(evidence.to_payload()))
    provenance = {
        "provenance_id": provenance_id,
        "evidence_id": evidence_id,
        "evidence_revision": 1,
        "origin": {
            "owner": "workstation_control",
            "attempt_id": attempt_id,
            "journal_schema_version": 4,
        },
        "activity": {"kind": "sealed_attempt_materialization"},
        "agent": {"id": actor},
        "tool": {
            "id": "research_attempt_adapter",
            "binding_version": 3,
        },
        "input": {
            "intent_digest": intent.digest_sha256,
            "result_digest": result.digest_sha256,
            "blob_sha256s": [record.sha256 for record in records],
        },
        "transformation": {
            "kind": "byte_preserving_cas_ingestion",
        },
        "custody": {"state": "verified_available"},
    }
    independence = {
        "disclosure_id": disclosure_id,
        "evidence_id": evidence_id,
        "evidence_revision": 1,
        "model": {"profile": intent.document["model_profile"]},
        "exposure": {
            "context_id": intent.document["context_id"],
            "prompt_digest": intent.document["prompt_digest"],
        },
        "method": {
            "session_role": intent.document["role"],
            "provider_profile": intent.document["provider_profile"],
        },
        "sources": [intent.document["source_tree_sha256"]],
        "implementation": {"shared": True, "owner": "workstation_control"},
        "environment": {
            "sandbox_policy": intent.document["sandbox_policy"],
            "network_policy": intent.document["network_policy"],
        },
        "correlation": {"known": [intent.document["semantic_work_unit_id"]]},
    }
    dependency_contract = {
        "dependency_id": dependency_id,
        "attempt_id": attempt_id,
        "intent_digest": intent.digest_sha256,
        "result_digest": result.digest_sha256,
        "workstation_journal_schema_version": 4,
    }
    evidence_references = [
        ClosureReference("blob", "blob", record.sha256)
        for record in records
    ]
    evidence_references.extend(
        (
            ClosureReference("provenance", "provenance", provenance_id, 1),
            ClosureReference(
                "independence_disclosure",
                "independence_disclosure",
                disclosure_id,
                1,
            ),
            ClosureReference("dependency", "dependency", dependency_id, 1),
        )
    )
    members = [
        ClosureMember(
            "evidence",
            evidence_id,
            1,
            evidence_digest,
            references=tuple(evidence_references),
        ),
        ClosureMember(
            "provenance",
            provenance_id,
            1,
            _sha256(canonical_json_bytes(provenance)),
        ),
        ClosureMember(
            "independence_disclosure",
            disclosure_id,
            1,
            _sha256(canonical_json_bytes(independence)),
        ),
        ClosureMember(
            "dependency",
            dependency_id,
            1,
            _sha256(canonical_json_bytes(dependency_contract)),
        ),
    ]
    members.extend(
        ClosureMember("blob", record.sha256, None, record.sha256)
        for record in records
    )
    metadata = store.read_metadata()
    canonical_authority = loads_strict_json_object(
        str(metadata["canonical_authority_json"])
    )
    closure = build_closure_manifest(
        closure_id=f"closure.attempt.{attempt_id}",
        root=ClosureReference("evidence", "evidence", evidence_id, 1),
        members=members,
        blobs={record.sha256: record for record in records},
        cas=cas,
        canonical_pre_state=canonical_authority,
    )
    receipt_id = f"inbox.{attempt_id}.{result.digest_sha256[:24]}"
    binding = AttemptEvidenceBinding(
        binding_id=f"evidence-binding.{attempt_id}",
        attempt_id=attempt_id,
        result_receipt_id=receipt_id,
        result_digest=result.digest_sha256,
        evidence_id=evidence_id,
        evidence_revision=1,
        evidence_payload_digest=evidence_digest,
        closure_id=closure.closure_id,
        closure_digest=closure.manifest_sha256,
    )
    store.commit_verified_attempt_evidence_binding(
        closure=closure,
        evidence=evidence,
        blobs=records,
        provenance=provenance,
        independence=independence,
        binding=binding,
        lease=lease,
        command_id=f"mission-attempt.evidence.{attempt_id}",
        actor=actor,
        **_preconditions(store),
    )
    return _EvidenceMaterialization(
        evidence=evidence,
        blobs=records,
        provenance=deep_freeze(provenance),
        independence=deep_freeze(independence),
        closure=closure,
        binding=binding,
    )


def _binding_from_snapshot(snapshot: MissionAttemptStoreSnapshot) -> AttemptEvidenceBinding:
    if snapshot.evidence_binding is None:
        raise MissionAttemptRuntimeError(
            "attempt_evidence_binding_missing",
            "Attempt Evidence binding is absent",
        )
    return AttemptEvidenceBinding(**deep_thaw(snapshot.evidence_binding))


def _settlement_writes(
    store: WorkspaceStore,
    mission_bundle: MissionBundle,
) -> tuple[RevisionWrite, ...]:
    values = []
    for kind, collection, identity_key in (
        (IdentityKind.MISSION, "missions", "mission_id"),
        (IdentityKind.SESSION, "sessions", "session_id"),
    ):
        for record in mission_bundle.document[collection]:
            object_id = TypedWorkspaceId(kind, str(record[identity_key]))
            head = store.get_head(object_id)
            if head is None:
                raise WorkspaceIntegrityError(
                    "Attempt settlement requires current Mission and Session heads"
                )
            values.append(
                RevisionWrite(
                    object_id,
                    record,
                    expected_revision=head.reference.revision,
                    authorization={"basis": "exact_attempt_evidence_settlement"},
                )
            )
    return tuple(values)


def _finalize_result(
    *,
    store: WorkspaceStore,
    lease: WriterLease,
    adapter: Any,
    mission_bundle: MissionBundle,
    intent: ResearchSessionExecutionIntent,
    prepared: PreparedAttemptBinding,
    fence: Any,
    record: Any,
    repo_root: Path | str,
    actor: str,
    provider_launch_performed: bool,
) -> MissionAttemptRuntimeOutcome:
    journal_record = adapter.journal.get_attempt(prepared.attempt_id)
    if record != journal_record:
        raise MissionAttemptRuntimeError(
            "workstation_record_journal_mismatch",
            "adapter result is not the exact durable Workstation journal head",
        )
    fence = _validated_workstation_fence_for_record(
        intent,
        adapter=adapter,
        record=journal_record,
        prepared=prepared,
        required_fence=fence,
    )
    events = tuple(adapter.journal.events(journal_record.attempt_id))
    if (
        not events
        or events[-1].attempt_id != journal_record.attempt_id
        or events[-1].state != journal_record.state
        or events[-1].provider_ref != journal_record.provider_ref
        or events[-1].recorded_at != journal_record.last_event_at
    ):
        raise MissionAttemptRuntimeError(
            "workstation_journal_head_mismatch",
            "sealed lifecycle events do not end at the exact durable journal head",
        )
    record = journal_record
    result, lifecycle_bytes, artifacts = _result_from_workstation(
        intent,
        record=record,
        events=events,
        fence=fence,
        repo_root=repo_root,
    )
    snapshot = store.read_mission_attempt_snapshot(
        session_id=str(intent.document["session_id"])
    )
    persisted_digests = {
        str(item["envelope_digest"]) for item in snapshot.result_receipts
    }
    if result.digest_sha256 not in persisted_digests:
        store.persist_attempt_result(
            intent,
            result,
            lease=lease,
            command_id=(
                f"mission-attempt.result.{record.attempt_id}."
                f"{result.digest_sha256[:24]}"
            ),
            actor=actor,
            **_preconditions(store),
        )
        snapshot = store.read_mission_attempt_snapshot(
            session_id=str(intent.document["session_id"])
        )

    lifecycle = str(result.document["lifecycle"])
    terminal_known = lifecycle in _TERMINAL_LIFECYCLES
    evidence_binding: AttemptEvidenceBinding | None = None
    if terminal_known:
        if snapshot.evidence_binding is None:
            materialized = _materialize_evidence(
                store=store,
                adapter=adapter,
                intent=intent,
                result=result,
                lifecycle_bytes=lifecycle_bytes,
                artifacts=artifacts,
                lease=lease,
                actor=actor,
            )
            evidence_binding = materialized.binding
            snapshot = store.read_mission_attempt_snapshot(
                session_id=str(intent.document["session_id"])
            )
        else:
            evidence_binding = _binding_from_snapshot(snapshot)
            if evidence_binding.result_digest != result.digest_sha256:
                raise MissionAttemptRuntimeError(
                    "attempt_evidence_binding_stale",
                    "persisted Attempt Evidence binds another result envelope",
                )

    settlement_transition_digest = None
    settlement_id = None
    if terminal_known and not bool(result.document["late"]):
        assert evidence_binding is not None
        # The bounded store readback canonically verifies Evidence revision,
        # current head, closure digest, result receipt, and binding before the
        # Mission transition is even derived.
        snapshot = store.read_mission_attempt_snapshot(
            session_id=str(intent.document["session_id"])
        )
        if snapshot.evidence_binding is None:
            raise MissionAttemptRuntimeError(
                "attempt_evidence_binding_missing",
                "ordinary Evidence disappeared before settlement",
            )
        if snapshot.settlement is None:
            bound = append_workstation_attempt_reference(
                mission_bundle,
                intent,
                result,
            )
            if not bound.ok or bound.value is None:
                assert bound.failure is not None
                raise MissionAttemptRuntimeError(
                    bound.failure.code,
                    bound.failure.message,
                )
            reservation_ids = tuple(
                sorted(
                    item["reservation_id"]
                    for item in mission_bundle.document["reservations"]
                    if item["session_id"] == intent.document["session_id"]
                )
            )
            settlement_id = f"settlement.{record.attempt_id}"
            settled = settle_session_once(
                bound.value,
                intent,
                result,
                settlement_id=settlement_id,
                reservation_ids=reservation_ids,
            )
            if not settled.ok or settled.value is None:
                assert settled.failure is not None
                raise MissionAttemptRuntimeError(
                    settled.failure.code,
                    settled.failure.message,
                )
            transition = issue_attempt_settlement_transition(
                mission_bundle,
                settled.value,
                intent,
                result,
                evidence_binding=evidence_binding,
                settlement_id=settlement_id,
                reservation_ids=reservation_ids,
            )
            if not transition.ok or transition.value is None:
                assert transition.failure is not None
                raise MissionAttemptRuntimeError(
                    transition.failure.code,
                    transition.failure.message,
                )
            store.apply_attempt_settlement(
                transition.value,
                lease=lease,
                command_id=f"mission-attempt.settlement.{record.attempt_id}",
                actor=actor,
                writes=_settlement_writes(store, settled.value),
                **_preconditions(store),
            )
            settlement_transition_digest = transition.value.transition_sha256
            snapshot = store.read_mission_attempt_snapshot(
                session_id=str(intent.document["session_id"])
            )
        else:
            settlement_id = str(snapshot.settlement["settlement_id"])

    if snapshot.settlement is not None:
        status = "settled"
        settlement_id = str(snapshot.settlement["settlement_id"])
    elif terminal_known:
        status = "evidence_only"
    elif lifecycle == "unknown":
        status = "blocked_unknown"
    elif lifecycle == "fenced":
        status = "fenced"
    elif lifecycle == "prepared":
        status = "prepared"
    else:
        status = "awaiting_reconciliation"
    return MissionAttemptRuntimeOutcome(
        status=status,
        project_id=str(intent.document["project_id"]),
        session_id=str(intent.document["session_id"]),
        intent_id=str(intent.document["intent_id"]),
        intent_digest=intent.digest_sha256,
        attempt_id=record.attempt_id,
        prepared_binding_id=prepared.binding_id,
        prepared_binding_digest=prepared.digest_sha256,
        result_digest=result.digest_sha256,
        evidence_binding_id=(
            evidence_binding.binding_id if evidence_binding is not None else None
        ),
        evidence_binding_digest=(
            evidence_binding.digest_sha256 if evidence_binding is not None else None
        ),
        settlement_id=settlement_id,
        settlement_transition_digest=settlement_transition_digest,
        project_commit=snapshot.project_commit,
        root_digest=snapshot.root_digest,
        provider_launch_performed=provider_launch_performed,
    )


def execute_mission_session_attempt(
    *,
    store: WorkspaceStore,
    lease: WriterLease,
    adapter: Any,
    mission_bundle: MissionBundle,
    session_id: str,
    configuration: MissionAttemptExecutionConfiguration,
    repo_root: Path | str,
    actor: str = "mission-attempt-runtime",
    fence_id: str | None = None,
) -> MissionAttemptRuntimeOutcome:
    """Execute one fresh Session exactly once through the generic owners."""

    existing = store.read_mission_attempt_snapshot(session_id=session_id)
    if existing.intent is not None:
        raise MissionAttemptRuntimeError(
            "mission_attempt_already_started",
            "use reconcile_mission_session_attempt for a persisted Session intent",
        )
    intent = build_mission_session_execution_intent(
        mission_bundle,
        session_id=session_id,
        configuration=configuration,
        repo_root=repo_root,
        provider_fence_id=fence_id,
    )
    control_snapshot = store.read_research_control_snapshot()
    admitted = validate_intent_against_research_control(
        intent,
        mission_bundle,
        control_snapshot=control_snapshot,
    )
    if not admitted.ok:
        assert admitted.failure is not None
        raise MissionAttemptRuntimeError(
            admitted.failure.code,
            admitted.failure.message,
        )
    store.persist_session_execution_intent(
        intent,
        lease=lease,
        command_id=f"mission-attempt.intent.{intent.document['intent_id']}",
        actor=actor,
        **_preconditions(store),
    )
    workstation_intent = workstation_attempt_intent(intent)
    fence = workstation_execution_fence(
        intent,
        fence_id=intent.document["provider_fence_id"],
    )
    adapter.install_fence(fence)
    record = adapter.prepare(workstation_intent, fence_id=fence.fence_id)
    if record.state.value != "prepared":
        raise MissionAttemptRuntimeError(
            "workstation_prepare_invalid",
            "fresh Workstation prepare did not produce prepared state",
        )
    fence = _validated_workstation_fence_for_record(
        intent,
        adapter=adapter,
        record=record,
        required_fence=fence,
    )
    prepared = _prepared_binding(intent, fence, record)
    store.persist_prepared_attempt_binding(
        prepared,
        lease=lease,
        command_id=f"mission-attempt.prepared.{record.attempt_id}",
        actor=actor,
        **_preconditions(store),
    )
    record = adapter.dispatch(record.attempt_id)
    return _finalize_result(
        store=store,
        lease=lease,
        adapter=adapter,
        mission_bundle=mission_bundle,
        intent=intent,
        prepared=prepared,
        fence=fence,
        record=record,
        repo_root=repo_root,
        actor=actor,
        provider_launch_performed=True,
    )


def reconcile_mission_session_attempt(
    *,
    store: WorkspaceStore,
    lease: WriterLease,
    adapter: Any,
    mission_bundle: MissionBundle,
    session_id: str,
    repo_root: Path | str,
    actor: str = "mission-attempt-runtime",
) -> MissionAttemptRuntimeOutcome:
    """Resume persisted work without ever calling Workstation ``dispatch``.

    A missing prepared binding is reconstructed only from one exact journal
    Attempt carrying the persisted intent digest.  Prepared work remains
    prepared.  Started or unknown work is reconciled through the provider's
    read path; terminal journal state is consumed directly.  This makes a lost
    reply/reopen incapable of blind relaunch.
    """

    snapshot = store.read_mission_attempt_snapshot(session_id=session_id)
    if snapshot.intent is None:
        raise MissionAttemptRuntimeError(
            "mission_attempt_not_started",
            "no persisted Session execution intent exists",
        )
    validated = validate_session_execution_intent(
        deep_thaw(snapshot.intent["envelope"]),
        repo_root=repo_root,
    )
    if (
        not validated.ok
        or validated.value is None
        or validated.value.digest_sha256 != snapshot.intent["envelope_digest"]
    ):
        raise MissionAttemptRuntimeError(
            "persisted_intent_invalid",
            "persisted Session execution intent cannot be revalidated",
        )
    intent = validated.value
    if snapshot.prepared_binding is None:
        expected_recovery_fence = None
        matches = [
            record
            for record in adapter.journal.list_attempts()
            if record.intent.intent_id == intent.document["intent_id"]
            and record.intent.intent_digest == intent.digest_sha256
        ]
        if len(matches) > 1:
            raise MissionAttemptRuntimeError(
                "prepared_attempt_recovery_ambiguous",
                "persisted intent does not identify one exact Workstation Attempt",
        )
        if matches:
            record = matches[0]
        else:
            # Workstation prepare is a deterministic, journal-only operation.
            # Recreating this missing pre-effect stage is safe; dispatch remains
            # exclusively owned by the fresh execution entrypoint.
            fence = workstation_execution_fence(
                intent,
                fence_id=intent.document["provider_fence_id"],
            )
            expected_recovery_fence = fence
            adapter.install_fence(fence)
            record = adapter.prepare(
                workstation_attempt_intent(intent),
                fence_id=fence.fence_id,
            )
            if record.state.value != "prepared":
                raise MissionAttemptRuntimeError(
                    "workstation_prepare_invalid",
                    "intent-only recovery did not produce prepared Workstation state",
                )
        prepared_record = adapter.journal.get_attempt(record.attempt_id)
        fence = _validated_workstation_fence_for_record(
            intent,
            adapter=adapter,
            record=prepared_record,
            required_fence=expected_recovery_fence,
        )
        prepared = _prepared_binding(intent, fence, prepared_record)
        store.persist_prepared_attempt_binding(
            prepared,
            lease=lease,
            command_id=f"mission-attempt.prepared.{record.attempt_id}",
            actor=actor,
            **_preconditions(store),
        )
    else:
        prepared = PreparedAttemptBinding(**deep_thaw(snapshot.prepared_binding))
        record = adapter.journal.get_attempt(prepared.attempt_id)
        fence = _validated_workstation_fence_for_record(
            intent,
            adapter=adapter,
            record=record,
            prepared=prepared,
        )
    if record.state.value == "prepared":
        current = store.read_mission_attempt_snapshot(session_id=session_id)
        return MissionAttemptRuntimeOutcome(
            status="prepared",
            project_id=str(intent.document["project_id"]),
            session_id=session_id,
            intent_id=str(intent.document["intent_id"]),
            intent_digest=intent.digest_sha256,
            attempt_id=record.attempt_id,
            prepared_binding_id=prepared.binding_id,
            prepared_binding_digest=prepared.digest_sha256,
            result_digest=None,
            evidence_binding_id=None,
            evidence_binding_digest=None,
            settlement_id=None,
            settlement_transition_digest=None,
            project_commit=current.project_commit,
            root_digest=current.root_digest,
            provider_launch_performed=False,
        )
    if record.state.value in {
        "launch_requested",
        "running",
        "cancel_requested",
        "unknown",
    }:
        record = adapter.reconcile(record.attempt_id)
    return _finalize_result(
        store=store,
        lease=lease,
        adapter=adapter,
        mission_bundle=mission_bundle,
        intent=intent,
        prepared=prepared,
        fence=fence,
        record=record,
        repo_root=repo_root,
        actor=actor,
        provider_launch_performed=False,
    )


__all__ = [
    "MissionAttemptExecutionConfiguration",
    "MissionAttemptRuntimeError",
    "MissionAttemptRuntimeOutcome",
    "build_mission_session_execution_intent",
    "execute_mission_session_attempt",
    "reconcile_mission_session_attempt",
    "workstation_attempt_intent",
    "workstation_execution_fence",
]
