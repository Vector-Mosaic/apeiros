from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from systems.workstation_control.packages.research_attempt_adapter import (
    AttemptBlockedError,
    AttemptIntent,
    AttemptJournal,
    AttemptState,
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
    ProviderObservation,
    ProviderState,
    ResearchAttemptAdapter,
    ResourceRequest,
    SandboxPolicy,
    SourceVerification,
    SourceVerificationError,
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

    def test_prepare_is_idempotent_and_conflicting_identity_is_rejected(self) -> None:
        first = self.prepare()
        second = self.prepare()
        self.assertEqual(first.attempt_id, second.attempt_id)
        self.assertEqual(first.state, AttemptState.PREPARED)
        conflict = self.make_intent(intent_digest=_digest("a"))
        with self.assertRaises(JournalConflictError) as raised:
            self.adapter.prepare(conflict, fence_id=self.fence.fence_id)
        self.assertEqual(raised.exception.code, "intent_identity_conflict")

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

    def test_source_is_verified_before_launch_event_and_provider_effect(self) -> None:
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
            [(AttemptState.PREPARED, ["prepared"], 0)],
        )
        self.assertEqual(running.state, AttemptState.RUNNING)
        self.assertEqual(
            [event.event_type for event in self.journal.events(prepared.attempt_id)],
            [
                "prepared",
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
            ["prepared"],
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
            ["prepared"],
        )

    def test_operational_profiles_and_resources_are_bound_and_round_trip(self) -> None:
        prepared = self.prepare()
        self.assertEqual(prepared.intent.provider_profile, "fake-provider.v1")
        self.assertEqual(prepared.intent.model_profile, "fake-model.v1")
        self.assertEqual(prepared.intent.resource_request.vcpu, 1)
        self.assertEqual(prepared.intent.resource_request.memory_mb, 512)
        changed = self.make_intent(
            model_profile="fake-model.v2",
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
            "wc.research_attempt_intent_binding.v3",
        )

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
            model_profile="gpt-test-frozen",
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

    def test_schema_v3_journal_fails_closed_without_migration(self) -> None:
        old_path = self.root / "attempts-v3.sqlite"
        connection = sqlite3.connect(old_path)
        try:
            connection.execute(
                "CREATE TABLE journal_meta(schema_version INTEGER NOT NULL, created_at TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO journal_meta(schema_version, created_at) VALUES (3, 'old')"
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
