"""Provider protocol; provider implementations own external process effects."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from .models import AttemptIntent, ProviderObservation, ResourceEnforcementReport


@dataclass(frozen=True)
class LaunchRequest:
    attempt_id: str
    chain_id: str
    attempt_sequence: int
    fence_id: str
    binding_digest: str
    intent: AttemptIntent
    output_directory: str


@dataclass(frozen=True)
class ProviderRequest:
    attempt_id: str
    provider_ref: str | None
    binding_digest: str
    output_directory: str


@runtime_checkable
class AttemptProvider(Protocol):
    @property
    def provider_id(self) -> str:
        ...

    def enforcement_report(self, intent: AttemptIntent) -> ResourceEnforcementReport:
        ...

    def launch(self, request: LaunchRequest) -> ProviderObservation:
        ...

    def cancel(self, request: ProviderRequest) -> ProviderObservation:
        ...

    def reconcile(self, request: ProviderRequest) -> ProviderObservation:
        ...
