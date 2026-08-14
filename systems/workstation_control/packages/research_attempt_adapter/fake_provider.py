"""Deterministic fake provider used for lifecycle and crash-window proof."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from .errors import ProviderEffectUnknownError, ProviderRejectedError
from .models import (
    EnforcementLevel,
    ProviderExecutionSpec,
    ProviderInputCapability,
    PromptInputAssessment,
    PromptMeasurementProfile,
    PromptTransport,
    ProviderObservation,
    ProviderState,
    ResourceEnforcementReport,
    canonical_json_bytes,
    measure_prompt_units,
    sha256_bytes,
)
from .provider import LaunchRequest, ProviderRequest


@dataclass
class FakeProviderBackend:
    observations: dict[str, ProviderObservation] = field(default_factory=dict)
    binding_digests: dict[str, str] = field(default_factory=dict)
    max_output_bytes: dict[str, int] = field(default_factory=dict)
    output_limit_digests: dict[str, str] = field(default_factory=dict)
    launch_calls: int = 0
    cancel_calls: int = 0
    reconcile_calls: int = 0
    assessment_calls: int = 0
    next_launch_error: str | None = None
    next_cancel_error: str | None = None
    on_launch: Callable[[LaunchRequest], None] | None = None
    on_assess: Callable[[PromptInputAssessment], PromptInputAssessment] | None = None
    hard_resource_enforcement: bool = True
    hard_execution_policy_enforcement: bool = True
    sandbox_enforced: bool = True


class FakeAttemptProvider:
    def __init__(
        self,
        backend: FakeProviderBackend | None = None,
        *,
        provider_id: str = "fake_provider",
        input_capability: ProviderInputCapability | None = None,
    ) -> None:
        self.backend = backend or FakeProviderBackend()
        self._provider_id = provider_id
        self._input_capability = input_capability or ProviderInputCapability(
            provider_id=provider_id,
            provider_profile="fake-provider.v1",
            model_profile="fake-model.v1",
            reasoning_effort="not_applicable",
            prompt_transport=PromptTransport.STDIN_PROMPT,
            max_prompt_bytes=1_048_576,
            prompt_measurement_profile=PromptMeasurementProfile.UTF8_BYTES_V1,
            max_prompt_units=1_048_576,
            qualification_receipt_sha256=sha256_bytes(
                b"fake-provider-input-qualification.v1"
            ),
            max_attachment_count=128,
            max_attachment_bytes=67_108_864,
            supported_media_types=(
                "application/json",
                "application/octet-stream",
                "application/x-ndjson",
                "image/jpeg",
                "image/png",
                "text/plain",
            ),
            supported_encodings=("utf-8",),
            binary_encoding_supported=True,
            staged_input_supported=True,
        )
        if (
            type(self._input_capability) is not ProviderInputCapability
            or self._input_capability.provider_id != provider_id
        ):
            raise ValueError("fake provider input capability identity is invalid")

    @property
    def provider_id(self) -> str:
        return self._provider_id

    def _ref(self, attempt_id: str) -> str:
        return f"fake:{attempt_id}"

    @staticmethod
    def _output_limit_digest(
        attempt_id: str,
        binding_digest: str,
        max_output_bytes: int,
    ) -> str:
        return sha256_bytes(
            canonical_json_bytes(
                {
                    "schema": "wc.fake_provider_output_limit.v1",
                    "attempt_id": attempt_id,
                    "binding_digest": binding_digest,
                    "max_output_bytes": max_output_bytes,
                }
            )
        )

    def _bind_output_limit(self, request: LaunchRequest) -> int:
        attempt_id = request.attempt_id
        binding_digest = request.execution_spec.binding_digest
        maximum = request.execution_spec.resource_request.max_output_bytes
        expected_digest = self._output_limit_digest(
            attempt_id,
            binding_digest,
            maximum,
        )
        existing_binding = self.backend.binding_digests.get(attempt_id)
        existing_maximum = self.backend.max_output_bytes.get(attempt_id)
        existing_digest = self.backend.output_limit_digests.get(attempt_id)
        if any(
            value is not None
            for value in (existing_binding, existing_maximum, existing_digest)
        ) and (
            existing_binding != binding_digest
            or existing_maximum != maximum
            or existing_digest != expected_digest
        ):
            raise ProviderRejectedError(
                "fake_output_limit_binding_changed",
                "The fake provider output limit differs from its exact launch binding.",
            )
        self.backend.binding_digests[attempt_id] = binding_digest
        self.backend.max_output_bytes[attempt_id] = maximum
        self.backend.output_limit_digests[attempt_id] = expected_digest
        return maximum

    def _require_output_limit(self, attempt_id: str, binding_digest: str) -> int:
        maximum = self.backend.max_output_bytes.get(attempt_id)
        stored_binding = self.backend.binding_digests.get(attempt_id)
        stored_digest = self.backend.output_limit_digests.get(attempt_id)
        if maximum is None or stored_binding != binding_digest or stored_digest != (
            self._output_limit_digest(attempt_id, binding_digest, maximum)
        ):
            raise ProviderRejectedError(
                "fake_output_limit_binding_changed",
                "The fake provider output limit binding is absent or has drifted.",
            )
        return maximum

    def _validate_observation_output(
        self,
        attempt_id: str,
        binding_digest: str,
        observation: ProviderObservation,
    ) -> ProviderObservation:
        maximum = self._require_output_limit(attempt_id, binding_digest)
        aggregate = sum(artifact.size_bytes for artifact in observation.artifacts)
        if aggregate > maximum:
            raise ProviderRejectedError(
                "fake_output_limit_exceeded",
                "The fake provider observation exceeds its exact hard output limit.",
            )
        return observation

    def enforcement_report(
        self,
        execution_spec: ProviderExecutionSpec,
    ) -> ResourceEnforcementReport:
        level = (
            EnforcementLevel.HARD
            if self.backend.hard_resource_enforcement
            else EnforcementLevel.UNSUPPORTED
        )
        policy_level = (
            EnforcementLevel.HARD
            if self.backend.hard_execution_policy_enforcement
            else EnforcementLevel.UNSUPPORTED
        )
        return ResourceEnforcementReport(
            provider_id=self.provider_id,
            provider_profile=execution_spec.provider_profile,
            vcpu=level,
            memory_mb=level,
            disk_mb=level,
            timeout_seconds=level,
            max_output_bytes=level,
            tool_policy=policy_level,
            network_policy=policy_level,
            sandbox_policy=execution_spec.sandbox_policy,
            sandbox_enforced=self.backend.sandbox_enforced,
        )

    def input_capability(
        self,
        provider_profile: str,
        model_profile: str,
    ) -> ProviderInputCapability:
        if (
            provider_profile != self._input_capability.provider_profile
            or model_profile != self._input_capability.model_profile
        ):
            raise ProviderRejectedError(
                "fake_input_capability_unavailable",
                "The fake provider does not own that exact input profile.",
            )
        return self._input_capability

    def assess_prompt(
        self,
        provider_profile: str,
        model_profile: str,
        prompt_digest: str,
        prompt_bytes: bytes,
    ) -> PromptInputAssessment:
        self.backend.assessment_calls += 1
        capability = self.input_capability(provider_profile, model_profile)
        if type(prompt_bytes) is not bytes or sha256_bytes(prompt_bytes) != prompt_digest:
            raise ProviderRejectedError(
                "fake_prompt_mismatch",
                "The fake prompt bytes do not match their exact digest.",
            )
        measured_units = measure_prompt_units(
            capability.prompt_measurement_profile,
            prompt_bytes,
        )
        assessment = PromptInputAssessment(
            provider_id=self.provider_id,
            provider_profile=provider_profile,
            model_profile=model_profile,
            reasoning_effort=capability.reasoning_effort,
            provider_input_capability_sha256=capability.digest,
            prompt_digest=prompt_digest,
            prompt_byte_length=len(prompt_bytes),
            prompt_transport=capability.prompt_transport,
            prompt_measurement_profile=capability.prompt_measurement_profile,
            measured_units=measured_units,
            fits=(
                len(prompt_bytes) <= capability.max_prompt_bytes
                and measured_units <= capability.max_prompt_units
            ),
        )
        if self.backend.on_assess is not None:
            return self.backend.on_assess(assessment)
        return assessment

    def launch(self, request: LaunchRequest) -> ProviderObservation:
        self.backend.launch_calls += 1
        issued_assessment = self.assess_prompt(
            request.execution_spec.provider_profile,
            request.execution_spec.model_profile,
            request.prompt_digest,
            request.prompt_bytes,
        )
        if issued_assessment != request.prompt_input_assessment:
            raise ProviderRejectedError(
                "fake_prompt_assessment_mismatch",
                "The fake prompt assessment does not match provider truth.",
            )
        self._bind_output_limit(request)
        if self.backend.on_launch is not None:
            self.backend.on_launch(request)
        self._require_output_limit(
            request.attempt_id,
            request.execution_spec.binding_digest,
        )
        if self.backend.next_launch_error == "unknown":
            self.backend.next_launch_error = None
            raise ProviderEffectUnknownError(
                "fake_launch_unknown",
                "The fake launch effect is deliberately unknown.",
            )
        if self.backend.next_launch_error == "rejected":
            self.backend.next_launch_error = None
            raise ProviderRejectedError(
                "fake_launch_rejected",
                "The fake launch was rejected before an effect occurred.",
            )
        observation = self.backend.observations.get(request.attempt_id)
        if observation is None:
            observation = ProviderObservation(
                provider_id=self.provider_id,
                provider_ref=self._ref(request.attempt_id),
                state=ProviderState.RUNNING,
                detail_code="fake_running",
            )
            self.backend.observations[request.attempt_id] = observation
        return self._validate_observation_output(
            request.attempt_id,
            request.execution_spec.binding_digest,
            observation,
        )

    def cancel(self, request: ProviderRequest) -> ProviderObservation:
        self.backend.cancel_calls += 1
        if self.backend.next_cancel_error == "unknown":
            self.backend.next_cancel_error = None
            raise ProviderEffectUnknownError(
                "fake_cancel_unknown",
                "The fake cancellation effect is deliberately unknown.",
            )
        if self.backend.next_cancel_error == "rejected":
            self.backend.next_cancel_error = None
            raise ProviderRejectedError(
                "fake_cancel_rejected",
                "The fake cancellation was rejected before an effect occurred.",
            )
        existing = self.backend.observations.get(request.attempt_id)
        if existing is None:
            return ProviderObservation(
                provider_id=self.provider_id,
                provider_ref=request.provider_ref or self._ref(request.attempt_id),
                state=ProviderState.NOT_FOUND,
                detail_code="fake_not_found",
            )
        self._validate_observation_output(
            request.attempt_id,
            request.binding_digest,
            existing,
        )
        cancelled = ProviderObservation(
            provider_id=self.provider_id,
            provider_ref=existing.provider_ref,
            state=ProviderState.CANCELLED,
            detail_code="fake_cancelled",
        )
        self.backend.observations[request.attempt_id] = cancelled
        return self._validate_observation_output(
            request.attempt_id,
            request.binding_digest,
            cancelled,
        )

    def reconcile(self, request: ProviderRequest) -> ProviderObservation:
        self.backend.reconcile_calls += 1
        observation = self.backend.observations.get(request.attempt_id)
        if observation is None:
            return ProviderObservation(
                provider_id=self.provider_id,
                provider_ref=request.provider_ref or self._ref(request.attempt_id),
                state=ProviderState.NOT_FOUND,
                detail_code="fake_not_found",
            )
        return self._validate_observation_output(
            request.attempt_id,
            request.binding_digest,
            observation,
        )

    def set_observation(
        self,
        attempt_id: str,
        observation: ProviderObservation,
    ) -> None:
        binding_digest = self.backend.binding_digests.get(attempt_id)
        if binding_digest is not None:
            self._validate_observation_output(
                attempt_id,
                binding_digest,
                observation,
            )
        self.backend.observations[attempt_id] = observation
