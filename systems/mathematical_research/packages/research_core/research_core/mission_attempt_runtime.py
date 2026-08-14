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
    CURRENT_TERMINATION_OBSERVATION_CONTRACT,
    CURRENT_TERMINAL_ATTEMPT_STATES,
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
    validate_frozen_intent_binding,
    validate_intent_against_research_control,
    validate_session_execution_intent,
)
from .context_catalog import context_attachment_logical_name
from .context_manifest import validate_context_manifest_document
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
    derive_current_attempt_allocation,
    prompt_input_assessment_digest,
    session_plan_digest,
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


def _require_caller_mission_lineage(
    mission_bundle: MissionBundle,
    intent: ResearchSessionExecutionIntent,
) -> None:
    """Treat the caller bundle as a lineage assertion, never current authority."""

    if type(mission_bundle) is not MissionBundle:
        raise TypeError("mission attempt runtime requires an exact MissionBundle")
    document = mission_bundle.document
    if (
        document["project_id"] != intent.document["project_id"]
        or document["coordination_epoch"] != intent.document["coordination_id"]
        or sum(
            item["mission_id"] == intent.document["mission_id"]
            for item in document["missions"]
        )
        != 1
        or sum(
            item["session_id"] == intent.document["session_id"]
            for item in document["sessions"]
        )
        != 1
    ):
        raise MissionAttemptRuntimeError(
            "mission_attempt_caller_lineage_invalid",
            "caller Mission does not contain the persisted intent's exact stable lineage",
        )


@dataclass(frozen=True, slots=True)
class MissionAttemptExecutionConfiguration:
    """Caller-owned frozen operational configuration for one Session."""

    configuration_id: str
    source_commit: str
    source_tree_sha256: str
    provider_id: str
    provider_profile: str
    model_profile: str
    reasoning_effort: str
    sandbox_policy: str
    resource_request: Mapping[str, int]
    allowed_tools: tuple[str, ...]
    network_policy: str
    network_allowlist: tuple[str, ...]
    cancellation_policy: Mapping[str, Any]
    execution_policy_requirements: Mapping[str, str]
    working_directory: str
    output_root: str
    created_at: str
    intent_id: str | None = None

    def __post_init__(self) -> None:
        for label in (
            "configuration_id",
            "provider_id",
            "provider_profile",
            "model_profile",
            "reasoning_effort",
            "working_directory",
            "output_root",
            "created_at",
        ):
            if not isinstance(getattr(self, label), str) or not getattr(self, label):
                raise ValueError(f"{label} must be non-empty")
        if _COMMIT_RE.fullmatch(self.source_commit) is None:
            raise ValueError("source_commit must be an exact 40-hex commit")
        _require_digest(self.source_tree_sha256, "source_tree_sha256")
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
    store: WorkspaceStore,
    session_id: str,
    configuration: MissionAttemptExecutionConfiguration,
    adapter: Any,
    repo_root: Path | str,
    provider_fence_id: str | None = None,
) -> ResearchSessionExecutionIntent:
    """Build and validate one exact generic v4 Session intent."""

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
    if len(sessions) != 1 or sessions[0]["topology"] not in {
        "branch_work",
        "mission_support",
    }:
        raise MissionAttemptRuntimeError(
            "unsupported_session_topology",
            "the runtime requires one branch_work or mission_support Session",
        )
    session = sessions[0]
    context_records = [
        item
        for item in mission_bundle.document["contexts"]
        if item["context_id"] == session["context_id"]
    ]
    if len(context_records) != 1:
        raise MissionAttemptRuntimeError(
            "context_execution_binding_invalid",
            "the Session does not bind one exact persisted Context",
        )
    context_record = context_records[0]
    manifest_document = deep_thaw(context_record["context_manifest"])
    validated_manifest = validate_context_manifest_document(
        manifest_document,
        repo_root=repo_root,
    )
    if not validated_manifest.ok or validated_manifest.value is None:
        assert validated_manifest.failure is not None
        raise MissionAttemptRuntimeError(
            validated_manifest.failure.code,
            (
                f"{validated_manifest.failure.location}: "
                f"{validated_manifest.failure.message}"
            ),
        )
    cas = EvidenceCAS(store.paths)
    prompt_digest = _require_digest(
        str(session["context_packet_sha256"]),
        "Session context_packet_sha256",
    )
    prompt_path = cas.path_for_digest(prompt_digest).resolve()
    try:
        packet_bytes = prompt_path.read_bytes()
        packet_document = loads_strict_json_object(packet_bytes)
    except (OSError, UnicodeDecodeError, TypeError, ValueError) as exc:
        raise MissionAttemptRuntimeError(
            "context_packet_source_invalid",
            f"the exact Session Context packet is unreadable: {exc}",
        ) from exc
    if (
        _sha256(packet_bytes) != prompt_digest
        or len(packet_bytes) != int(session["context_packet_byte_length"])
        or canonical_json_bytes(packet_document) != packet_bytes
    ):
        raise MissionAttemptRuntimeError(
            "context_packet_source_invalid",
            "the exact Session Context packet bytes or canonical encoding changed",
        )
    authority_vector = packet_document.get("authority_vector")
    sections = packet_document.get("sections")
    if not isinstance(authority_vector, Mapping) or not isinstance(sections, Mapping):
        raise MissionAttemptRuntimeError(
            "context_packet_source_invalid",
            "the exact Session Context packet lacks its authority or content sections",
        )
    if (
        authority_vector.get("context_manifest_sha256")
        != context_record["context_manifest_sha256"]
        or authority_vector.get("context_selection_policy_sha256")
        != manifest_document["selection_policy_sha256"]
    ):
        raise MissionAttemptRuntimeError(
            "context_packet_source_invalid",
            "the Context packet does not bind the persisted manifest and composition policy",
        )
    selected_records = sections.get("selected_records")
    if not isinstance(selected_records, Sequence) or isinstance(
        selected_records, (str, bytes, bytearray)
    ):
        raise MissionAttemptRuntimeError(
            "context_packet_source_invalid",
            "the Context packet selected-record inventory is invalid",
        )
    policy_records = [
        item
        for item in selected_records
        if isinstance(item, Mapping)
        and isinstance(item.get("reference"), Mapping)
        and item["reference"].get("kind") == "context_execution_policy"
    ]
    if len(policy_records) != 1 or not isinstance(
        policy_records[0].get("record"), Mapping
    ):
        raise MissionAttemptRuntimeError(
            "context_execution_policy_invalid",
            "the Context packet must expose one exact execution-policy record",
        )
    execution_policy = deep_thaw(policy_records[0]["record"])
    execution_policy_sha256 = _sha256(canonical_json_bytes(execution_policy))
    if execution_policy_sha256 != manifest_document["execution_policy_sha256"]:
        raise MissionAttemptRuntimeError(
            "context_execution_policy_invalid",
            "the Context execution-policy record differs from the persisted manifest",
        )
    contracts = _workstation_contracts()
    if type(adapter) is not contracts["ResearchAttemptAdapter"]:
        raise TypeError("Mission Attempt intent requires an exact ResearchAttemptAdapter")
    try:
        capability = adapter.input_capability(
            configuration.provider_id,
            configuration.provider_profile,
            configuration.model_profile,
        )
    except contracts["ResearchAttemptAdapterError"] as exc:
        raise MissionAttemptRuntimeError(
            "context_execution_policy_invalid",
            "current provider capability is unavailable for the frozen Context",
        ) from exc
    if (
        (
            capability.provider_id,
            capability.provider_profile,
            capability.model_profile,
            capability.reasoning_effort,
        )
        != (
            configuration.provider_id,
            configuration.provider_profile,
            configuration.model_profile,
            configuration.reasoning_effort,
        )
        or execution_policy.get("provider_id") != configuration.provider_id
        or execution_policy.get("provider_profile")
        != configuration.provider_profile
        or execution_policy.get("model_profile") != configuration.model_profile
        or execution_policy.get("reasoning_effort") != configuration.reasoning_effort
        or deep_thaw(execution_policy.get("execution_policy_requirements"))
        != deep_thaw(configuration.execution_policy_requirements)
        or execution_policy.get("provider_input_capability_sha256")
        != capability.digest
    ):
        raise MissionAttemptRuntimeError(
            "context_execution_policy_invalid",
            "the frozen provider configuration differs from Context execution authority",
        )
    attachment_by_digest: dict[str, Mapping[str, Any]] = {}
    for selected in selected_records:
        if not isinstance(selected, Mapping):
            raise MissionAttemptRuntimeError(
                "context_packet_source_invalid",
                "the Context packet contains a non-record selection",
            )
        reference = selected.get("reference")
        record = selected.get("record")
        if (
            not isinstance(reference, Mapping)
            or reference.get("kind") != "evidence"
        ):
            continue
        if not isinstance(record, Mapping) or not isinstance(
            record.get("blobs"), Sequence
        ):
            raise MissionAttemptRuntimeError(
                "context_packet_source_invalid",
                "a selected Evidence record lacks its exact blob inventory",
            )
        payload_sha256 = str(record.get("payload_sha256", ""))
        _require_digest(payload_sha256, "Context Evidence payload_sha256")
        for blob in record["blobs"]:
            if not isinstance(blob, Mapping) or blob.get("attachment") is None:
                continue
            digest = _require_digest(
                str(blob.get("sha256", "")),
                "Context Evidence blob sha256",
            )
            attachment = blob["attachment"]
            expected_logical_name = context_attachment_logical_name(digest)
            if (
                not isinstance(attachment, Mapping)
                or set(attachment) != {"logical_name"}
                or attachment.get("logical_name") != expected_logical_name
            ):
                raise MissionAttemptRuntimeError(
                    "context_attachment_invalid",
                    "a required Context attachment lacks its exact provider-safe logical name",
                )
            source_path = cas.path_for_digest(digest).resolve()
            try:
                source_bytes = source_path.read_bytes()
            except OSError as exc:
                raise MissionAttemptRuntimeError(
                    "context_attachment_unavailable",
                    f"a required Context attachment is unreadable: {exc}",
                ) from exc
            byte_length = blob.get("byte_length")
            if (
                isinstance(byte_length, bool)
                or not isinstance(byte_length, int)
                or byte_length < 0
                or len(source_bytes) != byte_length
                or _sha256(source_bytes) != digest
            ):
                raise MissionAttemptRuntimeError(
                    "context_attachment_changed",
                    "a required Context attachment differs from exact CAS truth",
                )
            ordinal = blob.get("ordinal")
            if isinstance(ordinal, bool) or not isinstance(ordinal, int) or ordinal < 0:
                raise MissionAttemptRuntimeError(
                    "context_attachment_invalid",
                    "a required Context attachment has an invalid ordinal",
                )
            material = {
                "logical_name": expected_logical_name,
                "source_path": str(source_path),
                "sha256": digest,
                "byte_length": byte_length,
                "media_type": blob.get("media_type"),
                "encoding": blob.get("encoding"),
            }
            previous = attachment_by_digest.get(digest)
            if previous is not None:
                comparable = {
                    key: material[key]
                    for key in (
                        "source_path",
                        "sha256",
                        "byte_length",
                        "media_type",
                        "encoding",
                    )
                }
                if comparable != {
                    key: previous[key]
                    for key in comparable
                }:
                    raise MissionAttemptRuntimeError(
                        "context_attachment_collision",
                        "one attachment digest has conflicting exact metadata",
                    )
                continue
            attachment_by_digest[digest] = material
    source_attachments = sorted(
        attachment_by_digest.values(), key=lambda item: str(item["logical_name"])
    )
    configuration_material = {
        "configuration_id": configuration.configuration_id,
        "source_commit": configuration.source_commit,
        "source_tree_sha256": configuration.source_tree_sha256,
        "provider_id": configuration.provider_id,
        "provider_profile": configuration.provider_profile,
        "model_profile": configuration.model_profile,
        "reasoning_effort": configuration.reasoning_effort,
        "sandbox_policy": configuration.sandbox_policy,
        "resource_request": deep_thaw(configuration.resource_request),
        "allowed_tools": list(configuration.allowed_tools),
        "network_policy": configuration.network_policy,
        "network_allowlist": list(configuration.network_allowlist),
        "cancellation_policy": deep_thaw(configuration.cancellation_policy),
        "execution_policy_requirements": deep_thaw(
            configuration.execution_policy_requirements
        ),
        "execution_policy_sha256": execution_policy_sha256,
        "context_composition_policy_sha256": manifest_document[
            "selection_policy_sha256"
        ],
        "provider_input_capability_sha256": capability.digest,
        "source_attachments": source_attachments,
        "working_directory": configuration.working_directory,
        "prompt_path": str(prompt_path),
        "prompt_digest": prompt_digest,
        "output_root": configuration.output_root,
        "result_schema_version": 5,
    }
    document: dict[str, Any] = {
        "schema_version": 5,
        "kind": "research_session_execution_intent",
        **deep_thaw(bindings.value),
        "topology": session["topology"],
        "session_function": session["session_function"],
        "input_references": deep_thaw(session["input_references"]),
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
    _require_current_prompt_assessment(
        adapter,
        validated.value,
        mission_bundle,
        prompt_bytes=packet_bytes,
    )
    return validated.value


def _require_current_prompt_assessment(
    adapter: Any,
    intent: ResearchSessionExecutionIntent,
    mission_bundle: MissionBundle,
    *,
    prompt_bytes: bytes | None = None,
) -> None:
    """Reissue provider truth and match the exact persisted Session assessment."""

    contracts = _workstation_contracts()
    if type(adapter) is not contracts["ResearchAttemptAdapter"]:
        raise TypeError("Mission Attempt assessment requires an exact adapter")
    sessions = [
        item
        for item in mission_bundle.document["sessions"]
        if item["session_id"] == intent.document["session_id"]
    ]
    if len(sessions) != 1:
        raise MissionAttemptRuntimeError(
            "mission_prompt_assessment_missing",
            "the persisted intent does not identify one exact Session assessment",
        )
    session = sessions[0]
    contexts = [
        item
        for item in mission_bundle.document["contexts"]
        if item["context_id"] == session["context_id"]
    ]
    if len(contexts) != 1:
        raise MissionAttemptRuntimeError(
            "mission_prompt_assessment_missing",
            "the persisted Session does not identify one exact Context assessment",
        )
    context = contexts[0]
    if prompt_bytes is None:
        try:
            prompt_bytes = Path(intent.document["prompt_path"]).read_bytes()
        except OSError as exc:
            raise MissionAttemptRuntimeError(
                "context_packet_source_invalid",
                f"the exact Session Context packet is unreadable: {exc}",
            ) from exc
    if (
        _sha256(prompt_bytes) != intent.document["prompt_digest"]
        or len(prompt_bytes) != session["context_packet_byte_length"]
    ):
        raise MissionAttemptRuntimeError(
            "context_packet_source_invalid",
            "the exact Session Context packet bytes changed before assessment",
        )
    try:
        capability = adapter.input_capability(
            intent.document["provider_id"],
            intent.document["provider_profile"],
            intent.document["model_profile"],
        )
        assessment = adapter.assess_prompt_bytes(
            capability.provider_id,
            capability.provider_profile,
            capability.model_profile,
            intent.document["prompt_digest"],
            prompt_bytes,
        )
        if type(assessment) is not contracts["PromptInputAssessment"]:
            raise TypeError("Workstation returned a non-exact PromptInputAssessment")
        adapter.verify_issued_prompt_assessment(
            assessment,
            prompt_digest=intent.document["prompt_digest"],
            prompt_bytes=prompt_bytes,
        )
    except (contracts["ResearchAttemptAdapterError"], TypeError) as exc:
        raise MissionAttemptRuntimeError(
            "mission_prompt_assessment_stale",
            "Workstation rejected the persisted Session prompt assessment",
        ) from exc
    stored_assessment = deep_thaw(context["prompt_input_assessment"])
    stored_digest = context["prompt_input_assessment_sha256"]
    if (
        capability.digest != intent.document["provider_input_capability_sha256"]
        or not assessment.fits
        or assessment.as_dict() != stored_assessment
        or assessment.digest != stored_digest
        or prompt_input_assessment_digest(stored_assessment) != stored_digest
        or session["prompt_input_assessment_sha256"] != stored_digest
    ):
        raise MissionAttemptRuntimeError(
            "mission_prompt_assessment_stale",
            "current provider assessment differs from the persisted Session binding",
        )


def _workstation_contracts() -> Mapping[str, Any]:
    try:
        from research_attempt_adapter import (
            AttemptIntent,
            CancellationPolicy,
            ExecutionFence,
            ExecutionPolicyRequirements,
            NetworkPolicy,
            ProviderInputCapability,
            PromptInputAssessment,
            ResourceRequest,
            ResearchAttemptAdapter,
            ResearchAttemptAdapterError,
            SandboxPolicy,
            SourceAttachment,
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
        "ProviderInputCapability": ProviderInputCapability,
        "PromptInputAssessment": PromptInputAssessment,
        "ResourceRequest": ResourceRequest,
        "ResearchAttemptAdapter": ResearchAttemptAdapter,
        "ResearchAttemptAdapterError": ResearchAttemptAdapterError,
        "SandboxPolicy": SandboxPolicy,
        "SourceAttachment": SourceAttachment,
    }


def workstation_attempt_intent(intent: ResearchSessionExecutionIntent) -> Any:
    """Map the exact MR v5 envelope into Workstation's public v5 binding."""

    if intent.document.get("schema_version") != 5:
        raise MissionAttemptRuntimeError(
            "attempt_contract_version_unsupported",
            "Workstation execution requires a generic v5 intent",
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
        reasoning_effort=document["reasoning_effort"],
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
        execution_policy_sha256=document["execution_policy_sha256"],
        context_composition_policy_sha256=document[
            "context_composition_policy_sha256"
        ],
        provider_input_capability_sha256=document[
            "provider_input_capability_sha256"
        ],
        source_attachments=tuple(
            contracts["SourceAttachment"](**deep_thaw(item))
            for item in document["source_attachments"]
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
    # The Workstation issuer deliberately exposes this receipt only while the
    # journal head is PREPARED.  After provider effect, the Store-issued
    # PreparedAttemptBinding is the immutable attestation of that prior state;
    # the current journal head is checked separately below the effect boundary.
    current_prepared_receipt = (
        adapter.issue_prepared_attempt_receipt(record.attempt_id)
        if prepared is not None and record.state.value == "prepared"
        else None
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
            and current_prepared_receipt is not None
            and (
                prepared.intent_binding_digest
                != current_prepared_receipt.intent_binding_digest
                or prepared.journal_record_sha256
                != current_prepared_receipt.journal_record_sha256
                or prepared.staged_inventory_sha256
                != current_prepared_receipt.staged_inventory_sha256
                or prepared.prepared_receipt_sha256
                != current_prepared_receipt.digest
            )
        )
    ):
        raise MissionAttemptRuntimeError(
            "workstation_fence_binding_mismatch",
            "Workstation fence is not the exact fence bound to the persisted intent",
        )
    return journal_fence


def _prepared_material(
    intent: ResearchSessionExecutionIntent,
    fence: Any,
    record: Any,
    *,
    mission_bundle: MissionBundle,
    adapter: Any,
) -> tuple[PreparedAttemptBinding, Any, Mapping[str, Any]]:
    if (
        record.fence_id != fence.fence_id
        or record.intent.binding_digest
        != workstation_attempt_intent(intent).binding_digest
    ):
        raise MissionAttemptRuntimeError(
            "workstation_fence_binding_mismatch",
            "prepared Attempt record is not bound to the supplied exact fence and intent",
        )
    receipt = adapter.verify_issued_prepared_attempt_receipt(
        adapter.issue_prepared_attempt_receipt(record.attempt_id)
    )
    sessions = [
        item
        for item in mission_bundle.document["sessions"]
        if item["session_id"] == intent.document["session_id"]
    ]
    if len(sessions) != 1:
        raise MissionAttemptRuntimeError(
            "mission_attempt_allocation_invalid",
            "prepared Attempt does not identify one exact Mission Session",
        )
    session = sessions[0]
    attempt_policy = deep_thaw(session["attempt_policy"])
    resource_envelope = deep_thaw(intent.document["resource_request"])
    reservation_vector = deep_thaw(
        derive_current_attempt_allocation(
            attempt_policy,
            **resource_envelope,
        )
    )
    resource_enforcement = {
        "sandbox_policy": intent.document["sandbox_policy"],
        "allowed_tools": deep_thaw(intent.document["allowed_tools"]),
        "network_policy": intent.document["network_policy"],
        "network_allowlist": deep_thaw(intent.document["network_allowlist"]),
        "execution_policy_requirements": deep_thaw(
            intent.document["execution_policy_requirements"]
        ),
        "execution_policy_sha256": intent.document["execution_policy_sha256"],
        "provider_input_capability_sha256": intent.document[
            "provider_input_capability_sha256"
        ],
    }
    allocation_body = {
        "allocation_id": f"allocation.{intent.document['session_id']}",
        "allocation_contract_version": 1,
        "intent_id": intent.document["intent_id"],
        "session_id": intent.document["session_id"],
        "session_revision": intent.document["session_revision"],
        "planned_session_digest": session_plan_digest(session),
        "attempt_policy": attempt_policy,
        "attempt_policy_sha256": _sha256(canonical_json_bytes(attempt_policy)),
        "authorization_id": intent.document["authorization_id"],
        "authorization_sha256": intent.document["authorization_digest"],
        "reservation_vector": reservation_vector,
        "reservation_vector_sha256": _sha256(
            canonical_json_bytes(reservation_vector)
        ),
        "resource_envelope": resource_envelope,
        "resource_envelope_sha256": _sha256(
            canonical_json_bytes(resource_envelope)
        ),
        "resource_enforcement": resource_enforcement,
        "resource_enforcement_sha256": _sha256(
            canonical_json_bytes(resource_enforcement)
        ),
    }
    allocation_sha256 = _sha256(canonical_json_bytes(allocation_body))
    allocation = deep_freeze(
        {**allocation_body, "allocation_sha256": allocation_sha256}
    )
    binding = PreparedAttemptBinding(
        contract_version=2,
        binding_id=f"attempt-binding.{record.attempt_id}",
        intent_id=intent.document["intent_id"],
        intent_digest=intent.digest_sha256,
        project_id=intent.document["project_id"],
        mission_id=intent.document["mission_id"],
        session_id=intent.document["session_id"],
        session_revision=intent.document["session_revision"],
        attempt_id=receipt.attempt_id,
        attempt_chain_id=receipt.chain_id,
        attempt_sequence=receipt.attempt_sequence,
        previous_attempt_id=receipt.previous_attempt_id,
        allocation_id=allocation_body["allocation_id"],
        allocation_sha256=allocation_sha256,
        fence_id=fence.fence_id,
        fence_digest=fence.binding_digest,
        coordination_id=intent.document["coordination_id"],
        coordination_digest=intent.document["coordination_digest"],
        authorization_id=intent.document["authorization_id"],
        authorization_digest=intent.document["authorization_digest"],
        intent_binding_digest=receipt.intent_binding_digest,
        journal_record_sha256=receipt.journal_record_sha256,
        staged_inventory_sha256=receipt.staged_inventory_sha256,
        prepared_receipt_sha256=receipt.digest,
    )
    return binding, receipt, allocation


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
    adapter: Any,
    record: Any,
    events: Sequence[Any],
    fence: Any,
    repo_root: Path | str,
) -> tuple[ResearchAttemptResultEnvelope, bytes, tuple[Any, ...], Any | None]:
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
    current_result = int(intent.document["result_schema_version"]) == 5
    termination_observation = (
        adapter.issue_attempt_termination_observation(record.attempt_id)
        if current_result and record.state.value in CURRENT_TERMINAL_ATTEMPT_STATES
        else None
    )
    events_by_sequence = {event.sequence: event for event in events}
    selected_event = None
    if termination_observation is not None:
        selected_sequence = (
            termination_observation.late_observation_sequence
            or termination_observation.primary_observation_sequence
            or termination_observation.termination_event_sequence
        )
        selected_event = events_by_sequence.get(selected_sequence)
        if selected_event is None:
            raise MissionAttemptRuntimeError(
                "workstation_termination_observation_stale",
                "issued termination observation does not resolve its selected journal event",
            )
        lifecycle = termination_observation.attempt_state.value
        late = termination_observation.late_observation_sequence is not None
        terminal = True
        provider_effect = {
            "none": "none",
            "known": "known_terminal",
            "unknown": "unknown",
        }[termination_observation.provider_effect_certainty.value]
    else:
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
        selected_event = late_event or next(
            (event for event in reversed(events) if event.artifacts),
            None,
        )
        provider_effect = (
            "unknown"
            if lifecycle == "unknown"
            else "known_terminal"
            if terminal
            else "none"
        )
    unknown = lifecycle == "unknown"
    artifact_event = selected_event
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
    if termination_observation is not None:
        termination_event = events_by_sequence[
            termination_observation.termination_event_sequence
        ]
        started_at = (
            None
            if termination_observation.provider_effect_certainty.value == "none"
            else started_at
        )
        finished_at = termination_event.recorded_at
    else:
        finished_at = events[-1].recorded_at if terminal else None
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
        "schema_version": int(intent.document["result_schema_version"]),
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
        "provider_profile": intent.document["provider_profile"],
        "model_profile": intent.document["model_profile"],
        "reasoning_effort": intent.document["reasoning_effort"],
        "provider_attempt_ref": (
            selected_event.provider_ref
            if selected_event is not None
            else record.provider_ref
        ),
        **(
            {
                "termination_observation_contract": (
                    CURRENT_TERMINATION_OBSERVATION_CONTRACT
                ),
                "termination_observation": (
                    termination_observation.as_dict()
                    if termination_observation is not None
                    else None
                ),
                "termination_observation_sha256": (
                    termination_observation.digest
                    if termination_observation is not None
                    else None
                ),
            }
            if current_result
            else {}
        ),
        "lifecycle": lifecycle,
        "terminal": terminal,
        "late": late,
        "unknown_effect": unknown,
        "provider_effect": provider_effect,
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
        termination_observation=termination_observation,
        attempt_adapter=adapter if current_result else None,
    )
    if not validated.ok or validated.value is None:
        assert validated.failure is not None
        raise MissionAttemptRuntimeError(
            validated.failure.code,
            f"{validated.failure.location}: {validated.failure.message}",
        )
    return validated.value, lifecycle_bytes, artifacts, termination_observation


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
            media_type=artifact.media_type,
            encoding=artifact.encoding,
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
            "journal_schema_version": 6,
        },
        "activity": {"kind": "sealed_attempt_materialization"},
        "agent": {"id": actor},
        "tool": {
            "id": "research_attempt_adapter",
            "binding_version": 4,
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
        "model": {
            "profile": intent.document["model_profile"],
            "reasoning_effort": intent.document["reasoning_effort"],
        },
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
        "workstation_journal_schema_version": 6,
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
    material = deep_thaw(snapshot.evidence_binding)
    if material.pop("binding_contract_version", None) != 7:
        raise MissionAttemptRuntimeError(
            "attempt_evidence_binding_invalid",
            "current Attempt Evidence binding contract version is invalid",
        )
    return AttemptEvidenceBinding(**material)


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
    result, lifecycle_bytes, artifacts, termination_observation = _result_from_workstation(
        intent,
        adapter=adapter,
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
            reservation_ids = tuple(
                sorted(
                    item["reservation_id"]
                    for item in mission_bundle.document["reservations"]
                    if item["session_id"] == intent.document["session_id"]
                )
            )
            settlement_id = f"settlement.{record.attempt_id}"
            transition = issue_attempt_settlement_transition(
                mission_bundle,
                None,
                intent,
                result,
                evidence_binding=evidence_binding,
                settlement_id=settlement_id,
                reservation_ids=reservation_ids,
                prepared_binding=prepared,
                termination_observation=termination_observation,
                attempt_adapter=adapter,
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
                writes=_settlement_writes(store, transition.value.after_mission),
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


def prepare_mission_session_attempt(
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
    """Persist one fresh Session intent and Workstation preparation, without dispatch."""

    existing = store.read_mission_attempt_snapshot(session_id=session_id)
    if existing.intent is not None:
        raise MissionAttemptRuntimeError(
            "mission_attempt_already_started",
            "use reconcile_mission_session_attempt for a persisted Session intent",
        )
    intent = build_mission_session_execution_intent(
        mission_bundle,
        store=store,
        session_id=session_id,
        configuration=configuration,
        adapter=adapter,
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
    _require_current_prompt_assessment(adapter, intent, mission_bundle)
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
    _require_current_prompt_assessment(adapter, intent, mission_bundle)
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
    prepared, prepared_receipt, allocation = _prepared_material(
        intent,
        fence,
        record,
        mission_bundle=mission_bundle,
        adapter=adapter,
    )
    store.persist_prepared_attempt_binding(
        prepared,
        prepared_receipt=prepared_receipt,
        allocation=allocation,
        lease=lease,
        command_id=f"mission-attempt.prepared.{record.attempt_id}",
        actor=actor,
        **_preconditions(store),
    )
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


def dispatch_prepared_mission_session_attempt(
    *,
    store: WorkspaceStore,
    lease: WriterLease,
    adapter: Any,
    mission_bundle: MissionBundle,
    session_id: str,
    repo_root: Path | str,
    actor: str = "mission-attempt-runtime",
) -> MissionAttemptRuntimeOutcome:
    """Deliberately dispatch one exact prepared Attempt once, then finalize it."""

    snapshot = store.read_mission_attempt_snapshot(session_id=session_id)
    if snapshot.intent is None or snapshot.prepared_binding is None:
        raise MissionAttemptRuntimeError(
            "mission_attempt_not_prepared",
            "dispatch requires a persisted intent and prepared binding; reconcile preparation first",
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
    _require_caller_mission_lineage(mission_bundle, intent)
    _require_current_prompt_assessment(adapter, intent, mission_bundle)
    if type(snapshot.prepared_binding) is not PreparedAttemptBinding:
        raise MissionAttemptRuntimeError(
            "persisted_prepared_binding_invalid",
            "persisted prepared Attempt binding is not the exact issued contract",
        )
    prepared = snapshot.prepared_binding
    record = adapter.journal.get_attempt(prepared.attempt_id)
    runtime_snapshot = store.read_mission_runtime_snapshot()
    current_mission = runtime_snapshot.mission_bundle
    if snapshot.settlement is not None:
        # The Store settlement is the durable terminal authority for this
        # exact intent/result/Evidence chain.  Later semantic closure or
        # Strategy revision may legitimately make the intent's historical
        # Branch/Strategy revisions non-current; an idempotent replay must not
        # reinterpret that already-settled Attempt as fresh forward work.
        if record.state.value == "prepared":
            raise MissionAttemptRuntimeError(
                "settled_attempt_journal_invalid",
                "a settled Attempt cannot have a prepared Workstation journal head",
            )
    elif record.state.value == "prepared":
        admitted = validate_intent_against_research_control(
            intent,
            current_mission,
            control_snapshot=runtime_snapshot.research_control,
        )
    else:
        # Once the journal has crossed the provider-effect boundary, a retry of
        # this deliberate operation is reconciliation.  It must bind the
        # Store's current Mission lineage, but a later pause or settlement must
        # not manufacture a second launch requirement.
        admitted = validate_frozen_intent_binding(intent, current_mission)
    if snapshot.settlement is None:
        if not admitted.ok:
            assert admitted.failure is not None
            raise MissionAttemptRuntimeError(
                admitted.failure.code,
                admitted.failure.message,
            )
    fence = _validated_workstation_fence_for_record(
        intent,
        adapter=adapter,
        record=record,
        prepared=prepared,
    )
    provider_launch_performed = False
    if record.state.value == "prepared":
        _require_current_prompt_assessment(adapter, intent, current_mission)
        record = adapter.dispatch(record.attempt_id)
        provider_launch_performed = True
    elif record.state.value in {
        "launch_requested",
        "running",
        "cancel_requested",
        "unknown",
    }:
        # A lost caller reply may retry this deliberate operation after the
        # journal already crossed the effect boundary.  Observe/reconcile that
        # exact Attempt; never call dispatch a second time.
        record = adapter.reconcile(record.attempt_id)
    return _finalize_result(
        store=store,
        lease=lease,
        adapter=adapter,
        mission_bundle=current_mission,
        intent=intent,
        prepared=prepared,
        fence=fence,
        record=record,
        repo_root=repo_root,
        actor=actor,
        provider_launch_performed=provider_launch_performed,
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
    _require_caller_mission_lineage(mission_bundle, intent)
    _require_current_prompt_assessment(adapter, intent, mission_bundle)
    runtime_snapshot = store.read_mission_runtime_snapshot()
    current_mission = runtime_snapshot.mission_bundle
    if snapshot.settlement is None:
        retained = validate_frozen_intent_binding(intent, current_mission)
        if not retained.ok:
            assert retained.failure is not None
            raise MissionAttemptRuntimeError(
                retained.failure.code,
                retained.failure.message,
            )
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
            _require_current_prompt_assessment(adapter, intent, current_mission)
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
        prepared, prepared_receipt, allocation = _prepared_material(
            intent,
            fence,
            prepared_record,
            mission_bundle=current_mission,
            adapter=adapter,
        )
        store.persist_prepared_attempt_binding(
            prepared,
            prepared_receipt=prepared_receipt,
            allocation=allocation,
            lease=lease,
            command_id=f"mission-attempt.prepared.{record.attempt_id}",
            actor=actor,
            **_preconditions(store),
        )
    else:
        if type(snapshot.prepared_binding) is not PreparedAttemptBinding:
            raise MissionAttemptRuntimeError(
                "persisted_prepared_binding_invalid",
                "persisted prepared Attempt binding is not the exact issued contract",
            )
        prepared = snapshot.prepared_binding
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
        mission_bundle=current_mission,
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
    "dispatch_prepared_mission_session_attempt",
    "prepare_mission_session_attempt",
    "reconcile_mission_session_attempt",
    "workstation_attempt_intent",
    "workstation_execution_fence",
]
