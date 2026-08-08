"""Card 13 recovery over Workstation Control's canonical Attempt journal.

This module owns no provider, scheduler, Attempt identity, or persistence.  It
maps the Card 13 lifecycle port onto the existing Workstation
``ResearchAttemptAdapter`` so a restored shadow controller can fence and
observe its exact Attempts without ever issuing a launch or retry.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence

from systems.workstation_control.packages.research_attempt_adapter import (
    AttemptRecord,
    AttemptState,
    ExecutionFence,
    ResearchAttemptAdapter,
    ResearchAttemptAdapterError,
)

from .card13_lifecycle import (
    AttemptLifecycle,
    AttemptObservation,
    Card13Authorization,
    Card13DispatchAttemptBinding,
    Card13LifecycleError,
    ProviderFenceReceipt,
    ProviderReconciliation,
)
from .json_support import canonical_json_bytes


def _digest(value: object) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


_LIFECYCLE_BY_ATTEMPT_STATE = {
    AttemptState.PREPARED: AttemptLifecycle.PLANNED,
    AttemptState.LAUNCH_REQUESTED: AttemptLifecycle.LEASED,
    AttemptState.RUNNING: AttemptLifecycle.RUNNING,
    AttemptState.CANCEL_REQUESTED: AttemptLifecycle.RUNNING,
    AttemptState.SUCCEEDED: AttemptLifecycle.SUCCEEDED,
    AttemptState.FAILED: AttemptLifecycle.FAILED,
    AttemptState.CANCELLED: AttemptLifecycle.CANCELLED,
    AttemptState.UNKNOWN: AttemptLifecycle.UNKNOWN,
    AttemptState.FENCED: AttemptLifecycle.FENCED,
}

_RECONCILABLE_STATES = frozenset(
    {
        AttemptState.LAUNCH_REQUESTED,
        AttemptState.RUNNING,
        AttemptState.CANCEL_REQUESTED,
        AttemptState.UNKNOWN,
    }
)


class WorkstationCard13ReconciliationPort:
    """Strict recovery view over one frozen Card 13 authorization.

    ``provider_fences`` are the Workstation-owned fences derived from the
    frozen execution intents.  Supplying them up front lets recovery revoke
    the provider lane even when a process stopped before its first Attempt was
    prepared.  ``dispatch_bindings`` are the lifecycle controller's durable
    primary bindings; they are checked against the Workstation journal rather
    than copied into another store.
    """

    def __init__(
        self,
        *,
        attempt_adapter: ResearchAttemptAdapter,
        authorization: Card13Authorization,
        provider_fences: Sequence[ExecutionFence],
        dispatch_bindings: Sequence[Card13DispatchAttemptBinding] = (),
    ) -> None:
        if not isinstance(attempt_adapter, ResearchAttemptAdapter):
            raise TypeError("attempt_adapter must be ResearchAttemptAdapter")
        if type(authorization) is not Card13Authorization:
            raise TypeError("authorization must be Card13Authorization")
        fences = tuple(provider_fences)
        if not fences or any(type(item) is not ExecutionFence for item in fences):
            raise TypeError("provider_fences must contain validated ExecutionFence values")
        if len({item.fence_id for item in fences}) != len(fences):
            raise ValueError("provider_fences must have unique fence IDs")
        bindings = tuple(dispatch_bindings)
        if any(type(item) is not Card13DispatchAttemptBinding for item in bindings):
            raise TypeError("dispatch_bindings must be Card13DispatchAttemptBinding values")
        if len({item.attempt_id for item in bindings}) != len(bindings):
            raise ValueError("dispatch bindings must have unique Attempt IDs")
        if len({item.arm_key for item in bindings}) != len(bindings):
            raise ValueError("dispatch bindings must have unique arm keys")

        self.attempt_adapter = attempt_adapter
        self.authorization = authorization
        self._shadow_epoch_digest = _digest(authorization.shadow_epoch.to_mapping())
        self._fences = {item.fence_id: item for item in fences}
        self._bindings = {item.attempt_id: item for item in bindings}
        self._binding_by_arm = {item.arm_key: item for item in bindings}
        self._arm_order = {
            arm_key: index for index, arm_key in enumerate(authorization.scope.arm_keys)
        }

        for fence in fences:
            self._validate_expected_fence(fence)
        for binding in bindings:
            if binding.arm_key not in self._arm_order:
                raise Card13LifecycleError(
                    "dispatch_binding_scope",
                    "a durable dispatch binding is outside the authorization scope",
                )
            if binding.attempt_sequence != 1:
                raise Card13LifecycleError(
                    "dispatch_binding_not_primary",
                    "Card 13 dispatch bindings must identify primary Attempts",
                )
            expected_fence = self._fences.get(binding.fence_id)
            if (
                expected_fence is None
                or expected_fence.binding_digest != binding.fence_binding_sha256
            ):
                raise Card13LifecycleError(
                    "dispatch_fence_binding_mismatch",
                    "a durable dispatch binding has another provider fence",
                )

    def fence(
        self,
        *,
        operation_id: str,
        fence_generation: int,
        reason: str,
    ) -> ProviderFenceReceipt:
        self._validate_call(operation_id, fence_generation)
        if not isinstance(reason, str) or not reason or any(
            char in reason for char in "\x00\r\n"
        ):
            raise Card13LifecycleError("invalid_fence_reason", "fence reason is invalid")

        # Detect an authorization/binding conflict before issuing cancellation.
        self._records()
        for expected in self._fences.values():
            persisted = self._ensure_expected_fence(expected)
            if persisted.binding_digest != expected.binding_digest:
                raise Card13LifecycleError(
                    "provider_fence_binding_mismatch",
                    "the Workstation journal contains another provider fence binding",
                )
            self.attempt_adapter.revoke_fence(expected.fence_id)
            persisted, active = self.attempt_adapter.journal.get_fence(
                expected.fence_id
            )
            if persisted.binding_digest != expected.binding_digest or active:
                raise Card13LifecycleError(
                    "provider_fence_failed",
                    "the exact Workstation provider fence is not durably revoked",
                )

        return ProviderFenceReceipt(
            operation_id=operation_id,
            fence_generation=fence_generation,
            accepted=True,
            provider_dispatch_blocked=True,
        )

    def reconcile(
        self,
        *,
        operation_id: str,
        fence_generation: int,
    ) -> ProviderReconciliation:
        self._validate_call(operation_id, fence_generation)
        for expected in self._fences.values():
            try:
                persisted, active = self.attempt_adapter.journal.get_fence(
                    expected.fence_id
                )
            except ResearchAttemptAdapterError as exc:
                raise Card13LifecycleError(
                    "provider_fence_missing",
                    "reconciliation requires the exact Workstation provider fence",
                ) from exc
            if persisted.binding_digest != expected.binding_digest or active:
                raise Card13LifecycleError(
                    "provider_fence_not_binding",
                    "reconciliation cannot proceed before provider dispatch is blocked",
                )

        for record in self._records():
            if record.state in _RECONCILABLE_STATES:
                # Workstation reconcile is observation-only and never launches.
                self.attempt_adapter.reconcile(record.attempt_id)

        records = self._records()
        observations = tuple(self._observation(item) for item in records)
        return ProviderReconciliation(
            operation_id=operation_id,
            fence_generation=fence_generation,
            attempts=observations,
        )

    def _validate_call(self, operation_id: str, fence_generation: int) -> None:
        if operation_id != self.authorization.scope.operation_id:
            raise Card13LifecycleError(
                "provider_operation_mismatch",
                "provider recovery belongs to another Card 13 operation",
            )
        if (
            isinstance(fence_generation, bool)
            or not isinstance(fence_generation, int)
            or fence_generation < 1
        ):
            raise Card13LifecycleError(
                "provider_fence_generation_invalid",
                "provider fence generation must be positive",
            )

    def _validate_expected_fence(self, fence: ExecutionFence) -> None:
        scope = self.authorization.scope
        if (
            fence.provider_id != scope.provider_id
            or fence.coordination_epoch != self.authorization.shadow_epoch.epoch_id
            or fence.coordination_epoch_digest != self._shadow_epoch_digest
            or fence.authorization_epoch != self.authorization.authorization_id
            or fence.authorization_digest != self.authorization.authorization_digest
            or fence.source_commit != scope.source_commit
        ):
            raise Card13LifecycleError(
                "provider_fence_scope_mismatch",
                "provider fence does not bind the exact Card 13 authorization",
            )

    def _ensure_expected_fence(self, expected: ExecutionFence) -> ExecutionFence:
        try:
            persisted, _active = self.attempt_adapter.journal.get_fence(
                expected.fence_id
            )
        except ResearchAttemptAdapterError as exc:
            if exc.code != "unknown_fence":
                raise
            persisted = self.attempt_adapter.install_fence(expected)
        return persisted

    def _records(self) -> tuple[AttemptRecord, ...]:
        records: list[AttemptRecord] = []
        primary_by_arm: dict[str, str] = {}
        for record in self.attempt_adapter.journal.list_attempts():
            if (
                record.fence_id in self._fences
                and record.intent.authorization_epoch
                != self.authorization.authorization_id
            ):
                raise Card13LifecycleError(
                    "provider_fence_ownership_conflict",
                    "the Card 13 provider fence is attached to another authorization",
                )
            if record.intent.authorization_epoch != self.authorization.authorization_id:
                continue
            arm_key = self._validate_record(record)
            if record.attempt_sequence == 1:
                prior = primary_by_arm.setdefault(arm_key, record.attempt_id)
                if prior != record.attempt_id:
                    raise Card13LifecycleError(
                        "duplicate_primary_attempt",
                        "the authorization contains multiple primary Attempts for one arm",
                    )
            records.append(record)
        return tuple(
            sorted(
                records,
                key=lambda item: (
                    self._arm_order[f"{item.intent.case_id}::{item.intent.arm_id}"],
                    item.attempt_sequence,
                    item.attempt_id,
                ),
            )
        )

    def _validate_record(self, record: AttemptRecord) -> str:
        intent = record.intent
        arm_key = f"{intent.case_id}::{intent.arm_id}"
        scope = self.authorization.scope
        if (
            intent.authorization_digest != self.authorization.authorization_digest
            or intent.configuration_digest != scope.configuration_digest
            or intent.source_commit != scope.source_commit
            or intent.provider_id != scope.provider_id
            or intent.provider_profile != scope.provider_profile
            or intent.coordination_epoch != self.authorization.shadow_epoch.epoch_id
            or intent.coordination_epoch_digest != self._shadow_epoch_digest
            or arm_key not in self._arm_order
        ):
            raise Card13LifecycleError(
                "attempt_authorization_mismatch",
                "the Workstation journal contains another Attempt binding under this authorization",
            )
        expected_fence = self._fences.get(record.fence_id)
        if expected_fence is None:
            raise Card13LifecycleError(
                "attempt_fence_scope_mismatch",
                "an authorization-bound Attempt uses an unrecognized provider fence",
            )
        try:
            persisted_fence, _active = self.attempt_adapter.journal.get_fence(
                record.fence_id
            )
        except ResearchAttemptAdapterError as exc:
            raise Card13LifecycleError(
                "attempt_fence_missing",
                "an authorization-bound Attempt has no Workstation provider fence",
            ) from exc
        if persisted_fence.binding_digest != expected_fence.binding_digest:
            raise Card13LifecycleError(
                "attempt_fence_binding_mismatch",
                "an authorization-bound Attempt has another provider fence binding",
            )

        binding = self._bindings.get(record.attempt_id)
        bound_arm = self._binding_by_arm.get(arm_key)
        if binding is not None:
            if (
                binding.arm_key != arm_key
                or binding.attempt_chain_id != record.chain_id
                or binding.attempt_sequence != record.attempt_sequence
                or binding.fence_id != record.fence_id
                or binding.intent_binding_sha256 != intent.binding_digest
                or binding.fence_binding_sha256 != expected_fence.binding_digest
            ):
                raise Card13LifecycleError(
                    "attempt_dispatch_binding_mismatch",
                    "the Workstation Attempt changed a durable dispatch binding",
                )
        elif record.attempt_sequence == 1 and bound_arm is not None:
            raise Card13LifecycleError(
                "attempt_primary_binding_conflict",
                "the Workstation primary Attempt conflicts with the durable arm binding",
            )
        elif record.attempt_sequence > 1 and bound_arm is not None:
            if (
                record.chain_id != bound_arm.attempt_chain_id
                or intent.binding_digest != bound_arm.intent_binding_sha256
            ):
                raise Card13LifecycleError(
                    "attempt_retry_binding_mismatch",
                    "a retry changed the durable primary Attempt binding",
                )
        return arm_key

    def _observation(self, record: AttemptRecord) -> AttemptObservation:
        events = tuple(self.attempt_adapter.journal.events(record.attempt_id))
        late_result_count = 0
        for event in events:
            guarded = event.event_type == "late_result" or event.state in {
                AttemptState.UNKNOWN,
                AttemptState.FENCED,
            }
            if guarded and not event.evidence_only:
                raise Card13LifecycleError(
                    "attempt_evidence_boundary",
                    "unknown, fenced, and late Attempt events must remain Evidence-only",
                )
            if event.event_type == "late_result":
                late_result_count += 1

        lifecycle = _LIFECYCLE_BY_ATTEMPT_STATE[record.state]
        evidence_only = (
            record.attempt_sequence > 1
            or lifecycle in {AttemptLifecycle.UNKNOWN, AttemptLifecycle.FENCED}
            or late_result_count > 0
        )
        return AttemptObservation(
            attempt_id=record.attempt_id,
            arm_key=f"{record.intent.case_id}::{record.intent.arm_id}",
            lifecycle=lifecycle,
            unknown_effect=lifecycle is AttemptLifecycle.UNKNOWN,
            evidence_only=evidence_only,
            late_result_count=late_result_count,
        )
