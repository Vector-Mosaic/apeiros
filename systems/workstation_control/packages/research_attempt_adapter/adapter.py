"""Concrete Attempt lifecycle coordinator over the append-only journal."""

from __future__ import annotations

import hashlib
import os
import stat
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Callable, Iterable

from .errors import (
    AttemptBlockedError,
    ContractError,
    ProviderEffectUnknownError,
    ProviderRejectedError,
)
from .journal import SCHEMA_VERSION, AttemptJournal
from .models import (
    AttemptEvent,
    AttemptIntent,
    AttemptRecord,
    AttemptState,
    AttemptTerminationClass,
    AttemptTerminationObservation,
    ExecutionFence,
    OutputArtifact,
    ProviderEffectCertainty,
    ProviderExecutionSpec,
    ProviderInputCapability,
    PreparedAttemptReceipt,
    PromptInputAssessment,
    ProviderObservation,
    ProviderState,
    SourceAttachment,
    StagedInputAttachment,
    TERMINAL_STATES,
    _attempt_event_digest,
    _attempt_event_history_digest,
    _issue_attempt_termination_observation,
    _issue_prepared_attempt_receipt,
    _issue_prompt_input_assessment,
    _attempt_record_history_digest,
    _staged_attempt_inventory_digest,
    canonical_json_bytes,
    measure_prompt_units,
    sha256_bytes,
)
from .provider import AttemptProvider, LaunchRequest, ProviderRequest
from .source_verifier import SourceVerifier


FailureInjector = Callable[[str, AttemptRecord], None]
_ARTIFACT_STORE_SUFFIX = ".research-attempt-artifacts"
_INPUT_STAGE_STORE_SUFFIX = ".research-attempt-inputs"


class ResearchAttemptAdapter:
    """Own concrete Attempt effects without owning research policy."""

    def __init__(
        self,
        journal: AttemptJournal,
        providers: Iterable[AttemptProvider],
        *,
        source_verifier: SourceVerifier,
        failure_injector: FailureInjector | None = None,
    ) -> None:
        self.journal = journal
        self._providers: dict[str, AttemptProvider] = {}
        for provider in providers:
            if provider.provider_id in self._providers:
                raise ContractError(
                    "duplicate_provider",
                    "A provider ID may be registered only once.",
                )
            self._providers[provider.provider_id] = provider
        self._failure_injector = failure_injector
        self._source_verifier = source_verifier
        journal_parent_path = self.journal.path.parent
        self._require_directory_without_reparse(
            journal_parent_path,
            unavailable_code="artifact_store_unavailable",
        )
        journal_parent = journal_parent_path.resolve(strict=True)
        self._artifact_store_root = (
            journal_parent / f".{self.journal.path.name}{_ARTIFACT_STORE_SUFFIX}"
        )
        self._ensure_sealed_directory(self._artifact_store_root)
        self._input_stage_store_root = (
            journal_parent / f".{self.journal.path.name}{_INPUT_STAGE_STORE_SUFFIX}"
        )
        self._ensure_input_directory(self._input_stage_store_root)
        if self._paths_overlap(
            self._artifact_store_root.resolve(strict=True),
            self._input_stage_store_root.resolve(strict=True),
        ):
            raise ContractError(
                "input_stage_boundary_overlap",
                "Input staging and output artifact custody must be disjoint.",
            )

    def _inject(self, point: str, record: AttemptRecord) -> None:
        if self._failure_injector is not None:
            self._failure_injector(point, record)

    def _provider(self, provider_id: str) -> AttemptProvider:
        try:
            return self._providers[provider_id]
        except KeyError as exc:
            raise AttemptBlockedError(
                "provider_unavailable",
                "The Attempt provider is not registered.",
            ) from exc

    def input_capability(
        self,
        provider_id: str,
        provider_profile: str,
        model_profile: str,
    ) -> ProviderInputCapability:
        """Return exact provider-issued technical input limits, never authority."""

        provider = self._provider(provider_id)
        capability = provider.input_capability(provider_profile, model_profile)
        if type(capability) is not ProviderInputCapability or (
            capability.provider_id,
            capability.provider_profile,
            capability.model_profile,
        ) != (provider_id, provider_profile, model_profile):
            raise AttemptBlockedError(
                "provider_input_capability_mismatch",
                "The provider did not issue the exact requested input capability.",
            )
        return capability

    def _require_input_capability(
        self,
        intent: AttemptIntent,
        prompt_bytes: bytes,
    ) -> tuple[ProviderInputCapability, PromptInputAssessment]:
        capability = self._input_capability_for_intent(intent)
        attachments = intent.source_attachments
        if attachments and not capability.staged_input_supported:
            raise AttemptBlockedError(
                "provider_staged_input_unsupported",
                "The provider profile does not support staged input attachments.",
            )
        if len(attachments) > capability.max_attachment_count or sum(
            item.byte_length for item in attachments
        ) > capability.max_attachment_bytes:
            raise AttemptBlockedError(
                "provider_attachment_limit_exceeded",
                "The exact attachments exceed the provider input capability.",
            )
        for attachment in attachments:
            if (
                attachment.media_type not in capability.supported_media_types
                and "*/*" not in capability.supported_media_types
            ):
                raise AttemptBlockedError(
                    "provider_attachment_media_unsupported",
                    "An attachment media type is not supported by the provider profile.",
                )
            if attachment.encoding is None:
                if not capability.binary_encoding_supported:
                    raise AttemptBlockedError(
                        "provider_attachment_encoding_unsupported",
                        "Binary attachment encoding is not supported by the provider profile.",
                    )
            elif attachment.encoding not in capability.supported_encodings:
                raise AttemptBlockedError(
                    "provider_attachment_encoding_unsupported",
                    "An attachment encoding is not supported by the provider profile.",
                )
        assessment = self._issue_prompt_assessment(
            provider=self._provider(intent.provider_id),
            capability=capability,
            prompt_digest=intent.prompt_digest,
            prompt_bytes=prompt_bytes,
        )
        if not assessment.fits:
            raise AttemptBlockedError(
                "provider_prompt_limit_exceeded",
                "The exact prompt exceeds the provider input capability.",
            )
        return capability, assessment

    def _input_capability_for_intent(
        self,
        intent: AttemptIntent,
    ) -> ProviderInputCapability:
        capability = self.input_capability(
            intent.provider_id,
            intent.provider_profile,
            intent.model_profile,
        )
        if capability.reasoning_effort != intent.reasoning_effort:
            raise AttemptBlockedError(
                "provider_cognitive_policy_mismatch",
                "The provider reasoning effort differs from the frozen intent.",
            )
        if capability.digest != intent.provider_input_capability_sha256:
            raise AttemptBlockedError(
                "provider_input_capability_changed",
                "The provider input capability differs from the frozen intent.",
            )
        return capability

    def assess_prompt_bytes(
        self,
        provider_id: str,
        provider_profile: str,
        model_profile: str,
        prompt_digest: str,
        prompt_bytes: bytes,
    ) -> PromptInputAssessment:
        """Issue provider truth for exact immutable bytes before CAS installation."""

        provider = self._provider(provider_id)
        capability = self.input_capability(
            provider_id,
            provider_profile,
            model_profile,
        )
        return self._issue_prompt_assessment(
            provider=provider,
            capability=capability,
            prompt_digest=prompt_digest,
            prompt_bytes=prompt_bytes,
        )

    def verify_issued_prompt_assessment(
        self,
        assessment: PromptInputAssessment,
        *,
        prompt_digest: str,
        prompt_bytes: bytes,
    ) -> None:
        """Verify live issuer authority and reissue exact current provider truth."""

        if type(assessment) is not PromptInputAssessment:
            raise AttemptBlockedError(
                "prompt_input_assessment_not_issued",
                "The prompt input assessment is not the exact Workstation type.",
            )
        try:
            assessment.verify_issued()
        except ContractError as exc:
            raise AttemptBlockedError(exc.code, str(exc)) from exc
        current = self.assess_prompt_bytes(
            assessment.provider_id,
            assessment.provider_profile,
            assessment.model_profile,
            prompt_digest,
            prompt_bytes,
        )
        if current.digest != assessment.digest or current != assessment:
            raise AttemptBlockedError(
                "prompt_input_assessment_stale",
                "The issued assessment differs from current exact provider truth.",
            )

    def issue_prepared_attempt_receipt(
        self,
        attempt_id: str,
    ) -> PreparedAttemptReceipt:
        """Issue provenance for the exact current journaled PREPARED Attempt."""

        record, events = self._prepared_attempt_record_for_receipt(attempt_id)
        return _issue_prepared_attempt_receipt(
            PreparedAttemptReceipt(
                attempt_id=record.attempt_id,
                chain_id=record.chain_id,
                attempt_sequence=record.attempt_sequence,
                previous_attempt_id=record.previous_attempt_id,
                fence_id=record.fence_id,
                intent_id=record.intent.intent_id,
                intent_digest=record.intent.intent_digest,
                intent_binding_digest=record.intent.binding_digest,
                provider_id=record.intent.provider_id,
                provider_profile=record.intent.provider_profile,
                model_profile=record.intent.model_profile,
                reasoning_effort=record.intent.reasoning_effort,
                journal_record_sha256=_attempt_record_history_digest(record, events),
                staged_inventory_sha256=_staged_attempt_inventory_digest(record),
                journal_schema_version=SCHEMA_VERSION,
                attempt_state=record.state,
            )
        )

    def verify_issued_prepared_attempt_receipt(
        self,
        receipt: PreparedAttemptReceipt,
    ) -> PreparedAttemptReceipt:
        """Re-read journal truth and verify one observation-only receipt."""

        if type(receipt) is not PreparedAttemptReceipt:
            raise AttemptBlockedError(
                "prepared_attempt_receipt_not_issued",
                "The prepared Attempt receipt is not the exact Workstation type.",
            )
        try:
            receipt.verify_issued()
        except ContractError as exc:
            raise AttemptBlockedError(exc.code, str(exc)) from exc
        current = self.issue_prepared_attempt_receipt(receipt.attempt_id)
        if current.digest != receipt.digest or current != receipt:
            raise AttemptBlockedError(
                "prepared_attempt_receipt_stale",
                "The issued receipt differs from the current exact PREPARED Attempt.",
            )
        return receipt

    def issue_attempt_termination_observation(
        self,
        attempt_id: str,
    ) -> AttemptTerminationObservation:
        """Issue facts for the exact current terminal Workstation journal head."""

        (
            record,
            events,
            termination_event,
            primary_observation,
            late_observation,
            termination_class,
            effect_certainty,
            cancellation_requested,
        ) = self._attempt_termination_record(attempt_id)
        return _issue_attempt_termination_observation(
            AttemptTerminationObservation(
                attempt_id=record.attempt_id,
                chain_id=record.chain_id,
                attempt_sequence=record.attempt_sequence,
                previous_attempt_id=record.previous_attempt_id,
                fence_id=record.fence_id,
                intent_id=record.intent.intent_id,
                intent_digest=record.intent.intent_digest,
                intent_binding_digest=record.intent.binding_digest,
                provider_id=record.intent.provider_id,
                provider_profile=record.intent.provider_profile,
                model_profile=record.intent.model_profile,
                reasoning_effort=record.intent.reasoning_effort,
                journal_record_sha256=_attempt_record_history_digest(record, events),
                event_history_sha256=_attempt_event_history_digest(events),
                journal_schema_version=SCHEMA_VERSION,
                attempt_state=record.state,
                termination_class=termination_class,
                provider_effect_certainty=effect_certainty,
                cancellation_requested=cancellation_requested,
                termination_event_sequence=termination_event.sequence,
                termination_event_sha256=_attempt_event_digest(termination_event),
                primary_observation_sequence=(
                    primary_observation.sequence
                    if primary_observation is not None
                    else None
                ),
                primary_observation_sha256=(
                    _attempt_event_digest(primary_observation)
                    if primary_observation is not None
                    else None
                ),
                primary_provider_state=(
                    primary_observation.provider_state
                    if primary_observation is not None
                    else None
                ),
                late_observation_sequence=(
                    late_observation.sequence if late_observation is not None else None
                ),
                late_observation_sha256=(
                    _attempt_event_digest(late_observation)
                    if late_observation is not None
                    else None
                ),
                late_provider_state=(
                    late_observation.provider_state
                    if late_observation is not None
                    else None
                ),
            )
        )

    def verify_issued_attempt_termination_observation(
        self,
        observation: AttemptTerminationObservation,
    ) -> AttemptTerminationObservation:
        """Re-read journal truth and verify one fact-only termination observation."""

        if type(observation) is not AttemptTerminationObservation:
            raise AttemptBlockedError(
                "attempt_termination_observation_not_issued",
                "The Attempt termination observation is not the exact Workstation type.",
            )
        try:
            observation.verify_issued()
        except ContractError as exc:
            raise AttemptBlockedError(exc.code, str(exc)) from exc
        current = self.issue_attempt_termination_observation(observation.attempt_id)
        if current.digest != observation.digest or current != observation:
            raise AttemptBlockedError(
                "attempt_termination_observation_stale",
                "The issued observation differs from the current exact Attempt history.",
            )
        return observation

    def _prepared_attempt_record_for_receipt(
        self,
        attempt_id: str,
    ) -> tuple[AttemptRecord, tuple[AttemptEvent, ...]]:
        record = self.journal.get_attempt(attempt_id)
        if record.state is not AttemptState.PREPARED or record.provider_ref is not None:
            raise AttemptBlockedError(
                "prepared_attempt_receipt_unavailable",
                "Only an exact PREPARED Attempt without a provider reference can be attested.",
            )
        events = tuple(self.journal.events(attempt_id))
        if (
            not events
            or events[-1].recorded_at != record.last_event_at
            or events[-1].state is not AttemptState.PREPARED
            or not any(
                event.operation_key == "inputs_staged"
                and event.event_type == "inputs_staged"
                and event.state is AttemptState.PREPARED
                and event.detail_code == "input_attachments_staged"
                and event.provider_ref is None
                and event.provider_state is None
                and not event.evidence_only
                and event.exit_code is None
                and not event.artifacts
                for event in events
            )
        ):
            raise AttemptBlockedError(
                "prepared_attempt_staging_not_recorded",
                "The current PREPARED Attempt lacks its exact durable staging event.",
            )
        self._require_prepared_attempt_lineage(record)
        self.journal.require_active_fence(record.fence_id, record.intent)
        self._verify_input_attachments(record)
        return record, events

    def _attempt_termination_record(
        self,
        attempt_id: str,
    ) -> tuple[
        AttemptRecord,
        tuple[AttemptEvent, ...],
        AttemptEvent,
        AttemptEvent | None,
        AttemptEvent | None,
        AttemptTerminationClass,
        ProviderEffectCertainty,
        bool,
    ]:
        record = self.journal.get_attempt(attempt_id)
        if record.state not in TERMINAL_STATES:
            raise AttemptBlockedError(
                "attempt_termination_observation_unavailable",
                "Only an exact terminal Attempt journal head can be attested.",
            )
        events = tuple(self.journal.events(attempt_id))
        if (
            not events
            or any(type(event) is not AttemptEvent for event in events)
            or any(event.attempt_id != record.attempt_id for event in events)
            or any(
                current.sequence >= following.sequence
                for current, following in zip(events, events[1:], strict=False)
            )
            or events[0].operation_key != "prepared"
            or events[0].event_type != "prepared"
            or events[0].state is not AttemptState.PREPARED
            or events[0].detail_code
            != (
                "attempt_prepared"
                if record.attempt_sequence == 1
                else "retry_prepared"
            )
            or events[0].provider_ref is not None
            or events[0].provider_state is not None
            or events[0].evidence_only
            or events[0].exit_code is not None
            or events[0].artifacts
            or events[-1].state is not record.state
            or events[-1].provider_ref != record.provider_ref
            or events[-1].recorded_at != record.last_event_at
        ):
            raise AttemptBlockedError(
                "attempt_termination_history_invalid",
                "The Attempt record does not match one exact ordered journal history.",
            )
        terminal_indexes = [
            index for index, event in enumerate(events) if event.state in TERMINAL_STATES
        ]
        if not terminal_indexes:
            raise AttemptBlockedError(
                "attempt_termination_history_invalid",
                "The terminal Attempt has no terminal journal event.",
            )
        termination_index = terminal_indexes[0]
        termination_event = events[termination_index]
        if termination_event.state is not record.state:
            raise AttemptBlockedError(
                "attempt_termination_history_invalid",
                "The primary termination event differs from the durable Attempt state.",
            )
        later_events = events[termination_index + 1 :]
        if any(
            event.state is not record.state
            or event.event_type != "late_result"
            or not event.operation_key.startswith("late_")
            or len(event.operation_key) != 69
            or any(
                character not in "0123456789abcdef"
                for character in event.operation_key[5:]
            )
            or event.detail_code != "late_provider_observation"
            or not event.evidence_only
            or event.provider_ref is None
            or event.provider_state
            not in {
                ProviderState.SUCCEEDED,
                ProviderState.FAILED,
                ProviderState.CANCELLED,
            }
            for event in later_events
        ):
            raise AttemptBlockedError(
                "attempt_termination_history_invalid",
                "Post-termination history may contain only exact late provider evidence.",
            )
        launch_events = [
            event
            for event in events[:termination_index]
            if event.event_type == "launch_requested"
        ]
        if any(
            event.operation_key != "launch_requested"
            or event.state is not AttemptState.LAUNCH_REQUESTED
            or event.detail_code != "provider_launch_requested"
            or event.provider_state is not None
            or event.evidence_only
            for event in launch_events
        ) or len(launch_events) > 1:
            raise AttemptBlockedError(
                "attempt_termination_history_invalid",
                "The Attempt launch boundary is ambiguous.",
            )
        launched = len(launch_events) == 1
        cancellation_events = [
            event
            for event in events[: termination_index + 1]
            if event.event_type == "cancel_requested"
        ]
        if any(
            (
                event.operation_key,
                event.detail_code,
            )
            not in {
                ("cancel_requested", "provider_cancel_requested"),
                ("fence_cancel_requested", "fence_cancel_requested"),
            }
            or event.event_type != "cancel_requested"
            or event.state is not AttemptState.CANCEL_REQUESTED
            or event.provider_state is not None
            or event.evidence_only
            or event.exit_code is not None
            or event.artifacts
            for event in cancellation_events
        ):
            raise AttemptBlockedError(
                "attempt_termination_history_invalid",
                "The Attempt cancellation request history is ambiguous.",
            )
        primary_observation: AttemptEvent | None = None
        state = record.state
        if state in {
            AttemptState.SUCCEEDED,
            AttemptState.FAILED,
            AttemptState.CANCELLED,
        } and (
            termination_event.event_type == "provider_observation"
            and not termination_event.evidence_only
            and termination_event.provider_ref is not None
            and termination_event.provider_state is not None
        ):
            expected_provider_state = ProviderState(state.value)
            if (
                not launched
                or termination_event.provider_state is not expected_provider_state
                or termination_event.operation_key
                not in {
                    f"{source}_observed_{expected_provider_state.value}"
                    for source in ("launch", "cancel", "reconcile", "ingress")
                }
            ):
                raise AttemptBlockedError(
                    "attempt_termination_history_invalid",
                    "Known provider termination does not cross one exact launch boundary.",
                )
            primary_observation = termination_event
            termination_class = {
                AttemptState.SUCCEEDED: AttemptTerminationClass.PROVIDER_SUCCEEDED,
                AttemptState.FAILED: AttemptTerminationClass.PROVIDER_FAILED,
                AttemptState.CANCELLED: AttemptTerminationClass.PROVIDER_CANCELLED,
            }[state]
            effect_certainty = ProviderEffectCertainty.KNOWN
        elif state is AttemptState.FAILED:
            if (
                termination_event.operation_key != "launch_rejected"
                or termination_event.event_type != "launch_rejected"
                or termination_event.provider_ref is not None
                or termination_event.provider_state is not None
                or termination_event.evidence_only
                or termination_event.exit_code is not None
                or termination_event.artifacts
                or not launched
                or cancellation_events
            ):
                raise AttemptBlockedError(
                    "attempt_termination_history_invalid",
                    "Pre-effect provider rejection lacks its exact journal boundary.",
                )
            termination_class = (
                AttemptTerminationClass.PROVIDER_REJECTED_BEFORE_EFFECT
            )
            effect_certainty = ProviderEffectCertainty.NONE
        elif state is AttemptState.CANCELLED:
            if (
                termination_event.operation_key != "cancelled_before_launch"
                or termination_event.event_type != "cancelled"
                or termination_event.detail_code != "cancelled_before_launch"
                or termination_event.provider_ref is not None
                or termination_event.provider_state is not None
                or termination_event.evidence_only
                or termination_event.exit_code is not None
                or termination_event.artifacts
                or launched
                or cancellation_events
            ):
                raise AttemptBlockedError(
                    "attempt_termination_history_invalid",
                    "Pre-effect cancellation lacks its exact journal boundary.",
                )
            termination_class = AttemptTerminationClass.CANCELLED_BEFORE_EFFECT
            effect_certainty = ProviderEffectCertainty.NONE
        elif state is AttemptState.UNKNOWN:
            allowed_unknown_events = {
                "launch_unknown",
                "cancel_unknown",
                "reconcile_unknown",
                "ingress_unknown",
                "fence_cancel_unknown",
            }
            if (
                termination_event.event_type not in allowed_unknown_events
                or termination_event.operation_key != termination_event.event_type
                or not termination_event.evidence_only
                or termination_event.provider_state is not None
                or termination_event.exit_code is not None
                or termination_event.artifacts
                or not launched
                or (
                    termination_event.event_type
                    in {"cancel_unknown", "fence_cancel_unknown"}
                    and not cancellation_events
                )
                or (
                    termination_event.event_type == "launch_unknown"
                    and cancellation_events
                )
            ):
                raise AttemptBlockedError(
                    "attempt_termination_history_invalid",
                    "UNKNOWN lacks its exact unresolved-effect journal event.",
                )
            termination_class = AttemptTerminationClass.UNKNOWN_EFFECT
            effect_certainty = ProviderEffectCertainty.UNKNOWN
        elif state is AttemptState.FENCED:
            if (
                termination_event.event_type != "fenced"
                or termination_event.detail_code != "provider_fence_revoked"
                or not termination_event.evidence_only
            ):
                raise AttemptBlockedError(
                    "attempt_termination_history_invalid",
                    "Fenced termination lacks its exact revocation event.",
                )
            if termination_event.provider_state is None:
                if (
                    termination_event.operation_key != "fenced_before_launch"
                    or launched
                    or cancellation_events
                    or termination_event.provider_ref is not None
                    or termination_event.exit_code is not None
                    or termination_event.artifacts
                ):
                    raise AttemptBlockedError(
                        "attempt_termination_history_invalid",
                        "Pre-effect fencing conflicts with launch evidence.",
                    )
                termination_class = AttemptTerminationClass.FENCED_BEFORE_EFFECT
                effect_certainty = ProviderEffectCertainty.NONE
            else:
                if (
                    not launched
                    or not any(
                        event.operation_key == "fence_cancel_requested"
                        for event in cancellation_events
                    )
                    or not termination_event.operation_key.startswith(
                        "fenced_terminal_"
                    )
                    or len(termination_event.operation_key) != 80
                    or any(
                        character not in "0123456789abcdef"
                        for character in termination_event.operation_key[16:]
                    )
                    or termination_event.provider_ref is None
                    or termination_event.provider_state
                    not in {
                        ProviderState.SUCCEEDED,
                        ProviderState.FAILED,
                        ProviderState.CANCELLED,
                    }
                ):
                    raise AttemptBlockedError(
                        "attempt_termination_history_invalid",
                        "Post-effect fencing lacks one exact terminal provider observation.",
                    )
                primary_observation = termination_event
                termination_class = AttemptTerminationClass.FENCED_AFTER_EFFECT
                effect_certainty = ProviderEffectCertainty.KNOWN
        else:  # pragma: no cover - TERMINAL_STATES is closed above
            raise AttemptBlockedError(
                "attempt_termination_history_invalid",
                "Attempt terminal state is unsupported.",
            )
        late_observation = later_events[-1] if later_events else None
        self._require_attempt_lineage(
            record,
            error_code="attempt_termination_lineage_invalid",
            subject="termination observation",
        )
        return (
            record,
            events,
            termination_event,
            primary_observation,
            late_observation,
            termination_class,
            effect_certainty,
            bool(cancellation_events),
        )

    def _require_prepared_attempt_lineage(self, record: AttemptRecord) -> None:
        self._require_attempt_lineage(
            record,
            error_code="prepared_attempt_lineage_invalid",
            subject="prepared Attempt",
        )

    def _require_attempt_lineage(
        self,
        record: AttemptRecord,
        *,
        error_code: str,
        subject: str,
    ) -> None:
        current = record
        seen: set[str] = set()
        while True:
            if current.attempt_id in seen:
                raise AttemptBlockedError(
                    error_code,
                    f"The {subject} lineage contains a cycle.",
                )
            seen.add(current.attempt_id)
            if (
                current.chain_id != record.chain_id
                or current.fence_id != record.fence_id
                or current.intent.intent_id != record.intent.intent_id
                or current.intent.intent_digest != record.intent.intent_digest
                or current.intent.binding_digest != record.intent.binding_digest
            ):
                raise AttemptBlockedError(
                    error_code,
                    f"The {subject} lineage changes its exact chain binding.",
                )
            if current.attempt_sequence == 1:
                if (
                    current.previous_attempt_id is not None
                    or len(seen) != record.attempt_sequence
                ):
                    raise AttemptBlockedError(
                        error_code,
                        "The first Attempt has an invalid predecessor lineage.",
                    )
                return
            if current.previous_attempt_id is None:
                raise AttemptBlockedError(
                    error_code,
                    "A retry Attempt lacks its exact predecessor.",
                )
            try:
                previous = self.journal.get_attempt(current.previous_attempt_id)
            except ContractError as exc:
                raise AttemptBlockedError(
                    error_code,
                    "A retry Attempt predecessor is unavailable.",
                ) from exc
            if (
                previous.attempt_sequence != current.attempt_sequence - 1
                or previous.state
                not in {AttemptState.FAILED, AttemptState.CANCELLED}
            ):
                raise AttemptBlockedError(
                    error_code,
                    "A retry Attempt is not the next child of a known retryable predecessor.",
                )
            current = previous

    @staticmethod
    def _issue_prompt_assessment(
        *,
        provider: AttemptProvider,
        capability: ProviderInputCapability,
        prompt_digest: str,
        prompt_bytes: bytes,
    ) -> PromptInputAssessment:
        if type(prompt_bytes) is not bytes or sha256_bytes(prompt_bytes) != prompt_digest:
            raise AttemptBlockedError(
                "prompt_digest_mismatch",
                "The prompt bytes do not match their exact digest.",
            )
        assessment = provider.assess_prompt(
            capability.provider_profile,
            capability.model_profile,
            prompt_digest,
            prompt_bytes,
        )
        measured_units = measure_prompt_units(
            capability.prompt_measurement_profile,
            prompt_bytes,
        )
        expected_fits = (
            len(prompt_bytes) <= capability.max_prompt_bytes
            and measured_units <= capability.max_prompt_units
        )
        if (
            type(assessment) is not PromptInputAssessment
            or assessment.provider_id != capability.provider_id
            or assessment.provider_profile != capability.provider_profile
            or assessment.model_profile != capability.model_profile
            or assessment.reasoning_effort != capability.reasoning_effort
            or assessment.provider_input_capability_sha256 != capability.digest
            or assessment.prompt_digest != prompt_digest
            or assessment.prompt_byte_length != len(prompt_bytes)
            or assessment.prompt_transport is not capability.prompt_transport
            or assessment.prompt_measurement_profile
            is not capability.prompt_measurement_profile
            or assessment.measured_units != measured_units
            or assessment.fits is not expected_fits
        ):
            raise AttemptBlockedError(
                "provider_prompt_assessment_mismatch",
                "The provider did not issue the exact deterministic prompt assessment.",
            )
        return _issue_prompt_input_assessment(assessment)

    @staticmethod
    def _read_prompt_bytes(
        prompt_path: str | Path,
        prompt_digest: str,
        *,
        maximum_bytes: int,
    ) -> bytes:
        path = Path(prompt_path)
        if not path.is_file():
            raise AttemptBlockedError(
                "prompt_unavailable",
                "The exact prompt file is unavailable.",
            )
        try:
            prompt_size = path.stat().st_size
        except OSError as exc:
            raise AttemptBlockedError(
                "prompt_unavailable",
                "The exact prompt file is unavailable.",
            ) from exc
        if prompt_size > maximum_bytes:
            raise AttemptBlockedError(
                "provider_prompt_limit_exceeded",
                "The exact prompt exceeds the provider input capability.",
            )
        try:
            with path.open("rb") as stream:
                prompt_bytes = stream.read(maximum_bytes + 1)
        except OSError as exc:
            raise AttemptBlockedError(
                "prompt_unavailable",
                "The exact prompt file is unavailable.",
            ) from exc
        if len(prompt_bytes) > maximum_bytes:
            raise AttemptBlockedError(
                "provider_prompt_limit_exceeded",
                "The exact prompt exceeds the provider input capability.",
            )
        if sha256_bytes(prompt_bytes) != prompt_digest:
            raise AttemptBlockedError(
                "prompt_digest_mismatch",
                "The prompt file no longer matches its frozen digest.",
            )
        return prompt_bytes

    @staticmethod
    def output_directory(record: AttemptRecord) -> str:
        return str(
            (Path(record.intent.output_root) / record.attempt_id).resolve(strict=False)
        )

    def _provider_execution_spec(
        self,
        record: AttemptRecord,
        assessment: PromptInputAssessment,
    ) -> ProviderExecutionSpec:
        intent = record.intent
        return ProviderExecutionSpec(
            binding_digest=intent.binding_digest,
            provider_id=intent.provider_id,
            provider_profile=intent.provider_profile,
            model_profile=intent.model_profile,
            reasoning_effort=intent.reasoning_effort,
            sandbox_policy=intent.sandbox_policy,
            resource_request=intent.resource_request,
            allowed_tools=intent.allowed_tools,
            network_policy=intent.network_policy,
            network_allowlist=intent.network_allowlist,
            cancellation_policy=intent.cancellation_policy,
            execution_policy_requirements=intent.execution_policy_requirements,
            execution_policy_sha256=intent.execution_policy_sha256,
            provider_input_capability_sha256=(
                intent.provider_input_capability_sha256
            ),
            working_directory=intent.working_directory,
            prompt_digest=intent.prompt_digest,
            prompt_byte_length=assessment.prompt_byte_length,
            prompt_input_assessment_sha256=assessment.digest,
            output_directory=self.output_directory(record),
            input_staging_root=record.input_staging_root,
            staged_attachments=record.staged_attachments,
        )

    @property
    def artifact_store_root(self) -> str:
        """Return the adapter-owned artifact-store root; providers never receive it."""
        return str(self._artifact_store_root)

    @property
    def input_stage_store_root(self) -> str:
        """Return the adapter-owned base for non-authoritative staged inputs."""
        return str(self._input_stage_store_root)

    def verify_sealed_artifacts(
        self,
        attempt_id: str,
        artifacts: Iterable[OutputArtifact],
    ) -> tuple[OutputArtifact, ...]:
        """Re-open and verify exact adapter-owned bytes before semantic admission."""
        record = self.journal.get_attempt(attempt_id)
        artifact_tuple = tuple(artifacts)
        if not artifact_tuple:
            return artifact_tuple
        if not any(
            event.artifacts == artifact_tuple
            for event in self.journal.events(attempt_id)
        ):
            raise ContractError(
                "artifact_not_recorded",
                "The artifact set is not an exact journal-recorded Attempt artifact set.",
            )

        sealed_directory = self._sealed_directory(record)
        self._require_safe_artifact_boundaries(record, sealed_directory)
        for artifact in artifact_tuple:
            expected_path = sealed_directory / f"sha256-{artifact.sha256}.artifact"
            if Path(artifact.path) != expected_path:
                raise ContractError(
                    "artifact_seal_path_mismatch",
                    "A recorded artifact does not identify its canonical adapter-owned seal.",
                )
            self._verify_artifact_content(
                expected_path,
                artifact.size_bytes,
                artifact.sha256,
                require_single_link=True,
                seal=True,
            )
        return artifact_tuple

    def install_fence(self, fence: ExecutionFence) -> ExecutionFence:
        self._provider(fence.provider_id)
        return self.journal.install_fence(fence)

    def prepare(self, intent: AttemptIntent, *, fence_id: str) -> AttemptRecord:
        self._provider(intent.provider_id)
        capability = self._input_capability_for_intent(intent)
        prompt_bytes = self._read_prompt_bytes(
            intent.prompt_path,
            intent.prompt_digest,
            maximum_bytes=capability.max_prompt_bytes,
        )
        self._require_input_capability(intent, prompt_bytes)
        record = self.journal.prepare(
            intent,
            fence_id,
            input_staging_base=self._input_stage_store_root,
        )
        if record.state is not AttemptState.PREPARED:
            return record
        self._stage_input_attachments(record)
        self.journal.append_event(
            attempt_id=record.attempt_id,
            operation_key="inputs_staged",
            event_type="inputs_staged",
            state=AttemptState.PREPARED,
            detail_code="input_attachments_staged",
        )
        return self.journal.get_attempt(record.attempt_id)

    def dispatch(self, attempt_id: str) -> AttemptRecord:
        record = self.journal.get_attempt(attempt_id)
        if record.state is not AttemptState.PREPARED:
            # Idempotent reads never create another provider effect.
            return record
        self.journal.require_active_fence(record.fence_id, record.intent)
        prompt_bytes = self._verify_launch_inputs(record)
        verification = self._source_verifier.verify(record.intent)
        if (
            verification.source_commit != record.intent.source_commit
            or verification.source_digest != record.intent.source_digest
        ):
            raise AttemptBlockedError(
                "source_verification_mismatch",
                "The source verifier did not bind the exact frozen source.",
            )
        self.journal.append_event(
            attempt_id=record.attempt_id,
            operation_key="source_verified",
            event_type="source_verified",
            state=AttemptState.PREPARED,
            detail_code="source_verified." + verification.verifier_id,
        )
        provider = self._provider(record.intent.provider_id)
        _capability, assessment = self._require_input_capability(
            record.intent,
            prompt_bytes,
        )
        execution_spec = self._provider_execution_spec(record, assessment)
        enforcement = provider.enforcement_report(execution_spec)
        if (
            enforcement.provider_id != record.intent.provider_id
            or enforcement.provider_profile != record.intent.provider_profile
            or enforcement.sandbox_policy is not execution_spec.sandbox_policy
        ):
            raise AttemptBlockedError(
                "provider_enforcement_mismatch",
                "The provider cannot enforce the frozen provider/sandbox profile.",
            )
        unmet = record.intent.execution_policy_requirements.unmet_categories(enforcement)
        if unmet:
            raise AttemptBlockedError(
                "execution_policy_requirements_unmet",
                "Provider enforcement does not satisfy the frozen minimums: "
                + ", ".join(unmet)
                + ".",
            )
        self.journal.append_event(
            attempt_id=record.attempt_id,
            operation_key="resource_enforcement_checked",
            event_type="resource_enforcement_checked",
            state=AttemptState.PREPARED,
            detail_code="resource_enforcement." + enforcement.digest,
        )
        output_directory = self.output_directory(record)
        Path(output_directory).mkdir(parents=True, exist_ok=True)
        self._require_provider_output_disjoint(record, require_output=True)
        self._verify_input_attachments(record)
        self.journal.append_event(
            attempt_id=record.attempt_id,
            operation_key="launch_requested",
            event_type="launch_requested",
            state=AttemptState.LAUNCH_REQUESTED,
            detail_code="provider_launch_requested",
        )
        record = self.journal.get_attempt(attempt_id)
        self._inject("after_launch_persisted_before_provider", record)
        # The journal-before-effect boundary intentionally leaves a crash/reload
        # window. Recheck every mutable launch input after that window so a
        # source, prompt, staged copy, capability, fence, or path-boundary change
        # cannot reach a provider merely because it passed the earlier checks.
        self.journal.require_active_fence(record.fence_id, record.intent)
        prompt_bytes = self._verify_launch_inputs(record)
        verification = self._source_verifier.verify(record.intent)
        if (
            verification.source_commit != record.intent.source_commit
            or verification.source_digest != record.intent.source_digest
        ):
            raise AttemptBlockedError(
                "source_verification_mismatch",
                "The source verifier did not bind the exact frozen source.",
            )
        _capability, assessment = self._require_input_capability(
            record.intent,
            prompt_bytes,
        )
        self._require_provider_output_disjoint(record, require_output=True)
        self._verify_input_attachments(record)
        final_execution_spec = self._provider_execution_spec(record, assessment)
        if final_execution_spec.digest != execution_spec.digest:
            raise AttemptBlockedError(
                "provider_execution_spec_changed",
                "The provider-safe execution spec changed across the launch boundary.",
            )
        request = LaunchRequest(
            attempt_id=record.attempt_id,
            chain_id=record.chain_id,
            attempt_sequence=record.attempt_sequence,
            fence_id=record.fence_id,
            execution_spec=final_execution_spec,
            prompt_bytes=prompt_bytes,
            prompt_digest=record.intent.prompt_digest,
            prompt_byte_length=len(prompt_bytes),
            prompt_input_assessment=assessment,
        )
        try:
            observation = provider.launch(request)
        except ProviderRejectedError as exc:
            self.journal.append_event(
                attempt_id=attempt_id,
                operation_key="launch_rejected",
                event_type="launch_rejected",
                state=AttemptState.FAILED,
                detail_code=exc.code,
            )
            return self.journal.get_attempt(attempt_id)
        except ProviderEffectUnknownError as exc:
            return self._record_unknown(record, exc.code, "launch_unknown")
        except Exception:
            return self._record_unknown(
                record,
                "provider_launch_exception",
                "launch_unknown",
            )
        self._inject("after_provider_launch_before_result_persisted", record)
        return self._apply_observation(record, observation, source="launch")

    def _verify_launch_inputs(self, record: AttemptRecord) -> bytes:
        working_directory = Path(record.intent.working_directory)
        if not working_directory.is_dir():
            raise AttemptBlockedError(
                "working_directory_unavailable",
                "The exact working directory is unavailable.",
            )
        capability = self._input_capability_for_intent(record.intent)
        return self._read_prompt_bytes(
            record.intent.prompt_path,
            record.intent.prompt_digest,
            maximum_bytes=capability.max_prompt_bytes,
        )

    def _stage_input_attachments(self, record: AttemptRecord) -> None:
        """Materialize exact non-authoritative copies after layout persistence."""

        self._require_input_boundaries(record, require_staging=False)
        staging_root = Path(record.input_staging_root)
        self._ensure_input_directory(staging_root)
        for source, staged in zip(
            record.intent.source_attachments,
            record.staged_attachments,
            strict=True,
        ):
            destination = Path(staged.staged_path)
            self._ensure_input_parent(staging_root, destination.parent)
            self._stage_one_input(source, staged)
        self._verify_input_attachments(record)

    def _stage_one_input(
        self,
        source: SourceAttachment,
        staged: StagedInputAttachment,
    ) -> None:
        source_path = Path(source.source_path)
        destination = Path(staged.staged_path)
        self._verify_input_file(
            source_path,
            expected_size=source.byte_length,
            expected_digest=source.sha256,
            role="source",
        )
        if destination.exists() or destination.is_symlink():
            self._verify_input_file(
                destination,
                expected_size=staged.byte_length,
                expected_digest=staged.sha256,
                role="staged",
            )
            self._require_distinct_input_identities(source_path, destination)
            return

        try:
            temporary_descriptor, temporary_name = tempfile.mkstemp(
                prefix=".input-staging-",
                suffix=".tmp",
                dir=destination.parent,
            )
        except OSError as exc:
            raise ContractError(
                "input_stage_unavailable",
                "A temporary staged input could not be created.",
            ) from exc
        temporary_path = Path(temporary_name)
        try:
            owned_descriptor = temporary_descriptor
            temporary_descriptor = -1
            self._copy_verified_input(
                source_path,
                owned_descriptor,
                expected_size=source.byte_length,
                expected_digest=source.sha256,
            )
            try:
                os.link(temporary_path, destination)
            except FileExistsError:
                self._verify_input_file(
                    destination,
                    expected_size=staged.byte_length,
                    expected_digest=staged.sha256,
                    role="staged",
                )
            except OSError as exc:
                raise ContractError(
                    "input_stage_publication_failed",
                    "The verified staged input could not be published atomically.",
                ) from exc
            else:
                try:
                    temporary_path.unlink()
                except OSError as exc:
                    try:
                        destination.unlink()
                    except OSError:
                        pass
                    raise ContractError(
                        "input_stage_cleanup_failed",
                        "The published staged input retained a temporary identity.",
                    ) from exc
            self._verify_input_file(
                destination,
                expected_size=staged.byte_length,
                expected_digest=staged.sha256,
                role="staged",
            )
            self._require_distinct_input_identities(source_path, destination)
        finally:
            if temporary_descriptor >= 0:
                os.close(temporary_descriptor)
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise ContractError(
                    "input_stage_cleanup_failed",
                    "A temporary staged input could not be removed.",
                ) from exc

    @classmethod
    def _copy_verified_input(
        cls,
        source: Path,
        temporary_descriptor: int,
        *,
        expected_size: int,
        expected_digest: str,
    ) -> None:
        before = cls._input_lstat(source, role="source")
        cls._require_regular_input_details(before, role="source")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(
            os,
            "O_NOFOLLOW",
            0,
        )
        try:
            source_descriptor = os.open(source, flags)
        except OSError as exc:
            os.close(temporary_descriptor)
            raise ContractError(
                "input_source_unavailable",
                "An input source could not be opened safely.",
            ) from exc
        digest = hashlib.sha256()
        copied_size = 0
        with os.fdopen(source_descriptor, "rb") as source_stream, os.fdopen(
            temporary_descriptor,
            "wb",
        ) as destination_stream:
            opened = os.fstat(source_stream.fileno())
            cls._require_regular_input_details(opened, role="source")
            if not cls._same_file_identity(before, opened):
                raise ContractError(
                    "input_source_changed",
                    "An input source changed while it was being copied.",
                )
            for chunk in iter(lambda: source_stream.read(1024 * 1024), b""):
                digest.update(chunk)
                destination_stream.write(chunk)
                copied_size += len(chunk)
            destination_stream.flush()
            os.fsync(destination_stream.fileno())
        after = cls._input_lstat(source, role="source")
        if (
            not cls._same_file_identity(opened, after)
            or copied_size != expected_size
            or after.st_size != expected_size
        ):
            raise ContractError(
                "input_source_changed",
                "An input source changed while it was being copied.",
            )
        if digest.hexdigest() != expected_digest:
            raise ContractError(
                "input_source_digest_mismatch",
                "An input source does not match its declared digest.",
            )

    def _verify_input_attachments(self, record: AttemptRecord) -> None:
        self._require_input_boundaries(record, require_staging=True)
        expected_files = {
            Path(item.staged_path) for item in record.staged_attachments
        }
        expected_directories = {Path(record.input_staging_root)}
        for path in expected_files:
            expected_directories.update(path.parents)
        self._require_exact_staging_inventory(
            Path(record.input_staging_root),
            expected_files=expected_files,
            expected_directories=expected_directories,
        )
        for source, staged in zip(
            record.intent.source_attachments,
            record.staged_attachments,
            strict=True,
        ):
            source_path = Path(source.source_path)
            staged_path = Path(staged.staged_path)
            self._verify_input_file(
                source_path,
                expected_size=source.byte_length,
                expected_digest=source.sha256,
                role="source",
            )
            self._verify_input_file(
                staged_path,
                expected_size=staged.byte_length,
                expected_digest=staged.sha256,
                role="staged",
            )
            self._require_distinct_input_identities(source_path, staged_path)

    def _require_input_boundaries(
        self,
        record: AttemptRecord,
        *,
        require_staging: bool,
    ) -> None:
        self._require_directory_without_reparse(
            self._input_stage_store_root,
            unavailable_code="input_stage_unavailable",
        )
        staging_root = Path(record.input_staging_root)
        if staging_root.parent != self._input_stage_store_root:
            raise ContractError(
                "input_stage_path_mismatch",
                "The Attempt staging root is outside the adapter-owned input store.",
            )
        if require_staging:
            self._require_directory_without_reparse(
                staging_root,
                unavailable_code="input_stage_unavailable",
            )
        output_root = Path(record.intent.output_root).resolve(strict=False)
        artifact_root = self._artifact_store_root.resolve(strict=True)
        stage_store = self._input_stage_store_root.resolve(strict=True)
        if self._paths_overlap(stage_store, output_root) or self._paths_overlap(
            stage_store,
            artifact_root,
        ):
            raise ContractError(
                "input_stage_boundary_overlap",
                "Input staging must be disjoint from provider output and artifact custody.",
            )
        for attachment in record.intent.source_attachments:
            source_path = Path(attachment.source_path)
            self._require_no_reparse_components(source_path, role="source")
            try:
                resolved_source = source_path.resolve(strict=True)
            except (OSError, RuntimeError) as exc:
                raise ContractError(
                    "input_source_unavailable",
                    "An exact input source is unavailable.",
                ) from exc
            if any(
                self._paths_overlap(resolved_source, boundary)
                for boundary in (stage_store, output_root, artifact_root)
            ):
                raise ContractError(
                    "input_source_boundary_overlap",
                    "An input source overlaps a Workstation effect boundary.",
                )

    @classmethod
    def _ensure_input_directory(cls, path: Path) -> None:
        try:
            path.mkdir(mode=0o700, exist_ok=True)
        except OSError as exc:
            raise ContractError(
                "input_stage_unavailable",
                "The adapter-owned input staging directory is unavailable.",
            ) from exc
        try:
            cls._require_directory_without_reparse(
                path,
                unavailable_code="input_stage_unavailable",
            )
        except ContractError as exc:
            raise ContractError(
                "input_stage_collision",
                "The input staging path is not a safe directory.",
            ) from exc

    @classmethod
    def _ensure_input_parent(cls, root: Path, parent: Path) -> None:
        try:
            relative = parent.relative_to(root)
        except ValueError as exc:
            raise ContractError(
                "attachment_staging_escape",
                "A staged attachment escapes the exact Attempt root.",
            ) from exc
        current = root
        for component in relative.parts:
            current /= component
            cls._ensure_input_directory(current)

    @classmethod
    def _require_no_reparse_components(cls, path: Path, *, role: str) -> None:
        absolute = Path(os.path.abspath(path))
        parts = absolute.parts
        if not parts:
            raise ContractError(
                f"input_{role}_unavailable",
                "An exact input path is unavailable.",
            )
        current = Path(parts[0])
        for component in parts[1:]:
            current /= component
            details = cls._input_lstat(current, role=role)
            if cls._is_link_or_reparse(details):
                raise ContractError(
                    f"input_{role}_link_unsupported",
                    "Input paths cannot traverse symlinks or reparse points.",
                )

    @classmethod
    def _input_lstat(cls, path: Path, *, role: str) -> os.stat_result:
        try:
            return path.lstat()
        except OSError as exc:
            raise ContractError(
                f"input_{role}_unavailable",
                "An exact input path is unavailable.",
            ) from exc

    @classmethod
    def _require_regular_input_details(
        cls,
        details: os.stat_result,
        *,
        role: str,
    ) -> None:
        if cls._is_link_or_reparse(details):
            raise ContractError(
                f"input_{role}_link_unsupported",
                "Input files cannot be symlinks or reparse points.",
            )
        if not stat.S_ISREG(details.st_mode):
            raise ContractError(
                f"input_{role}_not_regular",
                "An exact input must be one regular file.",
            )
        if details.st_nlink != 1:
            raise ContractError(
                f"input_{role}_identity_conflict",
                "An input file cannot have multiple filesystem identities.",
            )

    @classmethod
    def _verify_input_file(
        cls,
        path: Path,
        *,
        expected_size: int,
        expected_digest: str,
        role: str,
    ) -> None:
        cls._require_no_reparse_components(path, role=role)
        before = cls._input_lstat(path, role=role)
        cls._require_regular_input_details(before, role=role)
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(
            os,
            "O_NOFOLLOW",
            0,
        )
        try:
            descriptor = os.open(path, flags)
        except OSError as exc:
            raise ContractError(
                f"input_{role}_unavailable",
                "An exact input could not be opened safely.",
            ) from exc
        digest = hashlib.sha256()
        try:
            with os.fdopen(descriptor, "rb") as stream:
                descriptor = -1
                opened = os.fstat(stream.fileno())
                cls._require_regular_input_details(opened, role=role)
                if not cls._same_file_identity(before, opened):
                    raise ContractError(
                        f"input_{role}_changed",
                        "An exact input changed during validation.",
                    )
                if opened.st_size != expected_size:
                    raise ContractError(
                        f"input_{role}_length_mismatch",
                        "An exact input does not match its declared byte length.",
                    )
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
        finally:
            if descriptor >= 0:
                os.close(descriptor)
        after = cls._input_lstat(path, role=role)
        if not cls._same_file_identity(opened, after):
            raise ContractError(
                f"input_{role}_changed",
                "An exact input changed during validation.",
            )
        if digest.hexdigest() != expected_digest:
            raise ContractError(
                f"input_{role}_digest_mismatch",
                "An exact input does not match its declared digest.",
            )

    @classmethod
    def _require_distinct_input_identities(
        cls,
        source: Path,
        staged: Path,
    ) -> None:
        source_details = cls._input_lstat(source, role="source")
        staged_details = cls._input_lstat(staged, role="staged")
        if (source_details.st_dev, source_details.st_ino) == (
            staged_details.st_dev,
            staged_details.st_ino,
        ):
            raise ContractError(
                "input_stage_identity_conflict",
                "A staged input must be a distinct copy of its source.",
            )

    @classmethod
    def _require_exact_staging_inventory(
        cls,
        root: Path,
        *,
        expected_files: set[Path],
        expected_directories: set[Path],
    ) -> None:
        observed_files: set[Path] = set()
        observed_directories: set[Path] = {root}
        for current_name, directory_names, file_names in os.walk(
            root,
            topdown=True,
            followlinks=False,
        ):
            current = Path(current_name)
            for name in tuple(directory_names):
                directory = current / name
                details = cls._input_lstat(directory, role="staged")
                if cls._is_link_or_reparse(details) or not stat.S_ISDIR(
                    details.st_mode
                ):
                    raise ContractError(
                        "input_stage_link_unsupported",
                        "The staging layout contains an unsafe directory boundary.",
                    )
                observed_directories.add(directory)
            observed_files.update(current / name for name in file_names)
        contained_expected_directories = {
            path
            for path in expected_directories
            if path == root or root in path.parents
        }
        if (
            observed_files != expected_files
            or observed_directories != contained_expected_directories
        ):
            raise ContractError(
                "input_stage_layout_collision",
                "The staged input filesystem does not match the journaled layout.",
            )

    def cancel(self, attempt_id: str) -> AttemptRecord:
        record = self.journal.get_attempt(attempt_id)
        if record.state is AttemptState.PREPARED:
            self.journal.append_event(
                attempt_id=attempt_id,
                operation_key="cancelled_before_launch",
                event_type="cancelled",
                state=AttemptState.CANCELLED,
                detail_code="cancelled_before_launch",
            )
            return self.journal.get_attempt(attempt_id)
        if (
            record.state in TERMINAL_STATES
            or record.state is AttemptState.CANCEL_REQUESTED
        ):
            return record
        self.journal.append_event(
            attempt_id=attempt_id,
            operation_key="cancel_requested",
            event_type="cancel_requested",
            state=AttemptState.CANCEL_REQUESTED,
            detail_code="provider_cancel_requested",
            provider_ref=record.provider_ref,
        )
        record = self.journal.get_attempt(attempt_id)
        self._inject("after_cancel_persisted_before_provider", record)
        provider = self._provider(record.intent.provider_id)
        try:
            observation = provider.cancel(self._provider_request(record))
        except ProviderEffectUnknownError as exc:
            return self._record_unknown(record, exc.code, "cancel_unknown")
        except ProviderRejectedError:
            return self._record_unknown(
                record,
                "provider_cancel_rejected",
                "cancel_unknown",
            )
        except Exception:
            return self._record_unknown(
                record,
                "provider_cancel_exception",
                "cancel_unknown",
            )
        self._inject("after_provider_cancel_before_result_persisted", record)
        return self._apply_observation(record, observation, source="cancel")

    def reconcile(self, attempt_id: str) -> AttemptRecord:
        record = self.journal.get_attempt(attempt_id)
        if record.state is AttemptState.PREPARED:
            return record
        if record.state in TERMINAL_STATES and record.state is not AttemptState.UNKNOWN:
            return record
        provider = self._provider(record.intent.provider_id)
        try:
            observation = provider.reconcile(self._provider_request(record))
        except ProviderEffectUnknownError as exc:
            return self._record_unknown(record, exc.code, "reconcile_unknown")
        except Exception:
            # A failed observation creates no new provider effect. Preserve the
            # already durable state rather than inventing a transition.
            return record
        return self._apply_observation(record, observation, source="reconcile")

    def ingest_observation(
        self,
        attempt_id: str,
        observation: ProviderObservation,
    ) -> AttemptRecord:
        """Persist a provider-pushed observation under the same late-result rules."""
        record = self.journal.get_attempt(attempt_id)
        return self._apply_observation(record, observation, source="ingress")

    def recover(self) -> list[AttemptRecord]:
        """Reconcile durable nonfinal work; never call provider.launch."""
        recovered: list[AttemptRecord] = []
        for record in self.journal.list_recoverable():
            recovered.append(self.reconcile(record.attempt_id))
        return recovered

    def retry(self, previous_attempt_id: str) -> AttemptRecord:
        previous = self.journal.get_attempt(previous_attempt_id)
        self.journal.require_active_fence(previous.fence_id, previous.intent)
        capability = self._input_capability_for_intent(previous.intent)
        prompt_bytes = self._read_prompt_bytes(
            previous.intent.prompt_path,
            previous.intent.prompt_digest,
            maximum_bytes=capability.max_prompt_bytes,
        )
        self._require_input_capability(previous.intent, prompt_bytes)
        record = self.journal.retry(previous_attempt_id)
        self._stage_input_attachments(record)
        self.journal.append_event(
            attempt_id=record.attempt_id,
            operation_key="inputs_staged",
            event_type="inputs_staged",
            state=AttemptState.PREPARED,
            detail_code="input_attachments_staged",
        )
        return self.journal.get_attempt(record.attempt_id)

    def revoke_fence(self, fence_id: str) -> list[AttemptRecord]:
        """Fence future launch first, then best-effort stop active descendants."""
        self.journal.revoke_fence(fence_id)
        results: list[AttemptRecord] = []
        for record in self.journal.list_for_fence(fence_id):
            if record.state is AttemptState.PREPARED:
                self.journal.append_event(
                    attempt_id=record.attempt_id,
                    operation_key="fenced_before_launch",
                    event_type="fenced",
                    state=AttemptState.FENCED,
                    detail_code="provider_fence_revoked",
                    evidence_only=True,
                )
            elif record.state not in TERMINAL_STATES:
                self.journal.append_event(
                    attempt_id=record.attempt_id,
                    operation_key="fence_cancel_requested",
                    event_type="cancel_requested",
                    state=AttemptState.CANCEL_REQUESTED,
                    detail_code="fence_cancel_requested",
                    provider_ref=record.provider_ref,
                )
                current = self.journal.get_attempt(record.attempt_id)
                try:
                    observation = self._provider(current.intent.provider_id).cancel(
                        self._provider_request(current)
                    )
                except Exception:
                    self._record_unknown(
                        current,
                        "fence_cancel_unknown",
                        "fence_cancel_unknown",
                    )
                else:
                    if not self._observation_identity_matches(current, observation):
                        self._record_unknown(
                            current,
                            "provider_identity_mismatch",
                            "fence_cancel_unknown",
                        )
                    elif observation.state in {
                        ProviderState.CANCELLED,
                        ProviderState.SUCCEEDED,
                        ProviderState.FAILED,
                    }:
                        observation = self._seal_observation_artifacts(
                            current,
                            observation,
                        )
                        self.journal.append_event(
                            attempt_id=current.attempt_id,
                            operation_key=(
                                "fenced_terminal_"
                                + self._observation_digest(observation)
                            ),
                            event_type="fenced",
                            state=AttemptState.FENCED,
                            detail_code="provider_fence_revoked",
                            provider_ref=observation.provider_ref,
                            provider_state=observation.state,
                            evidence_only=True,
                            exit_code=observation.exit_code,
                            artifacts=observation.artifacts,
                        )
                    else:
                        self._record_unknown(
                            current,
                            "fence_cancel_unconfirmed",
                            "fence_cancel_unknown",
                        )
            results.append(self.journal.get_attempt(record.attempt_id))
        return results

    def _provider_request(self, record: AttemptRecord) -> ProviderRequest:
        capability = self._input_capability_for_intent(record.intent)
        prompt_bytes = self._read_prompt_bytes(
            record.intent.prompt_path,
            record.intent.prompt_digest,
            maximum_bytes=capability.max_prompt_bytes,
        )
        _capability, assessment = self._require_input_capability(
            record.intent,
            prompt_bytes,
        )
        execution_spec = self._provider_execution_spec(record, assessment)
        return ProviderRequest(
            attempt_id=record.attempt_id,
            provider_ref=record.provider_ref,
            binding_digest=record.intent.binding_digest,
            provider_execution_spec_sha256=execution_spec.digest,
            prompt_digest=record.intent.prompt_digest,
            prompt_byte_length=assessment.prompt_byte_length,
            prompt_input_assessment_sha256=assessment.digest,
            output_directory=self.output_directory(record),
            input_staging_root=record.input_staging_root,
            staged_attachments=record.staged_attachments,
        )

    def _record_unknown(
        self,
        record: AttemptRecord,
        detail_code: str,
        event_type: str,
    ) -> AttemptRecord:
        self.journal.append_event(
            attempt_id=record.attempt_id,
            operation_key=event_type,
            event_type=event_type,
            state=AttemptState.UNKNOWN,
            detail_code=detail_code,
            provider_ref=record.provider_ref,
            evidence_only=True,
        )
        return self.journal.get_attempt(record.attempt_id)

    def _apply_observation(
        self,
        record: AttemptRecord,
        observation: ProviderObservation,
        *,
        source: str,
    ) -> AttemptRecord:
        if not self._observation_identity_matches(record, observation):
            return self._record_unknown(
                record,
                "provider_identity_mismatch",
                source + "_unknown",
            )
        current = self.journal.get_attempt(record.attempt_id)
        _, fence_active = self.journal.get_fence(current.fence_id)
        if (
            current.state is AttemptState.UNKNOWN
            and observation.state in {ProviderState.NOT_FOUND, ProviderState.UNKNOWN}
        ):
            # Re-observing the same unresolved effect adds no fact.  UNKNOWN
            # remains the durable block; only a later exact terminal provider
            # observation may be appended as evidence-only late output.
            return current
        if current.state in TERMINAL_STATES or not fence_active:
            observation_digest = self._observation_digest(observation)
            recorded = self._matching_recorded_observation(
                current,
                observation,
                observation_digest,
            )
            if recorded is not None:
                self.verify_sealed_artifacts(current.attempt_id, recorded.artifacts)
                return current
            observation = self._seal_observation_artifacts(current, observation)
            self.journal.append_event(
                attempt_id=current.attempt_id,
                operation_key="late_" + observation_digest,
                event_type="late_result",
                state=current.state,
                detail_code="late_provider_observation",
                provider_ref=observation.provider_ref,
                provider_state=observation.state,
                evidence_only=True,
                exit_code=observation.exit_code,
                artifacts=observation.artifacts,
            )
            return self.journal.get_attempt(current.attempt_id)
        if observation.state in {ProviderState.NOT_FOUND, ProviderState.UNKNOWN}:
            return self._record_unknown(
                current,
                "provider_effect_unknown",
                source + "_unknown",
            )
        observation = self._seal_observation_artifacts(current, observation)
        state = {
            ProviderState.RUNNING: AttemptState.RUNNING,
            ProviderState.SUCCEEDED: AttemptState.SUCCEEDED,
            ProviderState.FAILED: AttemptState.FAILED,
            ProviderState.CANCELLED: AttemptState.CANCELLED,
        }[observation.state]
        operation_key = source + "_observed_" + observation.state.value
        self.journal.append_event(
            attempt_id=current.attempt_id,
            operation_key=operation_key,
            event_type="provider_observation",
            state=state,
            detail_code=observation.detail_code,
            provider_ref=observation.provider_ref,
            provider_state=observation.state,
            evidence_only=False,
            exit_code=observation.exit_code,
            artifacts=observation.artifacts,
        )
        return self.journal.get_attempt(current.attempt_id)

    @staticmethod
    def _observation_identity_matches(
        record: AttemptRecord,
        observation: ProviderObservation,
    ) -> bool:
        return (
            observation.provider_id == record.intent.provider_id
            and (
                record.provider_ref is None
                or observation.provider_ref == record.provider_ref
            )
        )

    def _matching_recorded_observation(
        self,
        record: AttemptRecord,
        observation: ProviderObservation,
        observation_digest: str,
    ):
        digest_keys = {
            "late_" + observation_digest,
            "fenced_terminal_" + observation_digest,
        }
        for event in self.journal.events(record.attempt_id):
            if event.operation_key in digest_keys:
                return event
            if (
                event.event_type == "provider_observation"
                and event.provider_ref is not None
                and event.provider_state is not None
                and self._observation_digest_fields(
                    provider_id=record.intent.provider_id,
                    provider_ref=event.provider_ref,
                    state=event.provider_state,
                    detail_code=event.detail_code,
                    exit_code=event.exit_code,
                    artifacts=event.artifacts,
                )
                == observation_digest
            ):
                return event
        return None

    def _seal_observation_artifacts(
        self,
        record: AttemptRecord,
        observation: ProviderObservation,
    ) -> ProviderObservation:
        if not observation.artifacts:
            return observation
        output_root = Path(record.intent.output_root)
        output_directory = output_root / record.attempt_id
        self._require_directory_without_reparse(
            output_root,
            unavailable_code="artifact_output_unavailable",
        )
        self._require_directory_without_reparse(
            output_directory,
            unavailable_code="artifact_output_unavailable",
        )
        sealed_directory = self._sealed_directory(record)
        self._ensure_sealed_directory(sealed_directory)
        resolved_output = self._require_safe_artifact_boundaries(
            record,
            sealed_directory,
            require_output=True,
        )
        sealed_artifacts: list[OutputArtifact] = []
        for artifact in observation.artifacts:
            path = Path(artifact.path)
            try:
                relative = path.relative_to(output_directory)
            except ValueError as exc:
                raise ContractError(
                    "artifact_outside_attempt",
                    "A provider artifact path is outside the exact Attempt output directory.",
                ) from exc
            if not relative.parts:
                raise ContractError(
                    "artifact_not_regular_file",
                    "A provider artifact must identify one regular file.",
                )
            current = output_directory
            for index, component in enumerate(relative.parts):
                current /= component
                details = self._lstat_artifact_path(current)
                if self._is_link_or_reparse(details):
                    raise ContractError(
                        "artifact_link_unsupported",
                        "Provider artifacts cannot traverse a symlink or reparse point.",
                    )
                is_final = index == len(relative.parts) - 1
                if is_final and not stat.S_ISREG(details.st_mode):
                    raise ContractError(
                        "artifact_not_regular_file",
                        "A provider artifact must identify one regular file.",
                    )
                if not is_final and not stat.S_ISDIR(details.st_mode):
                    raise ContractError(
                        "artifact_unavailable",
                        "A provider artifact path component is unavailable.",
                    )
            try:
                path.resolve(strict=True).relative_to(resolved_output)
            except ValueError as exc:
                raise ContractError(
                    "artifact_outside_attempt",
                    "A provider artifact resolves outside the exact Attempt output directory.",
                ) from exc
            except (OSError, RuntimeError) as exc:
                raise ContractError(
                    "artifact_unavailable",
                    "A provider artifact is unavailable.",
                ) from exc
            sealed_path = self._seal_artifact(
                path,
                sealed_directory,
                expected_size=artifact.size_bytes,
                expected_digest=artifact.sha256,
            )
            sealed_artifacts.append(
                OutputArtifact(
                    name=artifact.name,
                    path=str(sealed_path),
                    sha256=artifact.sha256,
                    size_bytes=artifact.size_bytes,
                    media_type=artifact.media_type,
                    encoding=artifact.encoding,
                )
            )
        return replace(observation, artifacts=tuple(sealed_artifacts))

    def _sealed_directory(self, record: AttemptRecord) -> Path:
        return self._artifact_store_root / record.attempt_id

    def _require_safe_artifact_boundaries(
        self,
        record: AttemptRecord,
        sealed_directory: Path,
        *,
        require_output: bool = False,
    ) -> Path:
        resolved_output = self._require_provider_output_disjoint(
            record,
            require_output=require_output,
        )
        self._require_directory_without_reparse(
            sealed_directory,
            unavailable_code="artifact_seal_unavailable",
        )
        try:
            resolved_store = self._artifact_store_root.resolve(strict=True)
            resolved_sealed = sealed_directory.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ContractError(
                "artifact_seal_unavailable",
                "The adapter-owned artifact seal directory is unavailable.",
            ) from exc
        if resolved_sealed.parent != resolved_store:
            raise ContractError(
                "artifact_seal_path_mismatch",
                "The Attempt seal directory is outside the adapter-owned artifact store.",
            )

        return resolved_output

    def _require_provider_output_disjoint(
        self,
        record: AttemptRecord,
        *,
        require_output: bool,
    ) -> Path:
        self._require_directory_without_reparse(
            self._artifact_store_root,
            unavailable_code="artifact_seal_unavailable",
        )
        output_root = Path(record.intent.output_root)
        output_directory = output_root / record.attempt_id
        if require_output:
            self._require_directory_without_reparse(
                output_root,
                unavailable_code="artifact_output_unavailable",
            )
            self._require_directory_without_reparse(
                output_directory,
                unavailable_code="artifact_output_unavailable",
            )
        try:
            resolved_output = output_directory.resolve(strict=require_output)
        except (OSError, RuntimeError) as exc:
            raise ContractError(
                "artifact_output_unavailable",
                "The exact Attempt output directory is unavailable.",
            ) from exc
        try:
            resolved_store = self._artifact_store_root.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ContractError(
                "artifact_seal_unavailable",
                "The adapter-owned artifact store is unavailable.",
            ) from exc
        try:
            resolved_inputs = self._input_stage_store_root.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ContractError(
                "input_stage_unavailable",
                "The adapter-owned input staging store is unavailable.",
            ) from exc
        if self._paths_overlap(resolved_output, resolved_store) or self._paths_overlap(
            resolved_output,
            resolved_inputs,
        ):
            raise ContractError(
                "artifact_boundary_overlap",
                "Provider output, staged input, and artifact custody must be disjoint.",
            )
        return resolved_output

    @staticmethod
    def _paths_overlap(first: Path, second: Path) -> bool:
        try:
            first.relative_to(second)
        except ValueError:
            pass
        else:
            return True
        try:
            second.relative_to(first)
        except ValueError:
            return False
        return True

    @classmethod
    def _ensure_sealed_directory(cls, path: Path) -> None:
        try:
            path.mkdir(mode=0o700, exist_ok=True)
        except OSError as exc:
            raise ContractError(
                "artifact_seal_unavailable",
                "The adapter-owned artifact seal directory is unavailable.",
            ) from exc
        try:
            cls._require_directory_without_reparse(
                path,
                unavailable_code="artifact_seal_unavailable",
            )
        except ContractError as exc:
            if exc.code == "artifact_link_unsupported":
                raise ContractError(
                    "artifact_seal_collision",
                    "The adapter-owned artifact seal path is not a safe directory.",
                ) from exc
            raise

    @classmethod
    def _seal_artifact(
        cls,
        source: Path,
        sealed_directory: Path,
        *,
        expected_size: int,
        expected_digest: str,
    ) -> Path:
        final_path = sealed_directory / f"sha256-{expected_digest}.artifact"
        try:
            temporary_descriptor, temporary_name = tempfile.mkstemp(
                prefix=".sealing-",
                suffix=".tmp",
                dir=sealed_directory,
            )
        except OSError as exc:
            raise ContractError(
                "artifact_seal_unavailable",
                "A temporary artifact seal could not be created.",
            ) from exc
        temporary_path = Path(temporary_name)
        try:
            owned_descriptor = temporary_descriptor
            temporary_descriptor = -1
            cls._copy_verified_artifact(
                source,
                owned_descriptor,
                expected_size=expected_size,
                expected_digest=expected_digest,
            )
            try:
                os.link(temporary_path, final_path)
            except FileExistsError:
                cls._verify_existing_seal(
                    final_path,
                    expected_size=expected_size,
                    expected_digest=expected_digest,
                )
            except OSError as exc:
                raise ContractError(
                    "artifact_seal_publication_failed",
                    "The verified artifact seal could not be published atomically.",
                ) from exc
            else:
                try:
                    temporary_path.unlink()
                except OSError as exc:
                    try:
                        final_path.unlink()
                    except OSError:
                        pass
                    raise ContractError(
                        "artifact_seal_cleanup_failed",
                        "The published seal could not be detached from its temporary name.",
                    ) from exc
                try:
                    cls._verify_artifact_content(
                        final_path,
                        expected_size,
                        expected_digest,
                        require_single_link=True,
                        seal=True,
                    )
                except ContractError as exc:
                    try:
                        final_path.unlink()
                    except OSError:
                        pass
                    raise ContractError(
                        "artifact_seal_publication_failed",
                        "The published artifact seal failed verification.",
                    ) from exc
            return final_path
        finally:
            if temporary_descriptor >= 0:
                os.close(temporary_descriptor)
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise ContractError(
                    "artifact_seal_cleanup_failed",
                    "A temporary artifact seal could not be removed.",
                ) from exc

    @classmethod
    def _copy_verified_artifact(
        cls,
        source: Path,
        temporary_descriptor: int,
        *,
        expected_size: int,
        expected_digest: str,
    ) -> None:
        with os.fdopen(temporary_descriptor, "wb") as sealed_stream:
            before = cls._lstat_artifact_path(source)
            if cls._is_link_or_reparse(before):
                raise ContractError(
                    "artifact_link_unsupported",
                    "Provider artifacts cannot be symlinks or reparse points.",
                )
            if not stat.S_ISREG(before.st_mode):
                raise ContractError(
                    "artifact_not_regular_file",
                    "A provider artifact must identify one regular file.",
                )
            if before.st_nlink != 1:
                raise ContractError(
                    "artifact_link_unsupported",
                    "Provider artifacts cannot have multiple hard-link names.",
                )

            flags = (
                os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            )
            try:
                source_descriptor = os.open(source, flags)
            except OSError as exc:
                raise ContractError(
                    "artifact_unavailable",
                    "A provider artifact could not be opened safely.",
                ) from exc
            with os.fdopen(source_descriptor, "rb") as source_stream:
                opened = os.fstat(source_stream.fileno())
                if cls._is_link_or_reparse(opened) or not stat.S_ISREG(opened.st_mode):
                    raise ContractError(
                        "artifact_not_regular_file",
                        "A provider artifact must remain one regular file.",
                    )
                if opened.st_nlink != 1:
                    raise ContractError(
                        "artifact_link_unsupported",
                        "Provider artifacts cannot have multiple hard-link names.",
                    )
                if not cls._same_file_identity(before, opened):
                    raise ContractError(
                        "artifact_changed_during_validation",
                        "A provider artifact changed while it was being validated.",
                    )
                if opened.st_size != expected_size:
                    raise ContractError(
                        "artifact_size_mismatch",
                        "A provider artifact size does not match its declared metadata.",
                    )
                digest = hashlib.sha256()
                copied_size = 0
                for chunk in iter(lambda: source_stream.read(1024 * 1024), b""):
                    digest.update(chunk)
                    sealed_stream.write(chunk)
                    copied_size += len(chunk)
                sealed_stream.flush()
                os.fsync(sealed_stream.fileno())

        after = cls._lstat_artifact_path(source)
        if (
            cls._is_link_or_reparse(after)
            or not stat.S_ISREG(after.st_mode)
            or not cls._same_file_identity(opened, after)
            or copied_size != expected_size
            or after.st_nlink != 1
        ):
            raise ContractError(
                "artifact_changed_during_validation",
                "A provider artifact changed while it was being validated.",
            )
        if digest.hexdigest() != expected_digest:
            raise ContractError(
                "artifact_digest_mismatch",
                "A provider artifact digest does not match its declared metadata.",
            )

    @classmethod
    def _verify_existing_seal(
        cls,
        path: Path,
        *,
        expected_size: int,
        expected_digest: str,
    ) -> None:
        try:
            cls._verify_artifact_content(
                path,
                expected_size,
                expected_digest,
                require_single_link=True,
                seal=True,
            )
        except ContractError as exc:
            raise ContractError(
                "artifact_seal_collision",
                "Existing content conflicts with the content-addressed artifact seal.",
            ) from exc

    @classmethod
    def _require_directory_without_reparse(
        cls,
        path: Path,
        *,
        unavailable_code: str,
    ) -> None:
        try:
            details = path.lstat()
        except OSError as exc:
            raise ContractError(
                unavailable_code,
                "The exact Attempt output directory is unavailable.",
            ) from exc
        if cls._is_link_or_reparse(details):
            raise ContractError(
                "artifact_link_unsupported",
                "The Attempt output boundary cannot be a symlink or reparse point.",
            )
        if not stat.S_ISDIR(details.st_mode):
            raise ContractError(
                unavailable_code,
                "The exact Attempt output directory is unavailable.",
            )

    @staticmethod
    def _lstat_artifact_path(path: Path) -> os.stat_result:
        try:
            return path.lstat()
        except OSError as exc:
            raise ContractError(
                "artifact_unavailable",
                "A provider artifact is unavailable.",
            ) from exc

    @staticmethod
    def _is_link_or_reparse(details: os.stat_result) -> bool:
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        file_attributes = getattr(details, "st_file_attributes", 0)
        return stat.S_ISLNK(details.st_mode) or bool(file_attributes & reparse_flag)

    @classmethod
    def _verify_artifact_content(
        cls,
        path: Path,
        expected_size: int,
        expected_digest: str,
        *,
        require_single_link: bool = False,
        seal: bool = False,
    ) -> None:
        before = cls._lstat_artifact_path(path)
        if cls._is_link_or_reparse(before):
            raise ContractError(
                "artifact_link_unsupported",
                "Provider artifacts cannot be symlinks or reparse points.",
            )
        if not stat.S_ISREG(before.st_mode):
            raise ContractError(
                "artifact_not_regular_file",
                "A provider artifact must identify one regular file.",
            )
        if require_single_link and before.st_nlink != 1:
            raise ContractError(
                "artifact_seal_link_unsupported"
                if seal
                else "artifact_link_unsupported",
                "An artifact seal cannot have multiple hard-link names."
                if seal
                else "Provider artifacts cannot have multiple hard-link names.",
            )

        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(path, flags)
        except OSError as exc:
            raise ContractError(
                "artifact_unavailable",
                "A provider artifact could not be opened safely.",
            ) from exc
        try:
            with os.fdopen(descriptor, "rb") as stream:
                descriptor = -1
                opened = os.fstat(stream.fileno())
                if cls._is_link_or_reparse(opened) or not stat.S_ISREG(opened.st_mode):
                    raise ContractError(
                        "artifact_not_regular_file",
                        "A provider artifact must remain one regular file.",
                    )
                if require_single_link and opened.st_nlink != 1:
                    raise ContractError(
                        "artifact_seal_link_unsupported"
                        if seal
                        else "artifact_link_unsupported",
                        "An artifact seal cannot have multiple hard-link names."
                        if seal
                        else "Provider artifacts cannot have multiple hard-link names.",
                    )
                if not cls._same_file_identity(before, opened):
                    raise ContractError(
                        "artifact_changed_during_validation",
                        "A provider artifact changed while it was being validated.",
                    )
                if opened.st_size != expected_size:
                    raise ContractError(
                        "artifact_size_mismatch",
                        "A provider artifact size does not match its declared metadata.",
                    )
                digest = hashlib.sha256()
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
        finally:
            if descriptor >= 0:
                os.close(descriptor)

        after = cls._lstat_artifact_path(path)
        if (
            cls._is_link_or_reparse(after)
            or not stat.S_ISREG(after.st_mode)
            or not cls._same_file_identity(opened, after)
            or after.st_size != expected_size
            or (require_single_link and after.st_nlink != 1)
        ):
            raise ContractError(
                "artifact_changed_during_validation",
                "A provider artifact changed while it was being validated.",
            )
        if digest.hexdigest() != expected_digest:
            raise ContractError(
                "artifact_digest_mismatch",
                "A provider artifact digest does not match its declared metadata.",
            )

    @staticmethod
    def _same_file_identity(first: os.stat_result, second: os.stat_result) -> bool:
        return (
            first.st_dev,
            first.st_ino,
            first.st_size,
            first.st_mtime_ns,
        ) == (
            second.st_dev,
            second.st_ino,
            second.st_size,
            second.st_mtime_ns,
        )

    @classmethod
    def _observation_digest(cls, observation: ProviderObservation) -> str:
        return cls._observation_digest_fields(
            provider_id=observation.provider_id,
            provider_ref=observation.provider_ref,
            state=observation.state,
            detail_code=observation.detail_code,
            exit_code=observation.exit_code,
            artifacts=observation.artifacts,
        )

    @staticmethod
    def _observation_digest_fields(
        *,
        provider_id: str,
        provider_ref: str,
        state: ProviderState,
        detail_code: str,
        exit_code: int | None,
        artifacts: Iterable[OutputArtifact],
    ) -> str:
        return sha256_bytes(
            canonical_json_bytes(
                {
                    "provider_id": provider_id,
                    "provider_ref": provider_ref,
                    "state": state.value,
                    "detail_code": detail_code,
                    "exit_code": exit_code,
                    "artifacts": [
                        {
                            "name": artifact.name,
                            "sha256": artifact.sha256,
                            "size_bytes": artifact.size_bytes,
                        }
                        for artifact in artifacts
                    ],
                }
            )
        )
