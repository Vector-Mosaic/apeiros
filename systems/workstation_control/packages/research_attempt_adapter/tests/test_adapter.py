from __future__ import annotations

import os
import json
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from systems.workstation_control.packages.research_attempt_adapter import (
    AttemptBlockedError,
    AttemptIntent,
    AttemptJournal,
    AttemptState,
    AttemptTerminationClass,
    AttemptTerminationObservation,
    CancellationPolicy,
    CodexExecProvider,
    ContractError,
    EnforcementLevel,
    ExecutionFence,
    ExecutionPolicyRequirements,
    FakeAttemptProvider,
    FakeProviderBackend,
    FakeSourceVerifier,
    InjectedCrash,
    JournalConflictError,
    NetworkPolicy,
    OutputArtifact,
    PreparedAttemptReceipt,
    ProviderEffectCertainty,
    ProviderObservation,
    ProviderRejectedError,
    ProviderState,
    PromptInputAssessment,
    ResearchAttemptAdapter,
    ResourceRequest,
    SandboxPolicy,
    SourceAttachment,
    SourceVerification,
    SourceVerificationError,
    sha256_bytes,
    sha256_file,
)


def _digest(character: str) -> str:
    return character * 64


class ResearchAttemptAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.work = self.root / "work"
        self.work.mkdir()
        self.prompt = self.root / "prompt.txt"
        self.prompt_body = b"PRIVATE-PROMPT-BODY-DO-NOT-PERSIST\n"
        self.prompt.write_bytes(self.prompt_body)
        self.output = self.root / "outputs"
        self.journal_path = self.root / "attempts.sqlite"
        self.journal = AttemptJournal(self.journal_path)
        self.backend = FakeProviderBackend()
        self.provider = FakeAttemptProvider(self.backend)
        self.provider_input_capability = self.provider.input_capability(
            "fake-provider.v1",
            "fake-model.v1",
        )
        self.source_verifier = FakeSourceVerifier()
        self.adapter = ResearchAttemptAdapter(
            self.journal,
            [self.provider],
            source_verifier=self.source_verifier,
        )
        self.intent = self.make_intent()
        self.fence = self.make_fence()
        self.adapter.install_fence(self.fence)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def make_intent(self, **overrides) -> AttemptIntent:
        values = {
            "intent_id": "intent.project-a.mission-a.work-unit-a",
            "intent_digest": _digest("1"),
            "project_id": "project-a",
            "project_digest": _digest("2"),
            "mission_id": "mission-a",
            "mission_digest": _digest("3"),
            "branch_id": "branch-a",
            "branch_digest": _digest("4"),
            "strategy_id": "strategy-a",
            "strategy_digest": _digest("5"),
            "session_id": "session-a",
            "session_digest": _digest("6"),
            "context_id": "context-a",
            "context_digest": _digest("7"),
            "semantic_work_unit_id": "work-unit-a",
            "semantic_work_unit_digest": _digest("8"),
            "configuration_id": "configuration-a",
            "configuration_digest": _digest("9"),
            "coordination_id": "coordination-a",
            "coordination_digest": _digest("a"),
            "authorization_id": "authorization-a",
            "authorization_digest": _digest("b"),
            "source_commit": "c" * 40,
            "source_digest": _digest("d"),
            "provider_id": "fake_provider",
            "provider_profile": "fake-provider.v1",
            "model_profile": "fake-model.v1",
            "reasoning_effort": "not_applicable",
            "sandbox_policy": SandboxPolicy.READ_ONLY,
            "resource_request": ResourceRequest(
                vcpu=1,
                memory_mb=512,
                disk_mb=1024,
                timeout_seconds=60,
                max_output_bytes=1024 * 1024,
            ),
            "allowed_tools": ("python",),
            "network_policy": NetworkPolicy.DENIED,
            "network_allowlist": (),
            "cancellation_policy": CancellationPolicy(),
            "execution_policy_requirements": ExecutionPolicyRequirements(
                resource_minimum=EnforcementLevel.HARD,
                tool_minimum=EnforcementLevel.HARD,
                network_minimum=EnforcementLevel.HARD,
                sandbox_minimum=EnforcementLevel.HARD,
            ),
            "execution_policy_sha256": _digest("e"),
            "context_composition_policy_sha256": _digest("f"),
            "provider_input_capability_sha256": (
                self.provider_input_capability.digest
            ),
            "source_attachments": (),
            "working_directory": str(self.work),
            "prompt_path": str(self.prompt),
            "prompt_digest": sha256_file(self.prompt),
            "output_root": str(self.output),
        }
        values.update(overrides)
        return AttemptIntent(**values)

    def make_fence(self, **overrides) -> ExecutionFence:
        values = {
            "fence_id": "fence-1",
            "provider_id": "fake_provider",
            "coordination_id": "coordination-a",
            "coordination_digest": _digest("a"),
            "authorization_id": "authorization-a",
            "authorization_digest": _digest("b"),
            "source_commit": "c" * 40,
            "source_digest": _digest("d"),
        }
        values.update(overrides)
        return ExecutionFence(**values)

    def prepare(self):
        return self.adapter.prepare(self.intent, fence_id=self.fence.fence_id)

    def make_attachment(
        self,
        *,
        logical_name: str = "evidence/result.txt",
        source_name: str = "source.txt",
        body: bytes = b"exact attachment\n",
        media_type: str = "text/plain",
        encoding: str | None = "utf-8",
    ) -> SourceAttachment:
        source_root = self.root / "cas"
        source_root.mkdir(exist_ok=True)
        source = source_root / source_name
        source.write_bytes(body)
        return SourceAttachment(
            logical_name=logical_name,
            source_path=str(source),
            sha256=sha256_file(source),
            byte_length=len(body),
            media_type=media_type,
            encoding=encoding,
        )

    def test_prepare_is_idempotent_and_conflicting_identity_is_rejected(self) -> None:
        first = self.prepare()
        second = self.prepare()
        self.assertEqual(first.attempt_id, second.attempt_id)
        self.assertEqual(first.state, AttemptState.PREPARED)
        conflict = self.make_intent(intent_digest=_digest("a"))
        with self.assertRaises(JournalConflictError) as raised:
            self.adapter.prepare(conflict, fence_id=self.fence.fence_id)
        self.assertEqual(raised.exception.code, "intent_identity_conflict")

    def test_prepared_receipt_is_issued_and_reissued_idempotently(self) -> None:
        prepared = self.prepare()
        events_before = self.journal.events(prepared.attempt_id)

        first = self.adapter.issue_prepared_attempt_receipt(prepared.attempt_id)
        second = self.adapter.issue_prepared_attempt_receipt(prepared.attempt_id)

        first.verify_issued()
        self.assertEqual(first, second)
        self.assertEqual(first.digest, second.digest)
        self.assertEqual(first.attempt_id, prepared.attempt_id)
        self.assertEqual(first.chain_id, prepared.chain_id)
        self.assertEqual(first.attempt_sequence, 1)
        self.assertIsNone(first.previous_attempt_id)
        self.assertEqual(first.fence_id, prepared.fence_id)
        self.assertEqual(first.intent_id, prepared.intent.intent_id)
        self.assertEqual(first.intent_digest, prepared.intent.intent_digest)
        self.assertEqual(
            first.intent_binding_digest,
            prepared.intent.binding_digest,
        )
        self.assertEqual(first.journal_schema_version, 6)
        self.assertEqual(first.provider_id, "fake_provider")
        self.assertEqual(first.provider_profile, "fake-provider.v1")
        self.assertEqual(first.model_profile, "fake-model.v1")
        self.assertEqual(first.reasoning_effort, "not_applicable")
        self.assertEqual(first.attempt_state, AttemptState.PREPARED)
        self.assertIs(
            self.adapter.verify_issued_prepared_attempt_receipt(first),
            first,
        )
        self.assertEqual(self.journal.events(prepared.attempt_id), events_before)
        self.assertEqual(self.backend.launch_calls, 0)

    def test_forged_altered_and_tampered_prepared_receipts_are_rejected(self) -> None:
        prepared = self.prepare()
        issued = self.adapter.issue_prepared_attempt_receipt(prepared.attempt_id)

        forged = PreparedAttemptReceipt(**issued.as_dict())
        with self.assertRaises(ContractError) as forged_error:
            forged.verify_issued()
        self.assertEqual(
            forged_error.exception.code,
            "prepared_attempt_receipt_not_issued",
        )
        with self.assertRaises(AttemptBlockedError) as adapter_error:
            self.adapter.verify_issued_prepared_attempt_receipt(forged)
        self.assertEqual(
            adapter_error.exception.code,
            "prepared_attempt_receipt_not_issued",
        )

        altered = replace(issued, journal_record_sha256=_digest("0"))
        with self.assertRaises(ContractError) as altered_error:
            altered.verify_issued()
        self.assertEqual(
            altered_error.exception.code,
            "prepared_attempt_receipt_not_issued",
        )

        tampered = self.adapter.issue_prepared_attempt_receipt(prepared.attempt_id)
        object.__setattr__(tampered, "staged_inventory_sha256", _digest("a"))
        with self.assertRaises(ContractError) as tampered_error:
            tampered.verify_issued()
        self.assertEqual(
            tampered_error.exception.code,
            "prepared_attempt_receipt_not_issued",
        )
        self.assertEqual(self.backend.launch_calls, 0)

    def test_prepared_receipt_rejects_nonprepared_and_stale_journal_state(self) -> None:
        prepared = self.prepare()
        stale = self.adapter.issue_prepared_attempt_receipt(prepared.attempt_id)
        self.journal.append_event(
            attempt_id=prepared.attempt_id,
            operation_key="receipt_stale_probe",
            event_type="receipt_stale_probe",
            state=AttemptState.PREPARED,
            detail_code="receipt_stale_probe",
        )
        with self.assertRaises(AttemptBlockedError) as stale_error:
            self.adapter.verify_issued_prepared_attempt_receipt(stale)
        self.assertEqual(
            stale_error.exception.code,
            "prepared_attempt_receipt_stale",
        )

        self.adapter.revoke_fence(self.fence.fence_id)
        with self.assertRaises(AttemptBlockedError) as state_error:
            self.adapter.issue_prepared_attempt_receipt(prepared.attempt_id)
        self.assertEqual(
            state_error.exception.code,
            "prepared_attempt_receipt_unavailable",
        )
        self.assertEqual(self.backend.launch_calls, 0)

    def test_prepared_receipt_rechecks_staged_inventory_bytes(self) -> None:
        attachment = self.make_attachment()
        prepared = self.adapter.prepare(
            self.make_intent(source_attachments=(attachment,)),
            fence_id=self.fence.fence_id,
        )
        receipt = self.adapter.issue_prepared_attempt_receipt(prepared.attempt_id)
        Path(prepared.staged_attachments[0].staged_path).write_bytes(b"substituted")

        with self.assertRaises(ContractError) as raised:
            self.adapter.verify_issued_prepared_attempt_receipt(receipt)
        self.assertIn(
            raised.exception.code,
            {"input_staged_digest_mismatch", "input_staged_length_mismatch"},
        )
        self.assertEqual(self.backend.launch_calls, 0)

    def test_prepared_receipt_rejects_wrong_retry_lineage(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        self.provider.set_observation(
            running.attempt_id,
            ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{running.attempt_id}",
                state=ProviderState.FAILED,
                detail_code="fake_failed",
                exit_code=1,
            ),
        )
        failed = self.adapter.reconcile(running.attempt_id)
        retry = self.adapter.retry(failed.attempt_id)
        valid_receipt = self.adapter.issue_prepared_attempt_receipt(retry.attempt_id)
        self.assertEqual(valid_receipt.attempt_sequence, 2)
        self.assertEqual(valid_receipt.previous_attempt_id, failed.attempt_id)
        self.assertIs(
            self.adapter.verify_issued_prepared_attempt_receipt(valid_receipt),
            valid_receipt,
        )
        original_get_attempt = self.journal.get_attempt

        def wrong_predecessor(attempt_id: str):
            record = original_get_attempt(attempt_id)
            if attempt_id == failed.attempt_id:
                return replace(record, chain_id="rac-wrong-lineage")
            return record

        with patch.object(
            self.journal,
            "get_attempt",
            side_effect=wrong_predecessor,
        ):
            with self.assertRaises(AttemptBlockedError) as raised:
                self.adapter.issue_prepared_attempt_receipt(retry.attempt_id)
        self.assertEqual(
            raised.exception.code,
            "prepared_attempt_lineage_invalid",
        )

    def test_termination_observation_is_issued_reissued_and_tamper_evident(
        self,
    ) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        self.provider.set_observation(
            running.attempt_id,
            ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{running.attempt_id}",
                state=ProviderState.FAILED,
                detail_code="fake_failed",
                exit_code=1,
            ),
        )
        failed = self.adapter.reconcile(running.attempt_id)
        events_before = tuple(self.journal.events(failed.attempt_id))

        first = self.adapter.issue_attempt_termination_observation(
            failed.attempt_id
        )
        second = self.adapter.issue_attempt_termination_observation(
            failed.attempt_id
        )

        first.verify_issued()
        self.assertEqual(first, second)
        self.assertEqual(first.digest, second.digest)
        self.assertEqual(first.attempt_id, failed.attempt_id)
        self.assertEqual(first.chain_id, failed.chain_id)
        self.assertEqual(first.attempt_sequence, 1)
        self.assertIsNone(first.previous_attempt_id)
        self.assertEqual(first.fence_id, failed.fence_id)
        self.assertEqual(first.intent_id, failed.intent.intent_id)
        self.assertEqual(first.intent_digest, failed.intent.intent_digest)
        self.assertEqual(
            first.intent_binding_digest,
            failed.intent.binding_digest,
        )
        self.assertEqual(first.journal_schema_version, 6)
        self.assertEqual(first.provider_id, "fake_provider")
        self.assertEqual(first.provider_profile, "fake-provider.v1")
        self.assertEqual(first.model_profile, "fake-model.v1")
        self.assertEqual(first.reasoning_effort, "not_applicable")
        self.assertIs(first.attempt_state, AttemptState.FAILED)
        self.assertIs(
            first.termination_class,
            AttemptTerminationClass.PROVIDER_FAILED,
        )
        self.assertIs(
            first.provider_effect_certainty,
            ProviderEffectCertainty.KNOWN,
        )
        self.assertFalse(first.cancellation_requested)
        self.assertIs(
            first.primary_provider_state,
            ProviderState.FAILED,
        )
        self.assertIsNone(first.late_provider_state)
        self.assertIs(
            self.adapter.verify_issued_attempt_termination_observation(first),
            first,
        )
        self.assertEqual(tuple(self.journal.events(failed.attempt_id)), events_before)

        forged = AttemptTerminationObservation(**first.as_dict())
        with self.assertRaises(ContractError) as forged_error:
            forged.verify_issued()
        self.assertEqual(
            forged_error.exception.code,
            "attempt_termination_observation_not_issued",
        )
        with self.assertRaises(AttemptBlockedError) as adapter_error:
            self.adapter.verify_issued_attempt_termination_observation(forged)
        self.assertEqual(
            adapter_error.exception.code,
            "attempt_termination_observation_not_issued",
        )

        altered = replace(first, event_history_sha256=_digest("0"))
        with self.assertRaises(ContractError) as altered_error:
            altered.verify_issued()
        self.assertEqual(
            altered_error.exception.code,
            "attempt_termination_observation_not_issued",
        )

        tampered = self.adapter.issue_attempt_termination_observation(
            failed.attempt_id
        )
        object.__setattr__(tampered, "termination_event_sha256", _digest("a"))
        with self.assertRaises(ContractError) as tampered_error:
            tampered.verify_issued()
        self.assertEqual(
            tampered_error.exception.code,
            "attempt_termination_observation_not_issued",
        )
        self.assertEqual(self.backend.launch_calls, 1)

    def test_termination_observation_rejects_nonterminal_attempts(self) -> None:
        prepared = self.prepare()
        with self.assertRaises(AttemptBlockedError) as prepared_error:
            self.adapter.issue_attempt_termination_observation(prepared.attempt_id)
        self.assertEqual(
            prepared_error.exception.code,
            "attempt_termination_observation_unavailable",
        )

        running = self.adapter.dispatch(prepared.attempt_id)
        with self.assertRaises(AttemptBlockedError) as running_error:
            self.adapter.issue_attempt_termination_observation(running.attempt_id)
        self.assertEqual(
            running_error.exception.code,
            "attempt_termination_observation_unavailable",
        )

    def test_termination_observation_rejects_wrong_retry_lineage(self) -> None:
        first_running = self.adapter.dispatch(self.prepare().attempt_id)
        self.provider.set_observation(
            first_running.attempt_id,
            ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{first_running.attempt_id}",
                state=ProviderState.FAILED,
                detail_code="fake_failed",
                exit_code=1,
            ),
        )
        first_failed = self.adapter.reconcile(first_running.attempt_id)
        retry_running = self.adapter.dispatch(
            self.adapter.retry(first_failed.attempt_id).attempt_id
        )
        self.provider.set_observation(
            retry_running.attempt_id,
            ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{retry_running.attempt_id}",
                state=ProviderState.FAILED,
                detail_code="fake_failed",
                exit_code=1,
            ),
        )
        retry_failed = self.adapter.reconcile(retry_running.attempt_id)
        original_get_attempt = self.journal.get_attempt

        def wrong_predecessor(attempt_id: str):
            record = original_get_attempt(attempt_id)
            if attempt_id == first_failed.attempt_id:
                return replace(record, chain_id="rac-wrong-lineage")
            return record

        with patch.object(
            self.journal,
            "get_attempt",
            side_effect=wrong_predecessor,
        ):
            with self.assertRaises(AttemptBlockedError) as raised:
                self.adapter.issue_attempt_termination_observation(
                    retry_failed.attempt_id
                )
        self.assertEqual(
            raised.exception.code,
            "attempt_termination_lineage_invalid",
        )

    def test_termination_observation_rejects_malformed_terminal_history(
        self,
    ) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        self.provider.set_observation(
            running.attempt_id,
            ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{running.attempt_id}",
                state=ProviderState.FAILED,
                detail_code="fake_failed",
                exit_code=1,
            ),
        )
        failed = self.adapter.reconcile(running.attempt_id)
        events = self.journal.events(failed.attempt_id)
        events[-1] = replace(
            events[-1],
            operation_key="forged_observation",
        )

        with patch.object(self.journal, "events", return_value=events):
            with self.assertRaises(AttemptBlockedError) as raised:
                self.adapter.issue_attempt_termination_observation(
                    failed.attempt_id
                )
        self.assertEqual(
            raised.exception.code,
            "attempt_termination_history_invalid",
        )

    def test_unknown_termination_remains_unknown_with_late_success_separate(
        self,
    ) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        self.backend.next_cancel_error = "unknown"
        unknown = self.adapter.cancel(running.attempt_id)
        before_late = self.adapter.issue_attempt_termination_observation(
            unknown.attempt_id
        )
        self.assertIs(before_late.attempt_state, AttemptState.UNKNOWN)
        self.assertIs(
            before_late.termination_class,
            AttemptTerminationClass.UNKNOWN_EFFECT,
        )
        self.assertIs(
            before_late.provider_effect_certainty,
            ProviderEffectCertainty.UNKNOWN,
        )
        self.assertTrue(before_late.cancellation_requested)
        self.assertIsNone(before_late.primary_observation_sequence)
        self.assertIsNone(before_late.primary_observation_sha256)
        self.assertIsNone(before_late.primary_provider_state)
        self.assertIsNone(before_late.late_provider_state)

        events_before_repeat = tuple(self.journal.events(unknown.attempt_id))
        for unresolved_state in (ProviderState.UNKNOWN, ProviderState.NOT_FOUND):
            with self.subTest(unresolved_state=unresolved_state.value):
                self.provider.set_observation(
                    unknown.attempt_id,
                    ProviderObservation(
                        provider_id=self.provider.provider_id,
                        provider_ref=f"fake:{unknown.attempt_id}",
                        state=unresolved_state,
                        detail_code="still_unknown",
                    ),
                )
                unchanged = self.adapter.reconcile(unknown.attempt_id)
                self.assertEqual(unchanged, unknown)
                self.assertEqual(
                    tuple(self.journal.events(unknown.attempt_id)),
                    events_before_repeat,
                )
                self.assertEqual(
                    self.adapter.issue_attempt_termination_observation(
                        unknown.attempt_id
                    ).digest,
                    before_late.digest,
                )

        self.provider.set_observation(
            unknown.attempt_id,
            ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{unknown.attempt_id}",
                state=ProviderState.SUCCEEDED,
                detail_code="fake_succeeded",
                exit_code=0,
            ),
        )
        after = self.adapter.reconcile(unknown.attempt_id)
        self.assertIs(after.state, AttemptState.UNKNOWN)
        after_late = self.adapter.issue_attempt_termination_observation(
            unknown.attempt_id
        )
        self.assertIs(after_late.attempt_state, AttemptState.UNKNOWN)
        self.assertIs(
            after_late.termination_class,
            AttemptTerminationClass.UNKNOWN_EFFECT,
        )
        self.assertIs(
            after_late.provider_effect_certainty,
            ProviderEffectCertainty.UNKNOWN,
        )
        self.assertIsNone(after_late.primary_provider_state)
        self.assertIs(after_late.late_provider_state, ProviderState.SUCCEEDED)
        self.assertGreater(
            after_late.late_observation_sequence,
            after_late.termination_event_sequence,
        )
        self.assertNotEqual(after_late.digest, before_late.digest)
        with self.assertRaises(AttemptBlockedError) as stale_error:
            self.adapter.verify_issued_attempt_termination_observation(before_late)
        self.assertEqual(
            stale_error.exception.code,
            "attempt_termination_observation_stale",
        )
        self.assertIs(
            self.adapter.verify_issued_attempt_termination_observation(after_late),
            after_late,
        )

    def test_pre_effect_termination_classes_are_distinct(self) -> None:
        cancelled = self.adapter.cancel(self.prepare().attempt_id)
        cancellation = self.adapter.issue_attempt_termination_observation(
            cancelled.attempt_id
        )
        self.assertIs(
            cancellation.termination_class,
            AttemptTerminationClass.CANCELLED_BEFORE_EFFECT,
        )
        self.assertIs(
            cancellation.provider_effect_certainty,
            ProviderEffectCertainty.NONE,
        )
        self.assertFalse(cancellation.cancellation_requested)
        self.assertIsNone(cancellation.primary_provider_state)

        rejecting_intent = self.make_intent(
            intent_id="intent.project-a.mission-a.work-unit-rejected",
            semantic_work_unit_id="work-unit-rejected",
            configuration_id="configuration-rejected",
        )
        prepared = self.adapter.prepare(
            rejecting_intent,
            fence_id=self.fence.fence_id,
        )
        self.backend.next_launch_error = "rejected"
        rejected = self.adapter.dispatch(prepared.attempt_id)
        rejection = self.adapter.issue_attempt_termination_observation(
            rejected.attempt_id
        )
        self.assertIs(rejection.attempt_state, AttemptState.FAILED)
        self.assertIs(
            rejection.termination_class,
            AttemptTerminationClass.PROVIDER_REJECTED_BEFORE_EFFECT,
        )
        self.assertIs(
            rejection.provider_effect_certainty,
            ProviderEffectCertainty.NONE,
        )
        self.assertFalse(rejection.cancellation_requested)
        self.assertIsNone(rejection.primary_provider_state)

    def test_requested_cancel_and_fenced_late_evidence_remain_distinct(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        cancelled = self.adapter.cancel(running.attempt_id)
        cancellation = self.adapter.issue_attempt_termination_observation(
            cancelled.attempt_id
        )
        self.assertIs(
            cancellation.termination_class,
            AttemptTerminationClass.PROVIDER_CANCELLED,
        )
        self.assertIs(
            cancellation.provider_effect_certainty,
            ProviderEffectCertainty.KNOWN,
        )
        self.assertTrue(cancellation.cancellation_requested)
        self.assertIs(
            cancellation.primary_provider_state,
            ProviderState.CANCELLED,
        )

        fenced_intent = self.make_intent(
            intent_id="intent.project-a.mission-a.work-unit-fenced",
            semantic_work_unit_id="work-unit-fenced",
            configuration_id="configuration-fenced",
        )
        fenced_running = self.adapter.dispatch(
            self.adapter.prepare(
                fenced_intent,
                fence_id=self.fence.fence_id,
            ).attempt_id
        )
        fenced = next(
            record
            for record in self.adapter.revoke_fence(self.fence.fence_id)
            if record.attempt_id == fenced_running.attempt_id
        )
        self.assertIs(fenced.state, AttemptState.FENCED)
        self.adapter.ingest_observation(
            fenced.attempt_id,
            ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{fenced.attempt_id}",
                state=ProviderState.SUCCEEDED,
                detail_code="fake_succeeded",
                exit_code=0,
            ),
        )
        fact = self.adapter.issue_attempt_termination_observation(
            fenced.attempt_id
        )
        self.assertIs(
            fact.termination_class,
            AttemptTerminationClass.FENCED_AFTER_EFFECT,
        )
        self.assertIs(
            fact.primary_provider_state,
            ProviderState.CANCELLED,
        )
        self.assertIs(fact.late_provider_state, ProviderState.SUCCEEDED)
        self.assertTrue(fact.cancellation_requested)

    def test_fake_hard_output_limit_rejects_terminal_observations(self) -> None:
        maximum = 4
        for provider_state in (
            ProviderState.SUCCEEDED,
            ProviderState.FAILED,
            ProviderState.CANCELLED,
        ):
            with self.subTest(provider_state=provider_state.value):
                suffix = provider_state.value
                intent = self.make_intent(
                    intent_id=f"intent.project-a.mission-a.work-unit-{suffix}",
                    semantic_work_unit_id=f"work-unit-{suffix}",
                    configuration_id=f"configuration-{suffix}",
                    resource_request=replace(
                        self.intent.resource_request,
                        max_output_bytes=maximum,
                    ),
                )
                running = self.adapter.dispatch(
                    self.adapter.prepare(
                        intent,
                        fence_id=self.fence.fence_id,
                    ).attempt_id
                )
                output = Path(self.adapter.output_directory(running)) / "oversize.bin"
                output.write_bytes(b"12345")
                observation = ProviderObservation(
                    provider_id=self.provider.provider_id,
                    provider_ref=f"fake:{running.attempt_id}",
                    state=provider_state,
                    detail_code=f"fake_{suffix}",
                    exit_code=0 if provider_state is ProviderState.SUCCEEDED else 1,
                    artifacts=(
                        OutputArtifact(
                            name="oversize",
                            path=str(output),
                            sha256=sha256_file(output),
                            size_bytes=output.stat().st_size,
                            media_type="application/octet-stream",
                            encoding=None,
                        ),
                    ),
                )

                with self.assertRaises(ProviderRejectedError) as raised:
                    self.provider.set_observation(running.attempt_id, observation)
                self.assertEqual(
                    raised.exception.code,
                    "fake_output_limit_exceeded",
                )
                self.assertEqual(
                    self.backend.max_output_bytes[running.attempt_id],
                    maximum,
                )
                self.assertIs(
                    self.backend.observations[running.attempt_id].state,
                    ProviderState.RUNNING,
                )
                self.assertIs(
                    self.journal.get_attempt(running.attempt_id).state,
                    AttemptState.RUNNING,
                )

    def test_fake_output_limit_backend_drift_fails_closed(self) -> None:
        maximum = 4
        intent = self.make_intent(
            intent_id="intent.project-a.mission-a.work-unit-backend-drift",
            semantic_work_unit_id="work-unit-backend-drift",
            configuration_id="configuration-backend-drift",
            resource_request=replace(
                self.intent.resource_request,
                max_output_bytes=maximum,
            ),
        )
        running = self.adapter.dispatch(
            self.adapter.prepare(
                intent,
                fence_id=self.fence.fence_id,
            ).attempt_id
        )
        events_before = tuple(self.journal.events(running.attempt_id))
        output = Path(self.adapter.output_directory(running)) / "oversize.bin"
        output.write_bytes(b"12345")
        self.backend.observations[running.attempt_id] = ProviderObservation(
            provider_id=self.provider.provider_id,
            provider_ref=f"fake:{running.attempt_id}",
            state=ProviderState.FAILED,
            detail_code="fake_failed",
            exit_code=1,
            artifacts=(
                OutputArtifact(
                    name="oversize",
                    path=str(output),
                    sha256=sha256_file(output),
                    size_bytes=output.stat().st_size,
                    media_type="application/octet-stream",
                    encoding=None,
                ),
            ),
        )

        unchanged = self.adapter.reconcile(running.attempt_id)
        self.assertIs(unchanged.state, AttemptState.RUNNING)
        self.assertEqual(
            tuple(self.journal.events(running.attempt_id)),
            events_before,
        )

        self.backend.max_output_bytes[running.attempt_id] = maximum + 1
        self.backend.observations[running.attempt_id] = ProviderObservation(
            provider_id=self.provider.provider_id,
            provider_ref=f"fake:{running.attempt_id}",
            state=ProviderState.CANCELLED,
            detail_code="fake_cancelled",
        )
        unchanged = self.adapter.reconcile(running.attempt_id)
        self.assertIs(unchanged.state, AttemptState.RUNNING)
        self.assertEqual(
            tuple(self.journal.events(running.attempt_id)),
            events_before,
        )

    def test_zero_byte_binary_attachment_is_staged_and_journaled_exactly(self) -> None:
        attachment = self.make_attachment(
            logical_name="evidence/empty.bin",
            source_name="empty.bin",
            body=b"",
            media_type="application/octet-stream",
            encoding=None,
        )
        intent = self.make_intent(source_attachments=(attachment,))
        prepared = self.adapter.prepare(intent, fence_id=self.fence.fence_id)
        self.assertEqual(prepared.intent.source_attachments, (attachment,))
        self.assertEqual(len(prepared.staged_attachments), 1)
        staged = prepared.staged_attachments[0]
        self.assertEqual(staged.byte_length, 0)
        self.assertIsNone(staged.encoding)
        self.assertEqual(Path(staged.staged_path).read_bytes(), b"")
        self.assertEqual(Path(attachment.source_path).read_bytes(), b"")
        self.assertFalse(
            self.adapter._paths_overlap(  # noqa: SLF001 - boundary proof
                Path(prepared.input_staging_root),
                Path(self.adapter.output_directory(prepared)),
            )
        )
        connection = self.journal.raw_connection_for_tests()
        row = connection.execute(
            "SELECT input_attachments_json, execution_policy_sha256, "
            "context_composition_policy_sha256, "
            "provider_input_capability_sha256 FROM attempts WHERE attempt_id = ?",
            (prepared.attempt_id,),
        ).fetchone()
        assert row is not None
        attachment_manifest = json.loads(row["input_attachments_json"])
        self.assertEqual(
            attachment_manifest["source_attachments"][0]["source_path"],
            attachment.source_path,
        )
        self.assertEqual(
            attachment_manifest["staged_attachments"][0]["staged_path"],
            staged.staged_path,
        )
        self.assertEqual(row["execution_policy_sha256"], intent.execution_policy_sha256)
        self.assertEqual(
            row["context_composition_policy_sha256"],
            intent.context_composition_policy_sha256,
        )
        self.assertEqual(
            row["provider_input_capability_sha256"],
            intent.provider_input_capability_sha256,
        )
        connection.close()

    def test_provider_receives_only_exact_staged_attachment_delivery(self) -> None:
        attachment = self.make_attachment()
        source_before = Path(attachment.source_path).read_bytes()
        intent = self.make_intent(source_attachments=(attachment,))
        prepared = self.adapter.prepare(intent, fence_id=self.fence.fence_id)
        requests = []
        self.backend.on_launch = requests.append
        running = self.adapter.dispatch(prepared.attempt_id)
        self.assertEqual(running.state, AttemptState.RUNNING)
        self.assertEqual(len(requests), 1)
        request = requests[0]
        self.assertEqual(
            request.execution_spec.input_staging_root,
            prepared.input_staging_root,
        )
        self.assertEqual(
            request.execution_spec.staged_attachments,
            prepared.staged_attachments,
        )
        self.assertNotIn(
            attachment.source_path,
            repr(request),
        )
        for forbidden in (
            intent.mission_id,
            intent.authorization_id,
            intent.source_commit,
            intent.source_digest,
        ):
            self.assertNotIn(forbidden, repr(request))
        self.assertEqual(Path(attachment.source_path).read_bytes(), source_before)

    def test_journal_binds_staging_layout_before_first_copy_effect(self) -> None:
        attachment = self.make_attachment()
        observed = []
        original = self.adapter._stage_one_input  # noqa: SLF001 - ordering proof

        def inspect(source, staged):
            connection = self.journal.raw_connection_for_tests()
            row = connection.execute(
                "SELECT input_attachments_json FROM attempts WHERE intent_id = ?",
                (self.intent.intent_id,),
            ).fetchone()
            connection.close()
            observed.append((row is not None, staged.staged_path))
            return original(source, staged)

        self.adapter._stage_one_input = inspect  # type: ignore[method-assign]  # noqa: SLF001
        prepared = self.adapter.prepare(
            self.make_intent(source_attachments=(attachment,)),
            fence_id=self.fence.fence_id,
        )
        self.assertEqual(
            observed,
            [(True, prepared.staged_attachments[0].staged_path)],
        )

    def test_source_symlink_is_rejected_before_provider_launch(self) -> None:
        target = self.root / "source-target.bin"
        target.write_bytes(b"source target")
        link = self.root / "source-link.bin"
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlink creation unavailable: {exc}")
        attachment = SourceAttachment(
            logical_name="evidence/source.bin",
            source_path=str(link),
            sha256=sha256_file(target),
            byte_length=target.stat().st_size,
            media_type="application/octet-stream",
            encoding=None,
        )
        with self.assertRaises(ContractError) as raised:
            self.adapter.prepare(
                self.make_intent(source_attachments=(attachment,)),
                fence_id=self.fence.fence_id,
            )
        self.assertEqual(raised.exception.code, "input_source_link_unsupported")
        self.assertEqual(self.backend.launch_calls, 0)

    def test_logical_names_reject_escape_and_windows_casefold_collisions(self) -> None:
        with self.assertRaises(ContractError) as escape:
            self.make_attachment(logical_name="../escape.bin")
        self.assertEqual(escape.exception.code, "invalid_attachment_logical_name")

        upper = self.make_attachment(
            logical_name="Evidence/Result.txt",
            source_name="upper.txt",
        )
        lower = self.make_attachment(
            logical_name="evidence/result.txt",
            source_name="lower.txt",
        )
        if os.name == "nt":
            with self.assertRaises(ContractError) as collision:
                self.make_intent(source_attachments=(upper, lower))
            self.assertEqual(
                collision.exception.code,
                "source_attachment_name_collision",
            )

    def test_staging_symlink_is_rejected_before_provider_launch(self) -> None:
        attachment = self.make_attachment()
        prepared = self.adapter.prepare(
            self.make_intent(source_attachments=(attachment,)),
            fence_id=self.fence.fence_id,
        )
        staged_path = Path(prepared.staged_attachments[0].staged_path)
        staged_path.unlink()
        try:
            os.symlink(Path(attachment.source_path), staged_path)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlink creation unavailable: {exc}")
        with self.assertRaises(ContractError) as raised:
            self.adapter.dispatch(prepared.attempt_id)
        self.assertEqual(raised.exception.code, "input_staged_link_unsupported")
        self.assertEqual(self.backend.launch_calls, 0)

    def test_source_mutation_after_prepare_blocks_launch(self) -> None:
        attachment = self.make_attachment(body=b"original")
        prepared = self.adapter.prepare(
            self.make_intent(source_attachments=(attachment,)),
            fence_id=self.fence.fence_id,
        )
        Path(attachment.source_path).write_bytes(b"changed!")
        with self.assertRaises(ContractError) as raised:
            self.adapter.dispatch(prepared.attempt_id)
        self.assertEqual(raised.exception.code, "input_source_digest_mismatch")
        self.assertEqual(self.backend.launch_calls, 0)

    def test_staged_copy_mutation_after_prepare_blocks_launch(self) -> None:
        attachment = self.make_attachment(body=b"original")
        prepared = self.adapter.prepare(
            self.make_intent(source_attachments=(attachment,)),
            fence_id=self.fence.fence_id,
        )
        Path(prepared.staged_attachments[0].staged_path).write_bytes(b"changed!")
        with self.assertRaises(ContractError) as raised:
            self.adapter.dispatch(prepared.attempt_id)
        self.assertEqual(raised.exception.code, "input_staged_digest_mismatch")
        self.assertEqual(Path(attachment.source_path).read_bytes(), b"original")
        self.assertEqual(self.backend.launch_calls, 0)

    def test_source_mutation_after_launch_request_blocks_provider_call(self) -> None:
        attachment = self.make_attachment(body=b"original")
        prepared = self.adapter.prepare(
            self.make_intent(source_attachments=(attachment,)),
            fence_id=self.fence.fence_id,
        )

        def mutate(point, _record) -> None:
            if point == "after_launch_persisted_before_provider":
                Path(attachment.source_path).write_bytes(b"changed!")

        guarded = ResearchAttemptAdapter(
            self.journal,
            [self.provider],
            source_verifier=self.source_verifier,
            failure_injector=mutate,
        )
        with self.assertRaises(ContractError) as raised:
            guarded.dispatch(prepared.attempt_id)
        self.assertEqual(raised.exception.code, "input_source_digest_mismatch")
        self.assertEqual(self.backend.launch_calls, 0)
        self.assertEqual(
            self.journal.get_attempt(prepared.attempt_id).state,
            AttemptState.LAUNCH_REQUESTED,
        )

    def test_stage_mutation_after_launch_request_blocks_provider_call(self) -> None:
        attachment = self.make_attachment(body=b"original")
        prepared = self.adapter.prepare(
            self.make_intent(source_attachments=(attachment,)),
            fence_id=self.fence.fence_id,
        )
        staged_path = Path(prepared.staged_attachments[0].staged_path)

        def mutate(point, _record) -> None:
            if point == "after_launch_persisted_before_provider":
                staged_path.write_bytes(b"changed!")

        guarded = ResearchAttemptAdapter(
            self.journal,
            [self.provider],
            source_verifier=self.source_verifier,
            failure_injector=mutate,
        )
        with self.assertRaises(ContractError) as raised:
            guarded.dispatch(prepared.attempt_id)
        self.assertEqual(raised.exception.code, "input_staged_digest_mismatch")
        self.assertEqual(Path(attachment.source_path).read_bytes(), b"original")
        self.assertEqual(self.backend.launch_calls, 0)
        self.assertEqual(
            self.journal.get_attempt(prepared.attempt_id).state,
            AttemptState.LAUNCH_REQUESTED,
        )

    def test_post_launch_staged_mutation_is_not_repaired_or_made_authoritative(self) -> None:
        attachment = self.make_attachment(body=b"original")
        intent = self.make_intent(source_attachments=(attachment,))
        prepared = self.adapter.prepare(intent, fence_id=self.fence.fence_id)
        running = self.adapter.dispatch(prepared.attempt_id)
        staged_path = Path(running.staged_attachments[0].staged_path)
        staged_path.write_bytes(b"provider-mutated")
        replay = self.adapter.prepare(intent, fence_id=self.fence.fence_id)
        self.assertEqual(replay.state, AttemptState.RUNNING)
        self.assertEqual(staged_path.read_bytes(), b"provider-mutated")
        self.assertEqual(Path(attachment.source_path).read_bytes(), b"original")
        self.assertEqual(self.backend.launch_calls, 1)

    def test_staged_copy_cannot_alias_source_identity(self) -> None:
        attachment = self.make_attachment()
        prepared = self.adapter.prepare(
            self.make_intent(source_attachments=(attachment,)),
            fence_id=self.fence.fence_id,
        )
        staged_path = Path(prepared.staged_attachments[0].staged_path)
        staged_path.unlink()
        try:
            os.link(Path(attachment.source_path), staged_path)
        except OSError as exc:
            self.skipTest(f"hardlink creation unavailable: {exc}")
        with self.assertRaises(ContractError) as raised:
            self.adapter.dispatch(prepared.attempt_id)
        self.assertIn(
            raised.exception.code,
            {"input_source_identity_conflict", "input_staged_identity_conflict"},
        )
        self.assertEqual(self.backend.launch_calls, 0)

    def test_stage_replay_reopen_and_collision_are_fail_closed(self) -> None:
        attachment = self.make_attachment()
        intent = self.make_intent(source_attachments=(attachment,))
        first = self.adapter.prepare(intent, fence_id=self.fence.fence_id)
        second = self.adapter.prepare(intent, fence_id=self.fence.fence_id)
        self.assertEqual(first.input_staging_root, second.input_staging_root)
        self.assertEqual(first.staged_attachments, second.staged_attachments)

        reopened_journal = AttemptJournal(self.journal_path)
        reopened_adapter = ResearchAttemptAdapter(
            reopened_journal,
            [self.provider],
            source_verifier=self.source_verifier,
        )
        reopened = reopened_journal.get_attempt(first.attempt_id)
        self.assertEqual(reopened.input_staging_root, first.input_staging_root)
        self.assertEqual(reopened.staged_attachments, first.staged_attachments)
        self.assertEqual(reopened_adapter.recover(), [])
        self.assertEqual(self.backend.launch_calls, 0)

        extra = Path(first.input_staging_root) / "unexpected.bin"
        extra.write_bytes(b"collision")
        with self.assertRaises(ContractError) as raised:
            reopened_adapter.prepare(intent, fence_id=self.fence.fence_id)
        self.assertEqual(raised.exception.code, "input_stage_layout_collision")
        self.assertEqual(Path(attachment.source_path).read_bytes(), b"exact attachment\n")

    def test_output_and_input_staging_roots_cannot_overlap(self) -> None:
        intent = self.make_intent(output_root=self.adapter.input_stage_store_root)
        with self.assertRaises(ContractError) as raised:
            self.adapter.prepare(intent, fence_id=self.fence.fence_id)
        self.assertEqual(raised.exception.code, "input_stage_boundary_overlap")
        self.assertEqual(self.backend.launch_calls, 0)

    def test_capability_digest_mismatch_blocks_before_journal_or_staging(self) -> None:
        with self.assertRaises(AttemptBlockedError) as raised:
            self.adapter.prepare(
                self.make_intent(provider_input_capability_sha256=_digest("0")),
                fence_id=self.fence.fence_id,
            )
        self.assertEqual(raised.exception.code, "provider_input_capability_changed")
        connection = self.journal.raw_connection_for_tests()
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)
        connection.close()

    def test_public_prompt_assessment_uses_immutable_bytes_before_cas(self) -> None:
        packet = b'{"context":"complete"}\n'
        assessment = self.adapter.assess_prompt_bytes(
            self.provider.provider_id,
            self.provider_input_capability.provider_profile,
            self.provider_input_capability.model_profile,
            sha256_bytes(packet),
            packet,
        )
        self.assertTrue(assessment.fits)
        assessment.verify_issued()
        self.assertEqual(assessment.prompt_byte_length, len(packet))
        self.assertEqual(assessment.measured_units, len(packet))

        oversized = b"x" * (self.provider_input_capability.max_prompt_bytes + 1)
        too_large = self.adapter.assess_prompt_bytes(
            self.provider.provider_id,
            self.provider_input_capability.provider_profile,
            self.provider_input_capability.model_profile,
            sha256_bytes(oversized),
            oversized,
        )
        self.assertFalse(too_large.fits)
        with self.assertRaises(AttemptBlockedError) as mismatch:
            self.adapter.assess_prompt_bytes(
                self.provider.provider_id,
                self.provider_input_capability.provider_profile,
                self.provider_input_capability.model_profile,
                _digest("0"),
                packet,
            )
        self.assertEqual(mismatch.exception.code, "prompt_digest_mismatch")
        connection = self.journal.raw_connection_for_tests()
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)
        connection.close()

    def test_structural_prompt_assessment_cannot_forge_issuer_authority(self) -> None:
        packet = b'{"context":"complete"}\n'
        issued = self.adapter.assess_prompt_bytes(
            self.provider.provider_id,
            self.provider_input_capability.provider_profile,
            self.provider_input_capability.model_profile,
            sha256_bytes(packet),
            packet,
        )
        issued.verify_issued()
        raw = PromptInputAssessment(**issued.as_dict())
        with self.assertRaises(ContractError) as unissued:
            raw.verify_issued()
        self.assertEqual(
            unissued.exception.code,
            "prompt_input_assessment_not_issued",
        )
        forged = replace(issued, fits=False)
        with self.assertRaises(ContractError) as altered:
            forged.verify_issued()
        self.assertEqual(
            altered.exception.code,
            "prompt_input_assessment_not_issued",
        )
        self.adapter.verify_issued_prompt_assessment(
            issued,
            prompt_digest=sha256_bytes(packet),
            prompt_bytes=packet,
        )
        with self.assertRaises(AttemptBlockedError) as rejected:
            self.adapter.verify_issued_prompt_assessment(
                raw,
                prompt_digest=sha256_bytes(packet),
                prompt_bytes=packet,
            )
        self.assertEqual(
            rejected.exception.code,
            "prompt_input_assessment_not_issued",
        )
        connection = self.journal.raw_connection_for_tests()
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)
        connection.close()

    def test_forged_oversized_fit_has_zero_attempt_or_provider_effect(self) -> None:
        oversized = b"x" * (self.provider_input_capability.max_prompt_bytes + 1)
        issued = self.adapter.assess_prompt_bytes(
            self.provider.provider_id,
            self.provider_input_capability.provider_profile,
            self.provider_input_capability.model_profile,
            sha256_bytes(oversized),
            oversized,
        )
        self.assertFalse(issued.fits)
        assessment_calls = self.backend.assessment_calls
        forged = replace(issued, fits=True)
        with self.assertRaises(AttemptBlockedError) as rejected:
            self.adapter.verify_issued_prompt_assessment(
                forged,
                prompt_digest=sha256_bytes(oversized),
                prompt_bytes=oversized,
            )
        self.assertEqual(
            rejected.exception.code,
            "prompt_input_assessment_not_issued",
        )
        self.assertEqual(self.backend.assessment_calls, assessment_calls)
        self.assertEqual(self.backend.launch_calls, 0)
        self.assertFalse(self.output.exists())
        connection = self.journal.raw_connection_for_tests()
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)
        connection.close()

    def test_prompt_assessment_is_reissued_at_every_pre_effect_gate(self) -> None:
        prepared = self.prepare()
        self.assertEqual(self.backend.assessment_calls, 1)
        running = self.adapter.dispatch(prepared.attempt_id)
        self.assertEqual(running.state, AttemptState.RUNNING)
        # Prepare, first dispatch gate, post-launch-request gate, and provider.
        self.assertEqual(self.backend.assessment_calls, 4)
        self.assertEqual(self.backend.launch_calls, 1)

    def test_prompt_mutation_after_prepare_blocks_before_launch_request(self) -> None:
        prepared = self.prepare()
        self.prompt.write_bytes(b"mutated prompt\n")
        with self.assertRaises(AttemptBlockedError) as raised:
            self.adapter.dispatch(prepared.attempt_id)
        self.assertEqual(raised.exception.code, "prompt_digest_mismatch")
        self.assertEqual(self.backend.launch_calls, 0)
        self.assertEqual(
            self.journal.get_attempt(prepared.attempt_id).state,
            AttemptState.PREPARED,
        )

    def test_prompt_mutation_after_launch_request_blocks_provider_call(self) -> None:
        prepared = self.prepare()

        def mutate(point, _record) -> None:
            if point == "after_launch_persisted_before_provider":
                self.prompt.write_bytes(b"mutated prompt\n")

        guarded = ResearchAttemptAdapter(
            self.journal,
            [self.provider],
            source_verifier=self.source_verifier,
            failure_injector=mutate,
        )
        with self.assertRaises(AttemptBlockedError) as raised:
            guarded.dispatch(prepared.attempt_id)
        self.assertEqual(raised.exception.code, "prompt_digest_mismatch")
        self.assertEqual(self.backend.launch_calls, 0)
        self.assertEqual(
            self.journal.get_attempt(prepared.attempt_id).state,
            AttemptState.LAUNCH_REQUESTED,
        )

    def test_prompt_assessment_change_after_launch_request_fails_closed(self) -> None:
        prepared = self.prepare()

        def corrupt_third(assessment):
            if self.backend.assessment_calls == 3:
                return replace(
                    assessment,
                    measured_units=assessment.measured_units + 1,
                )
            return assessment

        self.backend.on_assess = corrupt_third
        with self.assertRaises(AttemptBlockedError) as raised:
            self.adapter.dispatch(prepared.attempt_id)
        self.assertEqual(
            raised.exception.code,
            "provider_prompt_assessment_mismatch",
        )
        self.assertEqual(self.backend.launch_calls, 0)
        self.assertEqual(
            self.journal.get_attempt(prepared.attempt_id).state,
            AttemptState.LAUNCH_REQUESTED,
        )

    def test_prompt_measurement_unavailable_blocks_before_persistence(self) -> None:
        self.prompt.write_bytes(b"\xff")
        intent = self.make_intent(prompt_digest=sha256_file(self.prompt))
        with self.assertRaises(ContractError) as raised:
            self.adapter.prepare(intent, fence_id=self.fence.fence_id)
        self.assertEqual(raised.exception.code, "prompt_measurement_unavailable")
        self.assertEqual(self.backend.launch_calls, 0)
        connection = self.journal.raw_connection_for_tests()
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)
        connection.close()

    def test_hard_prompt_unit_cap_blocks_below_byte_cap(self) -> None:
        narrow = replace(self.provider_input_capability, max_prompt_units=1)
        backend = FakeProviderBackend()
        provider = FakeAttemptProvider(backend, input_capability=narrow)
        adapter = ResearchAttemptAdapter(
            self.journal,
            [provider],
            source_verifier=self.source_verifier,
        )
        intent = self.make_intent(
            provider_input_capability_sha256=narrow.digest,
        )
        with self.assertRaises(AttemptBlockedError) as raised:
            adapter.prepare(intent, fence_id=self.fence.fence_id)
        self.assertEqual(raised.exception.code, "provider_prompt_limit_exceeded")
        self.assertEqual(backend.launch_calls, 0)
        connection = self.journal.raw_connection_for_tests()
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)
        connection.close()

    def test_prompt_byte_cap_blocks_before_provider_assessment_or_persistence(self) -> None:
        narrow = replace(
            self.provider_input_capability,
            max_prompt_bytes=4,
            max_prompt_units=4,
        )
        backend = FakeProviderBackend()
        provider = FakeAttemptProvider(backend, input_capability=narrow)
        adapter = ResearchAttemptAdapter(
            self.journal,
            [provider],
            source_verifier=self.source_verifier,
        )
        intent = self.make_intent(
            provider_input_capability_sha256=narrow.digest,
        )
        with self.assertRaises(AttemptBlockedError) as raised:
            adapter.prepare(intent, fence_id=self.fence.fence_id)
        self.assertEqual(raised.exception.code, "provider_prompt_limit_exceeded")
        self.assertEqual(backend.assessment_calls, 0)
        self.assertEqual(backend.launch_calls, 0)
        connection = self.journal.raw_connection_for_tests()
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)
        connection.close()

    def test_launch_is_persisted_before_provider_call(self) -> None:
        prepared = self.prepare()
        observed_states: list[AttemptState] = []

        def inspect(_request) -> None:
            observed_states.append(self.journal.get_attempt(prepared.attempt_id).state)

        self.backend.on_launch = inspect
        running = self.adapter.dispatch(prepared.attempt_id)
        self.assertEqual(observed_states, [AttemptState.LAUNCH_REQUESTED])
        self.assertEqual(running.state, AttemptState.RUNNING)
        self.assertEqual(self.backend.launch_calls, 1)
        again = self.adapter.dispatch(prepared.attempt_id)
        self.assertEqual(again.state, AttemptState.RUNNING)
        self.assertEqual(self.backend.launch_calls, 1)

    def test_source_is_reverified_after_launch_event_before_provider_effect(self) -> None:
        prepared = self.prepare()
        observations = []
        journal = self.journal
        backend = self.backend

        class InspectingVerifier:
            def verify(self, intent):
                observations.append(
                    (
                        journal.get_attempt(prepared.attempt_id).state,
                        [
                            event.event_type
                            for event in journal.events(prepared.attempt_id)
                        ],
                        backend.launch_calls,
                    )
                )
                return SourceVerification(
                    verifier_id="inspecting_verifier",
                    source_commit=intent.source_commit,
                    source_digest=intent.source_digest,
                )

        adapter = ResearchAttemptAdapter(
            self.journal,
            [self.provider],
            source_verifier=InspectingVerifier(),
        )
        running = adapter.dispatch(prepared.attempt_id)
        self.assertEqual(
            observations,
            [
                (AttemptState.PREPARED, ["prepared", "inputs_staged"], 0),
                (
                    AttemptState.LAUNCH_REQUESTED,
                    [
                        "prepared",
                        "inputs_staged",
                        "source_verified",
                        "resource_enforcement_checked",
                        "launch_requested",
                    ],
                    0,
                ),
            ],
        )
        self.assertEqual(running.state, AttemptState.RUNNING)
        self.assertEqual(
            [event.event_type for event in self.journal.events(prepared.attempt_id)],
            [
                "prepared",
                "inputs_staged",
                "source_verified",
                "resource_enforcement_checked",
                "launch_requested",
                "provider_observation",
            ],
        )

    def test_source_verifier_rejection_is_typed_and_has_no_launch_effect(self) -> None:
        prepared = self.prepare()
        adapter = ResearchAttemptAdapter(
            self.journal,
            [self.provider],
            source_verifier=FakeSourceVerifier(reject=True),
        )
        with self.assertRaises(SourceVerificationError) as raised:
            adapter.dispatch(prepared.attempt_id)
        self.assertEqual(raised.exception.code, "source_verification_rejected")
        self.assertEqual(self.backend.launch_calls, 0)
        self.assertEqual(
            self.journal.get_attempt(prepared.attempt_id).state, AttemptState.PREPARED
        )
        self.assertEqual(
            [event.event_type for event in self.journal.events(prepared.attempt_id)],
            ["prepared", "inputs_staged"],
        )

    def test_mismatched_source_verification_blocks_before_launch(self) -> None:
        prepared = self.prepare()

        class MismatchedVerifier:
            def verify(self, intent):
                return SourceVerification(
                    verifier_id="mismatched_verifier",
                    source_commit="a" * 40,
                    source_digest=intent.source_digest,
                )

        adapter = ResearchAttemptAdapter(
            self.journal,
            [self.provider],
            source_verifier=MismatchedVerifier(),
        )
        with self.assertRaises(AttemptBlockedError) as raised:
            adapter.dispatch(prepared.attempt_id)
        self.assertEqual(raised.exception.code, "source_verification_mismatch")
        self.assertEqual(self.backend.launch_calls, 0)
        self.assertEqual(
            [event.event_type for event in self.journal.events(prepared.attempt_id)],
            ["prepared", "inputs_staged"],
        )

    def test_operational_profiles_and_resources_are_bound_and_round_trip(self) -> None:
        prepared = self.prepare()
        self.assertEqual(prepared.intent.provider_profile, "fake-provider.v1")
        self.assertEqual(prepared.intent.model_profile, "fake-model.v1")
        self.assertEqual(prepared.intent.resource_request.vcpu, 1)
        self.assertEqual(prepared.intent.resource_request.memory_mb, 512)
        changed = self.make_intent(
            resource_request=ResourceRequest(
                vcpu=2,
                memory_mb=1024,
                disk_mb=2048,
                timeout_seconds=90,
                max_output_bytes=2 * 1024 * 1024,
            ),
        )
        self.assertNotEqual(changed.binding_digest, prepared.intent.binding_digest)
        with self.assertRaises(JournalConflictError):
            self.adapter.prepare(changed, fence_id=self.fence.fence_id)

    def test_generic_identity_fields_are_required_and_bound(self) -> None:
        identity_fields = (
            "project_id",
            "mission_id",
            "branch_id",
            "strategy_id",
            "session_id",
            "context_id",
            "semantic_work_unit_id",
            "configuration_id",
            "coordination_id",
            "authorization_id",
        )
        digest_fields = tuple(field.replace("_id", "_digest") for field in identity_fields)
        for field in identity_fields:
            with self.subTest(field=field), self.assertRaises(ContractError):
                self.make_intent(**{field: ""})
        for field in digest_fields:
            with self.subTest(field=field), self.assertRaises(ContractError):
                self.make_intent(**{field: "not-a-digest"})

        prepared = self.prepare()
        self.assertEqual(prepared.intent.project_id, "project-a")
        self.assertEqual(prepared.intent.mission_id, "mission-a")
        self.assertEqual(prepared.intent.semantic_work_unit_id, "work-unit-a")
        self.assertEqual(
            prepared.intent.binding_payload()["schema"],
            "wc.research_attempt_intent_binding.v5",
        )

    def test_mission_support_ownership_is_nullable_and_round_trips(self) -> None:
        intent = self.make_intent(
            intent_id="intent.project-a.mission-a.support-a",
            branch_id=None,
            branch_digest=None,
            strategy_id=None,
            strategy_digest=None,
            session_id="session-support-a",
            semantic_work_unit_id="support-a",
        )
        prepared = self.adapter.prepare(intent, fence_id=self.fence.fence_id)
        reopened = AttemptJournal(self.journal_path).get_attempt(prepared.attempt_id)
        self.assertIsNotNone(reopened)
        assert reopened is not None
        self.assertIsNone(reopened.intent.branch_id)
        self.assertIsNone(reopened.intent.branch_digest)
        self.assertIsNone(reopened.intent.strategy_id)
        self.assertIsNone(reopened.intent.strategy_digest)
        self.assertEqual(
            reopened.intent.binding_payload()["schema"],
            "wc.research_attempt_intent_binding.v5",
        )

    def test_attempt_ownership_rejects_partial_identity_or_digest_pairs(self) -> None:
        for field in (
            "branch_id",
            "branch_digest",
            "strategy_id",
            "strategy_digest",
        ):
            with self.subTest(field=field), self.assertRaises(ContractError) as raised:
                self.make_intent(**{field: None})
            self.assertEqual(raised.exception.code, "invalid_attempt_ownership")

    def test_hard_policy_rejects_codex_nonhard_enforcement_before_launch(self) -> None:
        launch_calls = []

        def forbidden_popen(*args, **kwargs):
            launch_calls.append((args, kwargs))
            raise AssertionError("an unmet execution policy must not launch Codex")

        provider = CodexExecProvider(popen_factory=forbidden_popen)
        adapter = ResearchAttemptAdapter(
            self.journal,
            [provider],
            source_verifier=self.source_verifier,
        )
        fence = self.make_fence(fence_id="fence-codex", provider_id="codex_exec")
        adapter.install_fence(fence)
        intent = self.make_intent(
            intent_id="intent.project-a.mission-a.work-unit-codex",
            semantic_work_unit_id="work-unit-codex",
            provider_id="codex_exec",
            provider_profile="codex-provider.v1",
            model_profile="gpt-5.6-sol",
            reasoning_effort="ultra",
            provider_input_capability_sha256=provider.input_capability(
                "codex-provider.v1",
                "gpt-5.6-sol",
            ).digest,
        )
        prepared = adapter.prepare(intent, fence_id=fence.fence_id)
        with self.assertRaises(AttemptBlockedError) as raised:
            adapter.dispatch(prepared.attempt_id)
        self.assertEqual(raised.exception.code, "execution_policy_requirements_unmet")
        self.assertIn("resource", str(raised.exception))
        self.assertIn("tool", str(raised.exception))
        self.assertIn("network", str(raised.exception))
        self.assertEqual(launch_calls, [])
        self.assertEqual(
            self.journal.get_attempt(prepared.attempt_id).state, AttemptState.PREPARED
        )

    def test_codex_reasoning_effort_mismatch_blocks_before_journal_or_launch(self) -> None:
        launch_calls = []

        def forbidden_popen(*args, **kwargs):
            launch_calls.append((args, kwargs))
            raise AssertionError("a cognitive policy mismatch must not launch Codex")

        provider = CodexExecProvider(popen_factory=forbidden_popen)
        adapter = ResearchAttemptAdapter(
            self.journal,
            [provider],
            source_verifier=self.source_verifier,
        )
        fence = self.make_fence(
            fence_id="fence-codex-effort",
            provider_id="codex_exec",
        )
        adapter.install_fence(fence)
        capability = provider.input_capability("codex-provider.v1", "gpt-5.6-sol")
        intent = self.make_intent(
            intent_id="intent.project-a.mission-a.work-unit-codex-effort",
            semantic_work_unit_id="work-unit-codex-effort",
            provider_id="codex_exec",
            provider_profile="codex-provider.v1",
            model_profile="gpt-5.6-sol",
            reasoning_effort="high",
            provider_input_capability_sha256=capability.digest,
        )
        with self.assertRaises(AttemptBlockedError) as raised:
            adapter.prepare(intent, fence_id=fence.fence_id)
        self.assertEqual(
            raised.exception.code,
            "provider_cognitive_policy_mismatch",
        )
        connection = self.journal.raw_connection_for_tests()
        self.assertEqual(
            connection.execute(
                "SELECT COUNT(*) FROM attempts WHERE intent_id = ?",
                (intent.intent_id,),
            ).fetchone()[0],
            0,
        )
        connection.close()
        self.assertEqual(launch_calls, [])

    def test_fake_provider_satisfies_hard_allowlisted_policy(self) -> None:
        intent = self.make_intent(
            intent_id="intent.project-a.mission-a.work-unit-allowlisted",
            semantic_work_unit_id="work-unit-allowlisted",
            allowed_tools=("python", "read_fixture"),
            network_policy=NetworkPolicy.ALLOWLISTED,
            network_allowlist=("sources.example.invalid:443",),
        )
        prepared = self.adapter.prepare(intent, fence_id=self.fence.fence_id)
        running = self.adapter.dispatch(prepared.attempt_id)
        self.assertEqual(running.state, AttemptState.RUNNING)
        self.assertEqual(running.intent.network_policy, NetworkPolicy.ALLOWLISTED)
        self.assertEqual(
            running.intent.network_allowlist,
            ("sources.example.invalid:443",),
        )

    def test_explicit_permissive_minimum_allows_unsupported_resource_report(self) -> None:
        self.backend.hard_resource_enforcement = False
        intent = self.make_intent(
            execution_policy_requirements=ExecutionPolicyRequirements(
                resource_minimum=EnforcementLevel.UNSUPPORTED,
                tool_minimum=EnforcementLevel.HARD,
                network_minimum=EnforcementLevel.HARD,
                sandbox_minimum=EnforcementLevel.HARD,
            )
        )
        prepared = self.adapter.prepare(intent, fence_id=self.fence.fence_id)
        running = self.adapter.dispatch(prepared.attempt_id)
        self.assertEqual(running.state, AttemptState.RUNNING)
        self.assertEqual(self.backend.launch_calls, 1)

    def test_each_execution_policy_minimum_fails_closed_before_launch(self) -> None:
        for category in ("resource", "tool", "network", "sandbox"):
            with self.subTest(category=category):
                self.backend.hard_resource_enforcement = True
                self.backend.hard_execution_policy_enforcement = True
                self.backend.sandbox_enforced = True
                if category == "resource":
                    self.backend.hard_resource_enforcement = False
                elif category in {"tool", "network"}:
                    self.backend.hard_execution_policy_enforcement = False
                else:
                    self.backend.sandbox_enforced = False
                minima = {
                    "resource_minimum": EnforcementLevel.UNSUPPORTED,
                    "tool_minimum": EnforcementLevel.UNSUPPORTED,
                    "network_minimum": EnforcementLevel.UNSUPPORTED,
                    "sandbox_minimum": EnforcementLevel.UNSUPPORTED,
                }
                minima[f"{category}_minimum"] = EnforcementLevel.HARD
                intent = self.make_intent(
                    intent_id=f"intent.project-a.mission-a.work-unit-{category}",
                    semantic_work_unit_id=f"work-unit-{category}",
                    execution_policy_requirements=ExecutionPolicyRequirements(**minima),
                )
                prepared = self.adapter.prepare(intent, fence_id=self.fence.fence_id)
                with self.assertRaises(AttemptBlockedError) as raised:
                    self.adapter.dispatch(prepared.attempt_id)
                self.assertEqual(
                    raised.exception.code,
                    "execution_policy_requirements_unmet",
                )
                self.assertIn(category, str(raised.exception))

        self.assertEqual(self.backend.launch_calls, 0)

    def test_crash_before_provider_call_recovers_unknown_without_launch(self) -> None:
        prepared = self.prepare()

        def crash(point, _record) -> None:
            if point == "after_launch_persisted_before_provider":
                raise InjectedCrash()

        crashing = ResearchAttemptAdapter(
            self.journal,
            [self.provider],
            source_verifier=self.source_verifier,
            failure_injector=crash,
        )
        with self.assertRaises(InjectedCrash):
            crashing.dispatch(prepared.attempt_id)
        self.assertEqual(
            self.journal.get_attempt(prepared.attempt_id).state,
            AttemptState.LAUNCH_REQUESTED,
        )
        restarted = ResearchAttemptAdapter(
            self.journal,
            [self.provider],
            source_verifier=self.source_verifier,
        )
        recovered = restarted.recover()
        self.assertEqual(recovered[0].state, AttemptState.UNKNOWN)
        self.assertEqual(self.backend.launch_calls, 0)
        self.assertEqual(self.backend.reconcile_calls, 1)
        with self.assertRaises(AttemptBlockedError):
            restarted.retry(prepared.attempt_id)

    def test_crash_after_provider_launch_reconciles_without_duplicate_launch(
        self,
    ) -> None:
        prepared = self.prepare()

        def crash(point, _record) -> None:
            if point == "after_provider_launch_before_result_persisted":
                raise InjectedCrash()

        crashing = ResearchAttemptAdapter(
            self.journal,
            [self.provider],
            source_verifier=self.source_verifier,
            failure_injector=crash,
        )
        with self.assertRaises(InjectedCrash):
            crashing.dispatch(prepared.attempt_id)
        self.assertEqual(self.backend.launch_calls, 1)
        restarted = ResearchAttemptAdapter(
            self.journal,
            [self.provider],
            source_verifier=self.source_verifier,
        )
        recovered = restarted.recover()
        self.assertEqual(recovered[0].state, AttemptState.RUNNING)
        self.assertEqual(self.backend.launch_calls, 1)

    def test_restart_leaves_prepared_attempt_unlaunched_and_unqueried(self) -> None:
        prepared = self.prepare()
        restarted = ResearchAttemptAdapter(
            self.journal,
            [self.provider],
            source_verifier=self.source_verifier,
        )
        self.assertEqual(restarted.recover(), [])
        self.assertEqual(
            self.journal.get_attempt(prepared.attempt_id).state, AttemptState.PREPARED
        )
        self.assertEqual(self.backend.launch_calls, 0)
        self.assertEqual(self.backend.reconcile_calls, 0)

    def test_ambiguous_launch_is_unknown_and_blocks_retry(self) -> None:
        prepared = self.prepare()
        self.backend.next_launch_error = "unknown"
        unknown = self.adapter.dispatch(prepared.attempt_id)
        self.assertEqual(unknown.state, AttemptState.UNKNOWN)
        with self.assertRaises(AttemptBlockedError) as raised:
            self.adapter.retry(unknown.attempt_id)
        self.assertEqual(raised.exception.code, "retry_not_permitted")

    def test_cancel_is_persisted_and_ambiguous_cancel_is_unknown(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        self.backend.next_cancel_error = "unknown"
        unknown = self.adapter.cancel(running.attempt_id)
        self.assertEqual(unknown.state, AttemptState.UNKNOWN)
        event_types = [
            event.event_type for event in self.journal.events(running.attempt_id)
        ]
        self.assertIn("cancel_requested", event_types)
        self.assertIn("cancel_unknown", event_types)

    def test_crash_after_provider_cancel_is_reconciled_without_second_cancel(
        self,
    ) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)

        def crash(point, _record) -> None:
            if point == "after_provider_cancel_before_result_persisted":
                raise InjectedCrash()

        crashing = ResearchAttemptAdapter(
            self.journal,
            [self.provider],
            source_verifier=self.source_verifier,
            failure_injector=crash,
        )
        with self.assertRaises(InjectedCrash):
            crashing.cancel(running.attempt_id)
        self.assertEqual(self.backend.cancel_calls, 1)
        restarted = ResearchAttemptAdapter(
            self.journal,
            [self.provider],
            source_verifier=self.source_verifier,
        )
        record = restarted.recover()[0]
        self.assertEqual(record.state, AttemptState.CANCELLED)
        self.assertEqual(self.backend.cancel_calls, 1)

    def test_late_result_after_unknown_is_evidence_only(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        self.backend.next_cancel_error = "unknown"
        unknown = self.adapter.cancel(running.attempt_id)
        attempt_output = Path(self.adapter.output_directory(unknown))
        attempt_output.mkdir(parents=True, exist_ok=True)
        artifact_path = attempt_output / "result.txt"
        artifact_path.write_text("result-body\n", encoding="utf-8")
        self.provider.set_observation(
            unknown.attempt_id,
            ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{unknown.attempt_id}",
                state=ProviderState.SUCCEEDED,
                detail_code="fake_succeeded",
                exit_code=0,
                artifacts=(
                    OutputArtifact(
                        name="result",
                        path=str(artifact_path),
                        sha256=sha256_file(artifact_path),
                        size_bytes=artifact_path.stat().st_size,
                        media_type="text/plain",
                        encoding="utf-8",
                    ),
                ),
            ),
        )
        after = self.adapter.reconcile(unknown.attempt_id)
        self.assertEqual(after.state, AttemptState.UNKNOWN)
        late = self.journal.events(unknown.attempt_id)[-1]
        self.assertEqual(late.event_type, "late_result")
        self.assertTrue(late.evidence_only)
        self.assertEqual(late.provider_state, ProviderState.SUCCEEDED)

    def test_known_failure_allows_byte_identical_new_sequence_retry(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        self.provider.set_observation(
            running.attempt_id,
            ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{running.attempt_id}",
                state=ProviderState.FAILED,
                detail_code="fake_failed",
                exit_code=1,
            ),
        )
        failed = self.adapter.reconcile(running.attempt_id)
        retry = self.adapter.retry(failed.attempt_id)
        retry_again = self.adapter.retry(failed.attempt_id)
        self.assertEqual(retry.state, AttemptState.PREPARED)
        self.assertEqual(retry.attempt_sequence, 2)
        self.assertNotEqual(retry.attempt_id, failed.attempt_id)
        self.assertEqual(retry.previous_attempt_id, failed.attempt_id)
        self.assertEqual(retry.intent.binding_digest, failed.intent.binding_digest)
        self.assertEqual(retry_again.attempt_id, retry.attempt_id)

    def test_revoked_or_mismatched_fence_blocks_launch(self) -> None:
        prepared = self.prepare()
        self.journal.revoke_fence(self.fence.fence_id)
        with self.assertRaises(AttemptBlockedError) as raised:
            self.adapter.dispatch(prepared.attempt_id)
        self.assertEqual(raised.exception.code, "fence_revoked")
        self.assertEqual(self.backend.launch_calls, 0)

    def test_exact_fence_binding_mismatch_blocks_launch(self) -> None:
        mismatched_fence = self.make_fence(
            fence_id="fence-mismatch",
            authorization_id="authorization-other",
        )
        self.adapter.install_fence(mismatched_fence)
        prepared = self.adapter.prepare(
            self.intent,
            fence_id=mismatched_fence.fence_id,
        )
        with self.assertRaises(AttemptBlockedError) as raised:
            self.adapter.dispatch(prepared.attempt_id)
        self.assertEqual(raised.exception.code, "fence_binding_mismatch")
        self.assertEqual(self.backend.launch_calls, 0)

    def test_revoke_fence_fences_prepared_attempt(self) -> None:
        prepared = self.prepare()
        records = self.adapter.revoke_fence(self.fence.fence_id)
        self.assertEqual(records[0].attempt_id, prepared.attempt_id)
        self.assertEqual(records[0].state, AttemptState.FENCED)
        self.assertEqual(self.backend.launch_calls, 0)

    def test_revoke_fence_cancels_active_attempt_and_late_output_is_evidence_only(
        self,
    ) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        fenced = self.adapter.revoke_fence(self.fence.fence_id)[0]
        self.assertEqual(fenced.state, AttemptState.FENCED)
        self.assertEqual(self.backend.cancel_calls, 1)
        late = self.adapter.ingest_observation(
            running.attempt_id,
            ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{running.attempt_id}",
                state=ProviderState.SUCCEEDED,
                detail_code="fake_succeeded",
                exit_code=0,
            ),
        )
        self.assertEqual(late.state, AttemptState.FENCED)
        event = self.journal.events(running.attempt_id)[-1]
        self.assertEqual(event.event_type, "late_result")
        self.assertTrue(event.evidence_only)

    def test_prompt_and_output_bodies_are_not_stored_in_sqlite(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        attempt_output = Path(self.adapter.output_directory(running))
        result_path = attempt_output / "result.txt"
        result_body = b"result-body-that-must-not-enter-sqlite\n"
        result_path.write_bytes(result_body)
        self.provider.set_observation(
            running.attempt_id,
            ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{running.attempt_id}",
                state=ProviderState.SUCCEEDED,
                detail_code="fake_succeeded",
                exit_code=0,
                artifacts=(
                    OutputArtifact(
                        name="result",
                        path=str(result_path),
                        sha256=sha256_file(result_path),
                        size_bytes=result_path.stat().st_size,
                        media_type="text/plain",
                        encoding="utf-8",
                    ),
                ),
            ),
        )
        self.assertEqual(
            self.adapter.reconcile(running.attempt_id).state,
            AttemptState.SUCCEEDED,
        )
        database_bytes = self.journal_path.read_bytes()
        self.assertNotIn(self.prompt_body.rstrip(), database_bytes)
        self.assertNotIn(result_body.rstrip(), database_bytes)
        self.assertIn(running.intent.prompt_digest.encode("ascii"), database_bytes)

    def test_append_only_tables_reject_updates_and_deletes(self) -> None:
        prepared = self.prepare()
        connection = self.journal.raw_connection_for_tests()
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "UPDATE attempts SET project_id = 'changed' WHERE attempt_id = ?",
                    (prepared.attempt_id,),
                )
            connection.rollback()
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "DELETE FROM attempt_events WHERE attempt_id = ?",
                    (prepared.attempt_id,),
                )
        finally:
            connection.close()

    def test_schema_v4_journal_fails_closed_without_migration(self) -> None:
        old_path = self.root / "attempts-v4.sqlite"
        connection = sqlite3.connect(old_path)
        try:
            connection.execute(
                "CREATE TABLE journal_meta(schema_version INTEGER NOT NULL, created_at TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO journal_meta(schema_version, created_at) VALUES (4, 'old')"
            )
            connection.commit()
        finally:
            connection.close()

        with self.assertRaises(JournalConflictError) as raised:
            AttemptJournal(old_path)
        self.assertEqual(raised.exception.code, "journal_schema_conflict")
        connection = sqlite3.connect(old_path)
        try:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
        finally:
            connection.close()
        self.assertEqual(tables, {"journal_meta"})

    def test_artifact_outside_attempt_directory_is_rejected(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        outside = self.root / "outside.txt"
        outside.write_text("outside\n", encoding="utf-8")
        self.provider.set_observation(
            running.attempt_id,
            ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{running.attempt_id}",
                state=ProviderState.SUCCEEDED,
                detail_code="fake_succeeded",
                artifacts=(
                    OutputArtifact(
                        name="outside",
                        path=str(outside),
                        sha256=sha256_file(outside),
                        size_bytes=outside.stat().st_size,
                        media_type="text/plain",
                        encoding="utf-8",
                    ),
                ),
            ),
        )
        with self.assertRaises(ContractError) as raised:
            self.adapter.reconcile(running.attempt_id)
        self.assertEqual(raised.exception.code, "artifact_outside_attempt")

    def test_nonexistent_forged_artifact_metadata_is_rejected(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        forged = Path(self.adapter.output_directory(running)) / "forged.txt"
        before = len(self.journal.events(running.attempt_id))
        self.provider.set_observation(
            running.attempt_id,
            ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{running.attempt_id}",
                state=ProviderState.SUCCEEDED,
                detail_code="fake_succeeded",
                artifacts=(
                    OutputArtifact(
                        name="forged",
                        path=str(forged),
                        sha256=_digest("a"),
                        size_bytes=12,
                        media_type="text/plain",
                        encoding="utf-8",
                    ),
                ),
            ),
        )
        with self.assertRaises(ContractError) as raised:
            self.adapter.reconcile(running.attempt_id)
        self.assertEqual(raised.exception.code, "artifact_unavailable")
        self.assertEqual(len(self.journal.events(running.attempt_id)), before)

    def test_artifact_wrong_size_is_rejected(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        artifact = Path(self.adapter.output_directory(running)) / "result.txt"
        artifact.write_text("result\n", encoding="utf-8")
        self.provider.set_observation(
            running.attempt_id,
            ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{running.attempt_id}",
                state=ProviderState.SUCCEEDED,
                detail_code="fake_succeeded",
                artifacts=(
                    OutputArtifact(
                        name="result",
                        path=str(artifact),
                        sha256=sha256_file(artifact),
                        size_bytes=artifact.stat().st_size + 1,
                        media_type="text/plain",
                        encoding="utf-8",
                    ),
                ),
            ),
        )
        with self.assertRaises(ContractError) as raised:
            self.adapter.reconcile(running.attempt_id)
        self.assertEqual(raised.exception.code, "artifact_size_mismatch")

    def test_artifact_wrong_digest_is_rejected(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        artifact = Path(self.adapter.output_directory(running)) / "result.txt"
        artifact.write_text("result\n", encoding="utf-8")
        self.provider.set_observation(
            running.attempt_id,
            ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{running.attempt_id}",
                state=ProviderState.SUCCEEDED,
                detail_code="fake_succeeded",
                artifacts=(
                    OutputArtifact(
                        name="result",
                        path=str(artifact),
                        sha256=_digest("a"),
                        size_bytes=artifact.stat().st_size,
                        media_type="text/plain",
                        encoding="utf-8",
                    ),
                ),
            ),
        )
        with self.assertRaises(ContractError) as raised:
            self.adapter.reconcile(running.attempt_id)
        self.assertEqual(raised.exception.code, "artifact_digest_mismatch")

    def test_valid_artifact_is_content_verified_and_admitted(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        artifact = Path(self.adapter.output_directory(running)) / "result.txt"
        artifact.write_text("result\n", encoding="utf-8")
        self.provider.set_observation(
            running.attempt_id,
            ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{running.attempt_id}",
                state=ProviderState.SUCCEEDED,
                detail_code="fake_succeeded",
                artifacts=(
                    OutputArtifact(
                        name="result",
                        path=str(artifact),
                        sha256=sha256_file(artifact),
                        size_bytes=artifact.stat().st_size,
                        media_type="text/plain",
                        encoding="utf-8",
                    ),
                ),
            ),
        )
        self.assertEqual(
            self.adapter.reconcile(running.attempt_id).state,
            AttemptState.SUCCEEDED,
        )
        admitted = self.journal.events(running.attempt_id)[-1].artifacts
        self.assertEqual(len(admitted), 1)
        self.assertEqual(admitted[0].sha256, sha256_file(artifact))
        self.assertEqual(admitted[0].media_type, "text/plain")
        self.assertEqual(admitted[0].encoding, "utf-8")

    def test_artifact_symlink_is_rejected_when_supported(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        output = Path(self.adapter.output_directory(running))
        target = output / "target.txt"
        target.write_text("target\n", encoding="utf-8")
        link = output / "link.txt"
        try:
            link.symlink_to(target)
        except (NotImplementedError, OSError) as exc:
            self.skipTest(f"file symlinks unavailable: {exc}")
        self.provider.set_observation(
            running.attempt_id,
            ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{running.attempt_id}",
                state=ProviderState.SUCCEEDED,
                detail_code="fake_succeeded",
                artifacts=(
                    OutputArtifact(
                        name="link",
                        path=str(link),
                        sha256=sha256_file(target),
                        size_bytes=target.stat().st_size,
                        media_type="text/plain",
                        encoding="utf-8",
                    ),
                ),
            ),
        )
        with self.assertRaises(ContractError) as raised:
            self.adapter.reconcile(running.attempt_id)
        self.assertEqual(raised.exception.code, "artifact_link_unsupported")

    def test_fence_cancellation_cannot_bypass_artifact_verification(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        forged = Path(self.adapter.output_directory(running)) / "forged.txt"

        def cancel_with_forged_artifact(_request):
            return ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{running.attempt_id}",
                state=ProviderState.SUCCEEDED,
                detail_code="fake_succeeded",
                artifacts=(
                    OutputArtifact(
                        name="forged",
                        path=str(forged),
                        sha256=_digest("a"),
                        size_bytes=12,
                        media_type="text/plain",
                        encoding="utf-8",
                    ),
                ),
            )

        self.provider.cancel = cancel_with_forged_artifact
        with self.assertRaises(ContractError) as raised:
            self.adapter.revoke_fence(self.fence.fence_id)
        self.assertEqual(raised.exception.code, "artifact_unavailable")
        self.assertTrue(
            all(
                not event.artifacts for event in self.journal.events(running.attempt_id)
            )
        )

    def test_admitted_artifact_is_sealed_against_provider_path_mutation(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        provider_path = Path(self.adapter.output_directory(running)) / "result.txt"
        original = b"trusted-result\n"
        provider_path.write_bytes(original)
        digest = sha256_file(provider_path)
        self.provider.set_observation(
            running.attempt_id,
            ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{running.attempt_id}",
                state=ProviderState.SUCCEEDED,
                detail_code="fake_succeeded",
                artifacts=(
                    OutputArtifact(
                        name="result",
                        path=str(provider_path),
                        sha256=digest,
                        size_bytes=len(original),
                        media_type="text/plain",
                        encoding="utf-8",
                    ),
                ),
            ),
        )
        self.assertEqual(
            self.adapter.reconcile(running.attempt_id).state,
            AttemptState.SUCCEEDED,
        )
        admitted = self.journal.events(running.attempt_id)[-1].artifacts[0]
        sealed_path = Path(admitted.path)
        self.assertNotEqual(sealed_path, provider_path)
        self.assertEqual(
            sealed_path.parent,
            Path(self.adapter.artifact_store_root) / running.attempt_id,
        )
        self.assertFalse(
            sealed_path.is_relative_to(Path(self.adapter.output_directory(running)))
        )
        self.assertEqual(
            self.adapter.verify_sealed_artifacts(running.attempt_id, (admitted,)),
            (admitted,),
        )
        self.assertEqual(admitted.name, "result")
        self.assertEqual(admitted.sha256, digest)
        self.assertEqual(admitted.size_bytes, len(original))

        provider_path.unlink()
        provider_path.write_bytes(b"replacement-result\n")
        self.assertEqual(sealed_path.read_bytes(), original)
        self.assertEqual(sha256_file(sealed_path), digest)

    def test_repeated_identical_observation_reuses_seal_idempotently(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        provider_path = Path(self.adapter.output_directory(running)) / "result.txt"
        provider_path.write_bytes(b"repeatable-result\n")
        observation = ProviderObservation(
            provider_id=self.provider.provider_id,
            provider_ref=f"fake:{running.attempt_id}",
            state=ProviderState.SUCCEEDED,
            detail_code="fake_succeeded",
            artifacts=(
                OutputArtifact(
                    name="result",
                    path=str(provider_path),
                    sha256=sha256_file(provider_path),
                    size_bytes=provider_path.stat().st_size,
                    media_type="text/plain",
                    encoding="utf-8",
                ),
            ),
        )
        self.assertEqual(
            self.adapter.ingest_observation(running.attempt_id, observation).state,
            AttemptState.SUCCEEDED,
        )
        first_events = self.journal.events(running.attempt_id)
        first_seal = first_events[-1].artifacts[0].path
        provider_path.unlink()
        Path(self.adapter.output_directory(running)).rmdir()

        self.adapter.ingest_observation(running.attempt_id, observation)
        events_after_first_repeat = self.journal.events(running.attempt_id)
        self.adapter.ingest_observation(running.attempt_id, observation)
        events_after_second_repeat = self.journal.events(running.attempt_id)

        self.assertEqual(len(events_after_first_repeat), len(first_events))
        self.assertEqual(
            len(events_after_second_repeat), len(events_after_first_repeat)
        )
        self.assertEqual(
            events_after_second_repeat[-1].event_type, "provider_observation"
        )
        self.assertEqual(events_after_second_repeat[-1].artifacts[0].path, first_seal)

    def test_forged_preexisting_content_addressed_seal_is_rejected(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        provider_path = Path(self.adapter.output_directory(running)) / "result.txt"
        provider_path.write_bytes(b"trusted\n")
        digest = sha256_file(provider_path)
        sealed_directory = Path(self.adapter.artifact_store_root) / running.attempt_id
        sealed_directory.mkdir()
        forged_seal = sealed_directory / f"sha256-{digest}.artifact"
        forged_seal.write_bytes(b"forged!\n")
        self.provider.set_observation(
            running.attempt_id,
            ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{running.attempt_id}",
                state=ProviderState.SUCCEEDED,
                detail_code="fake_succeeded",
                artifacts=(
                    OutputArtifact(
                        name="result",
                        path=str(provider_path),
                        sha256=digest,
                        size_bytes=provider_path.stat().st_size,
                        media_type="text/plain",
                        encoding="utf-8",
                    ),
                ),
            ),
        )
        with self.assertRaises(ContractError) as raised:
            self.adapter.reconcile(running.attempt_id)
        self.assertEqual(raised.exception.code, "artifact_seal_collision")
        self.assertEqual(forged_seal.read_bytes(), b"forged!\n")
        self.assertTrue(
            all(
                not event.artifacts for event in self.journal.events(running.attempt_id)
            )
        )

    def test_admission_verification_rejects_same_size_seal_mutation(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        provider_path = Path(self.adapter.output_directory(running)) / "result.txt"
        provider_path.write_bytes(b"original-bytes\n")
        observation = ProviderObservation(
            provider_id=self.provider.provider_id,
            provider_ref=f"fake:{running.attempt_id}",
            state=ProviderState.SUCCEEDED,
            detail_code="fake_succeeded",
            exit_code=0,
            artifacts=(
                OutputArtifact(
                    name="result",
                    path=str(provider_path),
                    sha256=sha256_file(provider_path),
                    size_bytes=provider_path.stat().st_size,
                    media_type="text/plain",
                    encoding="utf-8",
                ),
            ),
        )
        self.adapter.ingest_observation(running.attempt_id, observation)
        admitted = self.journal.events(running.attempt_id)[-1].artifacts
        sealed_path = Path(admitted[0].path)
        sealed_path.write_bytes(b"mutated--bytes\n")

        with self.assertRaises(ContractError) as raised:
            self.adapter.verify_sealed_artifacts(running.attempt_id, admitted)
        self.assertEqual(raised.exception.code, "artifact_digest_mismatch")

    def test_provider_artifact_hardlink_is_rejected_when_supported(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        output = Path(self.adapter.output_directory(running))
        provider_path = output / "result.txt"
        provider_path.write_bytes(b"hard-linked-result\n")
        alias = output / "alias.txt"
        try:
            os.link(provider_path, alias)
        except OSError as exc:
            self.skipTest(f"hard links unavailable: {exc}")
        observation = ProviderObservation(
            provider_id=self.provider.provider_id,
            provider_ref=f"fake:{running.attempt_id}",
            state=ProviderState.SUCCEEDED,
            detail_code="fake_succeeded",
            artifacts=(
                OutputArtifact(
                    name="result",
                    path=str(provider_path),
                    sha256=sha256_file(provider_path),
                    size_bytes=provider_path.stat().st_size,
                    media_type="text/plain",
                    encoding="utf-8",
                ),
            ),
        )

        with self.assertRaises(ContractError) as raised:
            self.adapter.ingest_observation(running.attempt_id, observation)
        self.assertEqual(raised.exception.code, "artifact_link_unsupported")

    def test_symlinked_attempt_seal_directory_is_rejected_when_supported(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        output = Path(self.adapter.output_directory(running))
        provider_path = output / "result.txt"
        provider_path.write_bytes(b"trusted-result\n")
        sealed_directory = Path(self.adapter.artifact_store_root) / running.attempt_id
        try:
            sealed_directory.symlink_to(output, target_is_directory=True)
        except (NotImplementedError, OSError) as exc:
            self.skipTest(f"directory symlinks unavailable: {exc}")
        observation = ProviderObservation(
            provider_id=self.provider.provider_id,
            provider_ref=f"fake:{running.attempt_id}",
            state=ProviderState.SUCCEEDED,
            detail_code="fake_succeeded",
            artifacts=(
                OutputArtifact(
                    name="result",
                    path=str(provider_path),
                    sha256=sha256_file(provider_path),
                    size_bytes=provider_path.stat().st_size,
                    media_type="text/plain",
                    encoding="utf-8",
                ),
            ),
        )

        with self.assertRaises(ContractError) as raised:
            self.adapter.ingest_observation(running.attempt_id, observation)
        self.assertEqual(raised.exception.code, "artifact_seal_collision")

    def test_admission_verification_rejects_hardlinked_seal(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        provider_path = Path(self.adapter.output_directory(running)) / "result.txt"
        provider_path.write_bytes(b"sealed-hardlink-result\n")
        observation = ProviderObservation(
            provider_id=self.provider.provider_id,
            provider_ref=f"fake:{running.attempt_id}",
            state=ProviderState.SUCCEEDED,
            detail_code="fake_succeeded",
            artifacts=(
                OutputArtifact(
                    name="result",
                    path=str(provider_path),
                    sha256=sha256_file(provider_path),
                    size_bytes=provider_path.stat().st_size,
                    media_type="text/plain",
                    encoding="utf-8",
                ),
            ),
        )
        self.adapter.ingest_observation(running.attempt_id, observation)
        admitted = self.journal.events(running.attempt_id)[-1].artifacts
        alias = self.root / "seal-alias.artifact"
        try:
            os.link(Path(admitted[0].path), alias)
        except OSError as exc:
            self.skipTest(f"hard links unavailable: {exc}")

        with self.assertRaises(ContractError) as raised:
            self.adapter.verify_sealed_artifacts(running.attempt_id, admitted)
        self.assertEqual(raised.exception.code, "artifact_seal_link_unsupported")

    def test_provider_output_cannot_overlap_adapter_artifact_store(self) -> None:
        overlapping_intent = self.make_intent(
            intent_id="intent.overlap.work-unit-a",
            intent_digest=_digest("e"),
            output_root=self.adapter.artifact_store_root,
        )
        prepared = self.adapter.prepare(
            overlapping_intent,
            fence_id=self.fence.fence_id,
        )

        with self.assertRaises(ContractError) as raised:
            self.adapter.dispatch(prepared.attempt_id)
        self.assertEqual(raised.exception.code, "artifact_boundary_overlap")
        self.assertEqual(self.backend.launch_calls, 0)

    def test_revoke_fence_rejects_wrong_provider_identity_without_attribution(
        self,
    ) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)

        def cancel_from_wrong_provider(_request):
            return ProviderObservation(
                provider_id="other_provider",
                provider_ref="other:returned-ref",
                state=ProviderState.SUCCEEDED,
                detail_code="other_succeeded",
                exit_code=0,
            )

        self.provider.cancel = cancel_from_wrong_provider
        unknown = self.adapter.revoke_fence(self.fence.fence_id)[0]
        self.assertEqual(unknown.state, AttemptState.UNKNOWN)
        event = self.journal.events(running.attempt_id)[-1]
        self.assertEqual(event.detail_code, "provider_identity_mismatch")
        self.assertEqual(event.provider_ref, running.provider_ref)
        self.assertIsNone(event.provider_state)
        self.assertEqual(event.artifacts, ())

    def test_revoke_fence_rejects_foreign_provider_ref_without_attribution(
        self,
    ) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)

        def cancel_with_foreign_ref(_request):
            return ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref="fake:foreign-attempt",
                state=ProviderState.CANCELLED,
                detail_code="fake_cancelled",
            )

        self.provider.cancel = cancel_with_foreign_ref
        unknown = self.adapter.revoke_fence(self.fence.fence_id)[0]
        self.assertEqual(unknown.state, AttemptState.UNKNOWN)
        event = self.journal.events(running.attempt_id)[-1]
        self.assertEqual(event.detail_code, "provider_identity_mismatch")
        self.assertEqual(event.provider_ref, running.provider_ref)
        self.assertIsNone(event.provider_state)
        self.assertEqual(event.artifacts, ())

    def test_ingress_rejects_wrong_provider_identity_without_attribution(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        wrong = ProviderObservation(
            provider_id="other_provider",
            provider_ref="other:returned-ref",
            state=ProviderState.SUCCEEDED,
            detail_code="other_succeeded",
            exit_code=0,
        )

        unknown = self.adapter.ingest_observation(running.attempt_id, wrong)
        self.assertEqual(unknown.state, AttemptState.UNKNOWN)
        event = self.journal.events(running.attempt_id)[-1]
        self.assertEqual(event.detail_code, "provider_identity_mismatch")
        self.assertNotEqual(event.provider_ref, wrong.provider_ref)
        self.assertIsNone(event.provider_state)
        self.assertEqual(event.artifacts, ())

    def test_new_late_artifact_is_sealed_and_remains_evidence_only(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        terminal = ProviderObservation(
            provider_id=self.provider.provider_id,
            provider_ref=f"fake:{running.attempt_id}",
            state=ProviderState.SUCCEEDED,
            detail_code="fake_succeeded",
            exit_code=0,
        )
        self.adapter.ingest_observation(running.attempt_id, terminal)
        late_path = Path(self.adapter.output_directory(running)) / "late.txt"
        late_path.write_bytes(b"late-evidence\n")
        late_observation = ProviderObservation(
            provider_id=self.provider.provider_id,
            provider_ref=f"fake:{running.attempt_id}",
            state=ProviderState.FAILED,
            detail_code="fake_failed_late",
            exit_code=1,
            artifacts=(
                OutputArtifact(
                    name="late",
                    path=str(late_path),
                    sha256=sha256_file(late_path),
                    size_bytes=late_path.stat().st_size,
                    media_type="text/plain",
                    encoding="utf-8",
                ),
            ),
        )

        current = self.adapter.ingest_observation(running.attempt_id, late_observation)
        self.assertEqual(current.state, AttemptState.SUCCEEDED)
        event = self.journal.events(running.attempt_id)[-1]
        self.assertEqual(event.event_type, "late_result")
        self.assertTrue(event.evidence_only)
        self.assertTrue(
            Path(event.artifacts[0].path).is_relative_to(
                Path(self.adapter.artifact_store_root)
            )
        )
        self.assertEqual(
            self.adapter.verify_sealed_artifacts(running.attempt_id, event.artifacts),
            event.artifacts,
        )
        event_count = len(self.journal.events(running.attempt_id))
        late_path.unlink()
        Path(self.adapter.output_directory(running)).rmdir()
        repeated = self.adapter.ingest_observation(running.attempt_id, late_observation)
        self.assertEqual(repeated.state, AttemptState.SUCCEEDED)
        self.assertEqual(len(self.journal.events(running.attempt_id)), event_count)

    def test_fenced_terminal_redelivery_is_source_independent(self) -> None:
        running = self.adapter.dispatch(self.prepare().attempt_id)
        provider_path = Path(self.adapter.output_directory(running)) / "result.txt"
        provider_path.write_bytes(b"fenced-result\n")
        observation = ProviderObservation(
            provider_id=self.provider.provider_id,
            provider_ref=f"fake:{running.attempt_id}",
            state=ProviderState.SUCCEEDED,
            detail_code="fake_succeeded",
            exit_code=0,
            artifacts=(
                OutputArtifact(
                    name="result",
                    path=str(provider_path),
                    sha256=sha256_file(provider_path),
                    size_bytes=provider_path.stat().st_size,
                    media_type="text/plain",
                    encoding="utf-8",
                ),
            ),
        )

        self.provider.cancel = lambda _request: observation
        fenced = self.adapter.revoke_fence(self.fence.fence_id)[0]
        self.assertEqual(fenced.state, AttemptState.FENCED)
        terminal_event = self.journal.events(running.attempt_id)[-1]
        self.assertTrue(terminal_event.evidence_only)
        event_count = len(self.journal.events(running.attempt_id))
        provider_path.unlink()
        Path(self.adapter.output_directory(running)).rmdir()

        repeated = self.adapter.ingest_observation(running.attempt_id, observation)
        self.assertEqual(repeated.state, AttemptState.FENCED)
        self.assertEqual(len(self.journal.events(running.attempt_id)), event_count)
        self.assertEqual(
            self.adapter.verify_sealed_artifacts(
                running.attempt_id,
                terminal_event.artifacts,
            ),
            terminal_event.artifacts,
        )


if __name__ == "__main__":
    unittest.main()
