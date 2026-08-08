"""Exact Card 13 to Workstation Control Attempt integration.

Card 13 owns the frozen process, authorization, arm identities, and semantic
admission barrier. Workstation Control owns concrete Attempt persistence,
provider effects, fencing, retry identity, and late/unknown evidence. This
module translates between those owners without defining another schema,
scheduler, journal, provider, or proof-state path.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from systems.workstation_control.packages.research_attempt_adapter import (
    AttemptEvent,
    AttemptIntent,
    AttemptRecord,
    AttemptState,
    CancellationPolicy,
    ExecutionFence,
    NetworkPolicy,
    QualificationScope,
    ResearchAttemptAdapter,
    ResourceRequest,
    SandboxPolicy,
    canonical_json_bytes as workstation_json_bytes,
    sha256_bytes as workstation_sha256,
    sha256_file,
)

from .card13_contract import (
    Card13ContractDocument,
    DiscoveryFitnessFreeze,
    validate_card13_attempt_result,
    validate_card13_execution_intent,
)
from .card13_attempt_reconciliation import WorkstationCard13ReconciliationPort
from .card13_lifecycle import (
    Card13Authorization,
    Card13DispatchAttemptBinding,
    Card13LifecycleController,
    Card13Posture,
    CoordinationOwner,
)
from .card13_qualification import (
    AttemptResultObservation,
    Card13QualificationCoordinator,
    Card13QualificationPlan,
    DispatchReceipt,
    MissionSupportArm,
)
from .json_support import canonical_json_bytes


class Card13AttemptBridgeError(RuntimeError):
    """An exact cross-owner binding or admission invariant failed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _digest(value: Mapping[str, Any] | Sequence[Any]) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


@dataclass(frozen=True, slots=True)
class AttemptRuntimeBinding:
    """Explicit non-schema runtime material supplied by the integration owner."""

    arm_key: str
    working_directory: str
    prompt_path: str
    output_root: str
    qualification_scope: QualificationScope

    def __post_init__(self) -> None:
        if not self.arm_key or self.arm_key.count("::") != 1:
            raise ValueError("runtime binding arm_key must use case_id::arm_id")
        for field in ("working_directory", "prompt_path", "output_root"):
            if not Path(getattr(self, field)).is_absolute():
                raise ValueError(f"runtime binding {field} must be absolute")
        if not isinstance(self.qualification_scope, QualificationScope):
            raise TypeError("qualification_scope must be Workstation-owned")


@dataclass(frozen=True, slots=True)
class EvidenceOnlyAttemptEvent:
    attempt_id: str
    event_sequence: int
    event_type: str
    lifecycle: str
    artifact_sha256s: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AttemptAdmission:
    attempt_id: str
    admitted: bool
    reason: str
    observation: AttemptResultObservation | None
    validated_result: Card13ContractDocument | None
    evidence_only: tuple[EvidenceOnlyAttemptEvent, ...]


class Card13AttemptBridge:
    """QualificationDispatchPort backed by the canonical Attempt adapter."""

    def __init__(
        self,
        *,
        repo_root: Path | str,
        attempt_adapter: ResearchAttemptAdapter,
        freeze: DiscoveryFitnessFreeze,
        plan: Card13QualificationPlan,
        authorization: Card13Authorization,
        lifecycle: Card13LifecycleController,
        dispatch_capability_digest: str,
        intent_documents: Mapping[str, Mapping[str, Any]],
        runtime_bindings: Mapping[str, AttemptRuntimeBinding],
    ) -> None:
        if type(freeze) is not DiscoveryFitnessFreeze:
            raise TypeError("freeze must be a validated DiscoveryFitnessFreeze")
        if type(plan) is not Card13QualificationPlan:
            raise TypeError("plan must be a Card13QualificationPlan")
        if type(authorization) is not Card13Authorization:
            raise TypeError("authorization must be a Card13Authorization")
        if type(lifecycle) is not Card13LifecycleController:
            raise TypeError("lifecycle must be the durable Card13 lifecycle controller")
        if lifecycle.authorization != authorization:
            raise Card13AttemptBridgeError(
                "lifecycle_authorization_mismatch",
                "lifecycle controller belongs to another authorization",
            )
        if lifecycle.snapshot.posture is not Card13Posture.SHADOW_ACTIVE:
            raise Card13AttemptBridgeError(
                "lifecycle_not_active", "lifecycle must be shadow-active before dispatch"
            )
        if authorization.shadow_epoch.owner is not CoordinationOwner.SHADOW_QUALIFICATION:
            raise Card13AttemptBridgeError(
                "coordination_epoch_invalid", "authorization has no shadow epoch"
            )
        self.repo_root = Path(repo_root).resolve()
        self.attempt_adapter = attempt_adapter
        self.freeze = freeze
        self.plan = plan
        self.authorization = authorization
        self.lifecycle = lifecycle
        self.dispatch_capability_digest = dispatch_capability_digest
        self._validate_process_freeze()

        if set(intent_documents) != set(plan.arm_keys):
            raise Card13AttemptBridgeError(
                "intent_set_incomplete",
                "bridge requires one frozen v2 intent for every plan arm",
            )
        if set(runtime_bindings) != set(plan.arm_keys):
            raise Card13AttemptBridgeError(
                "runtime_binding_set_incomplete",
                "bridge requires one explicit runtime binding for every plan arm",
            )
        self._intents: dict[str, Card13ContractDocument] = {}
        self._runtime: dict[str, AttemptRuntimeBinding] = {}
        for arm in plan.arms:
            raw = intent_documents[arm.arm_key]
            validated = validate_card13_execution_intent(raw, repo_root=self.repo_root)
            if not validated.ok or validated.value is None:
                detail = getattr(validated.failure, "message", "invalid v2 intent")
                raise Card13AttemptBridgeError("intent_invalid", detail)
            runtime = runtime_bindings[arm.arm_key]
            if runtime.arm_key != arm.arm_key:
                raise Card13AttemptBridgeError(
                    "runtime_binding_mismatch", "runtime binding belongs to another arm"
                )
            self._validate_arm_binding(arm, validated.value, runtime)
            self._intents[arm.arm_key] = validated.value
            self._runtime[arm.arm_key] = runtime

        self._dispatches: dict[str, Card13DispatchAttemptBinding] = {}
        self._receipts: dict[str, DispatchReceipt] = {}
        self._fences: dict[str, ExecutionFence] = {}
        self._retry_attempt_ids: set[str] = set()

    @property
    def dispatch_bindings(self) -> tuple[Card13DispatchAttemptBinding, ...]:
        """Immutable plan-order bindings for harness collection/readback."""

        return tuple(
            self._dispatches[key]
            for key in self.plan.arm_keys
            if key in self._dispatches
        )

    @property
    def attempt_ids(self) -> tuple[str, ...]:
        return tuple(item.attempt_id for item in self.dispatch_bindings)

    def attempt_id_for_arm_key(self, arm_key: str) -> str:
        try:
            return self._dispatches[arm_key].attempt_id
        except KeyError as exc:
            raise Card13AttemptBridgeError(
                "arm_not_dispatched", "the arm has no primary Attempt"
            ) from exc

    @property
    def attempt_collection_sha256(self) -> str:
        if tuple(self._dispatches) != self.plan.arm_keys:
            raise Card13AttemptBridgeError(
                "attempt_collection_incomplete",
                "attempt collection cannot seal before complete plan dispatch",
            )
        return _digest(
            {
                "kind": "card13_attempt_collection",
                "plan_digest": self.plan.plan_digest,
                "attempts": [
                    {
                        "arm_key": item.arm_key,
                        "attempt_id": item.attempt_id,
                        "attempt_chain_id": item.attempt_chain_id,
                        "attempt_sequence": item.attempt_sequence,
                        "fence_id": item.fence_id,
                        "intent_binding_sha256": item.intent_binding_sha256,
                        "fence_binding_sha256": item.fence_binding_sha256,
                    }
                    for item in self.dispatch_bindings
                ],
            }
        )

    @property
    def retry_attempt_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._retry_attempt_ids))

    def submit(
        self,
        arm: MissionSupportArm,
        *,
        authorization_capability_digest: str,
        now: datetime,
    ) -> DispatchReceipt:
        if authorization_capability_digest != self.dispatch_capability_digest:
            raise Card13AttemptBridgeError(
                "dispatch_capability_mismatch", "dispatch capability is not binding"
            )
        expected = next(
            (item for item in self.plan.arms if item.arm_key == arm.arm_key), None
        )
        if expected is None or expected != arm:
            raise Card13AttemptBridgeError(
                "arm_not_preregistered", "arm is outside the frozen plan"
            )
        existing = self._receipts.get(arm.arm_key)
        if existing is not None:
            return existing

        runtime = self._runtime[arm.arm_key]
        if runtime.qualification_scope is QualificationScope.RESTRICTED:
            raise Card13AttemptBridgeError(
                "restricted_scope_unauthorized",
                "MR v2 has no authenticated restricted-custody declaration",
            )
        if runtime.qualification_scope is not QualificationScope.NONSECRET:
            raise Card13AttemptBridgeError(
                "qualification_scope_invalid", "scope must be explicit and typed"
            )
        intent = self._derive_attempt_intent(arm)
        fence = self._derive_fence(intent)
        installed = self.attempt_adapter.install_fence(fence)
        if installed.binding_digest != fence.binding_digest:
            raise Card13AttemptBridgeError(
                "provider_fence_mismatch", "installed fence changed identity"
            )
        prepared = self.attempt_adapter.prepare(intent, fence_id=fence.fence_id)
        if prepared.state is not AttemptState.PREPARED:
            raise Card13AttemptBridgeError(
                "attempt_not_prepared", "primary Attempt did not persist before launch"
            )
        binding = Card13DispatchAttemptBinding(
            arm_key=arm.arm_key,
            attempt_id=prepared.attempt_id,
            attempt_chain_id=prepared.chain_id,
            attempt_sequence=prepared.attempt_sequence,
            fence_id=fence.fence_id,
            intent_binding_sha256=prepared.intent.binding_digest,
            fence_binding_sha256=fence.binding_digest,
        )
        self.lifecycle.record_dispatch_binding(binding, now=now)
        record = self.attempt_adapter.dispatch(prepared.attempt_id)
        if (
            record.attempt_id != binding.attempt_id
            or record.chain_id != binding.attempt_chain_id
            or record.attempt_sequence != binding.attempt_sequence
            or record.intent.binding_digest != binding.intent_binding_sha256
        ):
            raise Card13AttemptBridgeError(
                "provider_attempt_identity_mismatch",
                "provider dispatch changed the durably bound primary Attempt",
            )
        provider_reference_digest = _digest(
            {
                "attempt_id": record.attempt_id,
                "provider_ref": record.provider_ref,
                "state": record.state.value,
                "intent_binding_sha256": binding.intent_binding_sha256,
            }
        )
        receipt = DispatchReceipt(
            arm_key=arm.arm_key,
            attempt_id=binding.attempt_id,
            execution_intent_digest=arm.execution_intent_digest,
            provider_reference_digest=provider_reference_digest,
        )
        self._dispatches[arm.arm_key] = binding
        self._receipts[arm.arm_key] = receipt
        self._fences[arm.arm_key] = fence
        return receipt

    def abort_dispatch(self, *, reason: str, now: datetime) -> bool:
        """Fence the complete frozen provider lane after any partial dispatch."""

        fences: dict[str, ExecutionFence] = {}
        for arm in self.plan.arms:
            fence = self._derive_fence(self._derive_attempt_intent(arm))
            existing = fences.setdefault(fence.fence_id, fence)
            if existing.binding_digest != fence.binding_digest:
                raise Card13AttemptBridgeError(
                    "provider_fence_collision",
                    "frozen arms derive conflicting provider fences",
                )
        provider = WorkstationCard13ReconciliationPort(
            attempt_adapter=self.attempt_adapter,
            authorization=self.authorization,
            provider_fences=tuple(fences.values()),
            dispatch_bindings=self.lifecycle.snapshot.dispatch_bindings,
        )
        return self.lifecycle.abort_dispatch(
            provider=provider,
            reason=reason,
            now=now,
        )

    def ingest_eligible_result(
        self,
        coordinator: Card13QualificationCoordinator,
        attempt_id: str,
    ) -> AttemptAdmission:
        if attempt_id in self._retry_attempt_ids:
            return self._not_admitted(attempt_id, "retry_evidence_only", force_all=True)
        arm_key = next(
            (
                key
                for key, binding in self._dispatches.items()
                if binding.attempt_id == attempt_id
            ),
            None,
        )
        if arm_key is None:
            raise Card13AttemptBridgeError(
                "attempt_not_primary", "Attempt is not a preregistered primary dispatch"
            )
        record = self.attempt_adapter.reconcile(attempt_id)
        events = tuple(self.attempt_adapter.journal.events(attempt_id))
        evidence = self._evidence_only(events)
        if record.state in {AttemptState.UNKNOWN, AttemptState.FENCED}:
            return AttemptAdmission(
                attempt_id, False, "unknown_or_fenced", None, None, evidence
            )
        if record.state not in {
            AttemptState.SUCCEEDED,
            AttemptState.FAILED,
            AttemptState.CANCELLED,
        }:
            return AttemptAdmission(
                attempt_id, False, "attempt_not_terminal", None, None, evidence
            )
        terminal_event = next(
            (
                event
                for event in reversed(events)
                if not event.evidence_only
                and event.state is record.state
                and event.event_type != "late_result"
            ),
            None,
        )
        if terminal_event is None or not terminal_event.artifacts:
            return AttemptAdmission(
                attempt_id,
                False,
                "terminal_without_semantic_output",
                None,
                None,
                evidence,
            )
        verified_artifacts = self.attempt_adapter.verify_sealed_artifacts(
            attempt_id,
            terminal_event.artifacts,
        )
        output_digest = workstation_sha256(
            workstation_json_bytes(
                {
                    "schema": "wc.research_attempt_semantic_output.v1",
                    "artifacts": [item.as_dict() for item in verified_artifacts],
                }
            )
        )
        result_document = self._result_document(
            arm_key=arm_key,
            record=record,
            events=events,
            terminal_event=terminal_event,
            output_digest=output_digest,
        )
        validated = validate_card13_attempt_result(
            result_document,
            repo_root=self.repo_root,
            intent=self._intents[arm_key],
        )
        if not validated.ok or validated.value is None:
            detail = getattr(validated.failure, "message", "invalid attempt result")
            raise Card13AttemptBridgeError("attempt_result_invalid", detail)
        observation = AttemptResultObservation(
            arm_key=arm_key,
            attempt_id=record.attempt_id,
            output_digest=output_digest,
            opaque_output_ref=f"attempt-output:{record.attempt_id}",
        )
        coordinator.ingest_result(observation)
        return AttemptAdmission(
            attempt_id,
            True,
            "eligible_primary_result",
            observation,
            validated.value,
            evidence,
        )

    def evidence_only_events(
        self, attempt_id: str
    ) -> tuple[EvidenceOnlyAttemptEvent, ...]:
        return self._evidence_only(
            tuple(self.attempt_adapter.journal.events(attempt_id)),
            force_all=attempt_id in self._retry_attempt_ids,
        )

    def retry_byte_identical(self, attempt_id: str) -> AttemptRecord:
        """Reserve a Workstation retry; never admit it into the frozen arm."""

        previous = self.attempt_adapter.journal.get_attempt(attempt_id)
        retry = self.attempt_adapter.retry(attempt_id)
        if (
            retry.attempt_id == previous.attempt_id
            or retry.chain_id != previous.chain_id
            or retry.previous_attempt_id != previous.attempt_id
            or retry.attempt_sequence != previous.attempt_sequence + 1
            or retry.intent.binding_digest != previous.intent.binding_digest
        ):
            raise Card13AttemptBridgeError(
                "retry_identity_invalid", "Workstation retry changed semantic content"
            )
        self._retry_attempt_ids.add(retry.attempt_id)
        return retry

    def _validate_process_freeze(self) -> None:
        configuration = self.freeze.configuration.document
        manifest = self.freeze.manifest.document
        if self.plan.configuration_digest != configuration["configuration_sha256"]:
            raise Card13AttemptBridgeError(
                "plan_freeze_mismatch", "plan does not bind the frozen configuration"
            )
        scope = self.authorization.scope
        if (
            scope.qualification_plan_digest != self.plan.plan_digest
            or scope.configuration_digest != configuration["configuration_sha256"]
            or scope.source_commit != configuration["source_commit"]
            or scope.provider_id != configuration["provider_id"]
            or scope.provider_profile != configuration["provider_profile"]
            or tuple(scope.arm_keys) != tuple(self.plan.arm_keys)
        ):
            raise Card13AttemptBridgeError(
                "authorization_freeze_mismatch",
                "Card13 authorization does not bind the complete frozen plan",
            )
        if manifest["configuration_sha256"] != configuration["configuration_sha256"]:
            raise Card13AttemptBridgeError(
                "freeze_pair_mismatch", "configuration and manifest are not paired"
            )

    def _validate_arm_binding(
        self,
        arm: MissionSupportArm,
        validated: Card13ContractDocument,
        runtime: AttemptRuntimeBinding,
    ) -> None:
        document = validated.document
        configuration = self.freeze.configuration.document
        manifest = self.freeze.manifest.document
        exact = {
            "case_id": arm.case_id,
            "arm_id": arm.arm_id,
            "session_id": arm.session_id,
            "session_revision": arm.session_revision,
            "preselection_sha256": arm.preselection_digest,
            "semantic_intent_sha256": arm.execution_intent_digest,
            "configuration_sha256": configuration["configuration_sha256"],
            "manifest_sha256": manifest["manifest_sha256"],
            "source_commit": configuration["source_commit"],
            "source_tree_sha256": configuration["source_tree_sha256"],
            "provider_id": configuration["provider_id"],
            "provider_profile": configuration["provider_profile"],
            "model_profile": configuration["model_profile"],
            "network_policy": configuration["network_policy"],
            "coordination_epoch": self.authorization.shadow_epoch.epoch_id,
            "project_id": self.authorization.scope.project_id,
        }
        for field, expected in exact.items():
            if document[field] != expected:
                raise Card13AttemptBridgeError(
                    "intent_freeze_mismatch", f"intent {field} does not bind the freeze"
                )
        if set(document["allowed_tools"]) != set(configuration["tool_profile"]):
            raise Card13AttemptBridgeError(
                "tool_profile_mismatch", "intent tools do not equal the frozen tool profile"
            )
        budget = configuration["budget_profile"]
        request = document["resource_request"]
        if (
            request["timeout_seconds"] != budget["timeout_seconds"]
            or request["max_output_bytes"] != budget["max_output_bytes"]
        ):
            raise Card13AttemptBridgeError(
                "budget_profile_mismatch", "intent ceilings do not equal the frozen budget"
            )
        if document["network_policy"] == "allowlisted":
            raise Card13AttemptBridgeError(
                "network_allowlist_not_frozen",
                "the process freeze does not contain the exact network allowlist",
            )
        if arm.case_id not in manifest["case_ids"]:
            raise Card13AttemptBridgeError(
                "case_not_manifested", "intent case is outside the frozen manifest"
            )
        arm_spec = next(
            (item for item in manifest["arm_specs"] if item["arm_id"] == arm.arm_id),
            None,
        )
        if arm_spec is None:
            raise Card13AttemptBridgeError(
                "arm_not_manifested", "intent arm is outside the frozen manifest"
            )
        if arm_spec["context_manifest_sha256"] != arm.context_digest:
            raise Card13AttemptBridgeError(
                "context_manifest_mismatch", "arm context does not bind the manifest"
            )
        if sha256_file(Path(runtime.prompt_path)) != arm.packet_digest:
            raise Card13AttemptBridgeError(
                "packet_digest_mismatch", "prompt packet does not match the frozen arm"
            )

    def _derive_attempt_intent(self, arm: MissionSupportArm) -> AttemptIntent:
        document = self._intents[arm.arm_key].document
        runtime = self._runtime[arm.arm_key]
        request = document["resource_request"]
        cancellation = document["cancellation_policy"]
        return AttemptIntent(
            intent_id=document["intent_id"],
            intent_digest=document["semantic_intent_sha256"],
            configuration_digest=document["configuration_sha256"],
            manifest_digest=document["manifest_sha256"],
            case_id=document["case_id"],
            case_digest=document["question_sha256"],
            arm_id=document["arm_id"],
            arm_digest=arm.session_digest,
            coordination_epoch=document["coordination_epoch"],
            coordination_epoch_digest=_digest(
                self.authorization.shadow_epoch.to_mapping()
            ),
            authorization_epoch=self.authorization.authorization_id,
            authorization_digest=self.authorization.authorization_digest,
            source_commit=document["source_commit"],
            source_digest=document["source_tree_sha256"],
            provider_id=document["provider_id"],
            provider_profile=document["provider_profile"],
            model_profile=document["model_profile"],
            sandbox_policy=SandboxPolicy(document["sandbox_policy"]),
            resource_request=ResourceRequest(**dict(request)),
            allowed_tools=tuple(document["allowed_tools"]),
            network_policy=NetworkPolicy(document["network_policy"]),
            network_allowlist=tuple(document["network_allowlist"]),
            cancellation_policy=CancellationPolicy(**dict(cancellation)),
            qualification_scope=runtime.qualification_scope,
            working_directory=runtime.working_directory,
            prompt_path=runtime.prompt_path,
            prompt_digest=arm.packet_digest,
            output_root=runtime.output_root,
        )

    def _derive_fence(self, intent: AttemptIntent) -> ExecutionFence:
        body = {
            "provider_id": intent.provider_id,
            "coordination_epoch": intent.coordination_epoch,
            "coordination_epoch_digest": intent.coordination_epoch_digest,
            "authorization_epoch": intent.authorization_epoch,
            "authorization_digest": intent.authorization_digest,
            "source_commit": intent.source_commit,
            "source_digest": intent.source_digest,
        }
        return ExecutionFence(
            fence_id="card13-fence:" + _digest(body)[:24],
            **body,
        )

    def _result_document(
        self,
        *,
        arm_key: str,
        record: AttemptRecord,
        events: tuple[AttemptEvent, ...],
        terminal_event: AttemptEvent,
        output_digest: str,
    ) -> Mapping[str, Any]:
        intent = self._intents[arm_key].document
        fence = self._fences[arm_key]
        event_body = {
            "attempt_id": record.attempt_id,
            "events": [
                {
                    "sequence": item.sequence,
                    "event_type": item.event_type,
                    "state": item.state.value,
                    "recorded_at": item.recorded_at,
                    "provider_ref": item.provider_ref,
                    "provider_state": (
                        item.provider_state.value if item.provider_state else None
                    ),
                    "detail_code": item.detail_code,
                    "evidence_only": item.evidence_only,
                    "exit_code": item.exit_code,
                    "artifacts": [artifact.as_dict() for artifact in item.artifacts],
                }
                for item in events
            ],
        }
        raw = workstation_json_bytes(event_body)
        started = next(
            (
                item.recorded_at
                for item in events
                if item.event_type == "launch_requested"
            ),
            None,
        )
        lifecycle = {
            AttemptState.SUCCEEDED: "succeeded",
            AttemptState.FAILED: "failed",
            AttemptState.CANCELLED: "cancelled",
        }[record.state]
        return MappingProxyType(
            {
                "schema_version": 2,
                "kind": "research_attempt_result_envelope",
                "attempt_owner": "workstation_control",
                "attempt_id": record.attempt_id,
                "attempt_chain_id": record.chain_id,
                "attempt_sequence": record.attempt_sequence,
                "execution_intent_id": intent["intent_id"],
                "session_id": intent["session_id"],
                "configuration_sha256": intent["configuration_sha256"],
                "manifest_sha256": intent["manifest_sha256"],
                "case_id": intent["case_id"],
                "arm_id": intent["arm_id"],
                "coordination_epoch": intent["coordination_epoch"],
                "authorization_sha256": intent["authorization_sha256"],
                "provider_fence_sha256": fence.binding_digest,
                "provider_id": intent["provider_id"],
                "provider_attempt_ref": terminal_event.provider_ref or record.provider_ref,
                "lifecycle": lifecycle,
                "terminal": True,
                "late": False,
                "unknown_effect": False,
                "provider_effect": "known_terminal",
                "input_artifact_sha256": intent["source_tree_sha256"],
                "output_artifact_sha256": output_digest,
                "receipt_sha256": None,
                "raw_measurement_refs": [
                    {
                        "kind": "events",
                        "uri": f"attempt://{record.attempt_id}/events",
                        "sha256": workstation_sha256(raw),
                        "byte_length": len(raw),
                    }
                ],
                "lifecycle_evidence_sha256": workstation_sha256(raw),
                "semantic_intent_sha256": intent["semantic_intent_sha256"],
                "retry_of_attempt_id": None,
                "started_at": started,
                "finished_at": terminal_event.recorded_at,
                "settlement_state": "eligible",
                "canonical_effect": "none",
                "mathematical_effect": "none",
                "strategy_effect": "none",
            }
        )

    def _not_admitted(
        self, attempt_id: str, reason: str, *, force_all: bool = False
    ) -> AttemptAdmission:
        return AttemptAdmission(
            attempt_id,
            False,
            reason,
            None,
            None,
            self._evidence_only(
                tuple(self.attempt_adapter.journal.events(attempt_id)),
                force_all=force_all,
            ),
        )

    @staticmethod
    def _evidence_only(
        events: tuple[AttemptEvent, ...],
        *,
        force_all: bool = False,
    ) -> tuple[EvidenceOnlyAttemptEvent, ...]:
        return tuple(
            EvidenceOnlyAttemptEvent(
                attempt_id=item.attempt_id,
                event_sequence=item.sequence,
                event_type=item.event_type,
                lifecycle=item.state.value,
                artifact_sha256s=tuple(artifact.sha256 for artifact in item.artifacts),
            )
            for item in events
            if force_all
            or item.evidence_only
            or item.event_type == "late_result"
            or item.state in {AttemptState.UNKNOWN, AttemptState.FENCED}
        )
