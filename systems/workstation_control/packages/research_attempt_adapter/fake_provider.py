"""Deterministic fake provider used for lifecycle and crash-window proof."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from .errors import ProviderEffectUnknownError, ProviderRejectedError
from .models import (
    AttemptIntent,
    EnforcementLevel,
    ProviderObservation,
    ProviderState,
    ResourceEnforcementReport,
)
from .provider import LaunchRequest, ProviderRequest


@dataclass
class FakeProviderBackend:
    observations: dict[str, ProviderObservation] = field(default_factory=dict)
    binding_digests: dict[str, str] = field(default_factory=dict)
    launch_calls: int = 0
    cancel_calls: int = 0
    reconcile_calls: int = 0
    next_launch_error: str | None = None
    next_cancel_error: str | None = None
    on_launch: Callable[[LaunchRequest], None] | None = None
    hard_resource_enforcement: bool = True
    hard_execution_policy_enforcement: bool = True
    sandbox_enforced: bool = True


class FakeAttemptProvider:
    def __init__(
        self,
        backend: FakeProviderBackend | None = None,
        *,
        provider_id: str = "fake_provider",
    ) -> None:
        self.backend = backend or FakeProviderBackend()
        self._provider_id = provider_id

    @property
    def provider_id(self) -> str:
        return self._provider_id

    def _ref(self, attempt_id: str) -> str:
        return f"fake:{attempt_id}"

    def enforcement_report(self, intent: AttemptIntent) -> ResourceEnforcementReport:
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
            provider_profile=intent.provider_profile,
            vcpu=level,
            memory_mb=level,
            disk_mb=level,
            timeout_seconds=level,
            max_output_bytes=level,
            tool_policy=policy_level,
            network_policy=policy_level,
            sandbox_policy=intent.sandbox_policy,
            sandbox_enforced=self.backend.sandbox_enforced,
        )

    def launch(self, request: LaunchRequest) -> ProviderObservation:
        self.backend.launch_calls += 1
        if self.backend.on_launch is not None:
            self.backend.on_launch(request)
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
        existing_digest = self.backend.binding_digests.get(request.attempt_id)
        if existing_digest is not None and existing_digest != request.binding_digest:
            raise ProviderRejectedError(
                "fake_attempt_conflict",
                "The fake provider Attempt identity conflicts with prior content.",
            )
        self.backend.binding_digests[request.attempt_id] = request.binding_digest
        observation = self.backend.observations.get(request.attempt_id)
        if observation is None:
            observation = ProviderObservation(
                provider_id=self.provider_id,
                provider_ref=self._ref(request.attempt_id),
                state=ProviderState.RUNNING,
                detail_code="fake_running",
            )
            self.backend.observations[request.attempt_id] = observation
        return observation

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
        cancelled = ProviderObservation(
            provider_id=self.provider_id,
            provider_ref=existing.provider_ref,
            state=ProviderState.CANCELLED,
            detail_code="fake_cancelled",
        )
        self.backend.observations[request.attempt_id] = cancelled
        return cancelled

    def reconcile(self, request: ProviderRequest) -> ProviderObservation:
        self.backend.reconcile_calls += 1
        return self.backend.observations.get(
            request.attempt_id,
            ProviderObservation(
                provider_id=self.provider_id,
                provider_ref=request.provider_ref or self._ref(request.attempt_id),
                state=ProviderState.NOT_FOUND,
                detail_code="fake_not_found",
            ),
        )

    def set_observation(
        self,
        attempt_id: str,
        observation: ProviderObservation,
    ) -> None:
        self.backend.observations[attempt_id] = observation
