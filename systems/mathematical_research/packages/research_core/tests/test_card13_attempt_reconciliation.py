from __future__ import annotations

import hashlib
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from systems.workstation_control.packages.research_attempt_adapter import (  # noqa: E402
    AttemptIntent,
    AttemptJournal,
    AttemptState,
    CancellationPolicy,
    ExecutionFence,
    FakeAttemptProvider,
    FakeProviderBackend,
    FakeSourceVerifier,
    NetworkPolicy,
    ProviderObservation,
    ProviderState,
    QualificationScope,
    ResearchAttemptAdapter,
    ResourceRequest,
    SandboxPolicy,
    sha256_file,
)

from research_core.card13_attempt_reconciliation import (  # noqa: E402
    WorkstationCard13ReconciliationPort,
)
from research_core.card13_contract import Card13ContractDocument  # noqa: E402
from research_core.card13_lifecycle import (  # noqa: E402
    AttemptLifecycle,
    Card13Action,
    Card13AuthorizationScope,
    Card13DispatchAttemptBinding,
    Card13LifecycleController,
    Card13LifecycleError,
    Card13LifecycleWorkspacePort,
    Card13Posture,
    CoordinationDispatchScope,
    CoordinationOwner,
    SemanticCoordinationEpoch,
    build_card13_authorization,
)
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_store import WorkspaceStore  # noqa: E402


NOW = datetime(2026, 8, 8, 12, 0, tzinfo=timezone.utc)


def digest(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


class WorkstationCard13ReconciliationPortTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.work = self.root / "work"
        self.work.mkdir()
        self.prompt = self.root / "prompt.txt"
        self.prompt.write_text("bounded Card 13 packet\n", encoding="utf-8")
        self.output = self.root / "outputs"
        self._store_now = NOW
        self.authorization = self._authorization()
        self.backend = FakeProviderBackend()
        self.provider = FakeAttemptProvider(
            self.backend, provider_id=self.authorization.scope.provider_id
        )
        self.journal = AttemptJournal(self.root / "attempts.sqlite")
        self.adapter = ResearchAttemptAdapter(
            self.journal,
            [self.provider],
            source_verifier=FakeSourceVerifier(),
        )
        self.fence = self._fence()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _authorization(self):
        campaign = SemanticCoordinationEpoch(
            epoch_id="epoch.campaign.41",
            sequence=41,
            owner=CoordinationOwner.CAMPAIGN,
            dispatch_scope=CoordinationDispatchScope.CAMPAIGN_INCUMBENT,
        )
        shadow = SemanticCoordinationEpoch(
            epoch_id="epoch.card13.shadow.42",
            sequence=42,
            owner=CoordinationOwner.SHADOW_QUALIFICATION,
            dispatch_scope=(
                CoordinationDispatchScope.CARD13_PREREGISTERED_ARMS_ONLY
            ),
            predecessor_epoch_id=campaign.epoch_id,
        )
        scope = Card13AuthorizationScope(
            project_id="project.rh",
            operation_id="operation.card13.001",
            source_commit="a" * 40,
            configuration_digest=digest("configuration"),
            qualification_plan_digest=digest("plan"),
            provider_id="fake_provider",
            provider_profile="fake-provider.v1",
            budget_digest=hashlib.sha256(
                canonical_json_bytes({"max_cost_usd": 0})
            ).hexdigest(),
            arm_keys=("case.one::arm.a", "case.one::arm.b"),
        )
        return build_card13_authorization(
            authorization_id="authorization.card13.001",
            task_authorization_ref="task.card13.001",
            scope=scope,
            campaign_epoch=campaign,
            shadow_epoch=shadow,
            issued_at=NOW,
            expires_at=NOW + timedelta(hours=4),
        )

    def _epoch_digest(self) -> str:
        return hashlib.sha256(
            canonical_json_bytes(self.authorization.shadow_epoch.to_mapping())
        ).hexdigest()

    def _fence(self) -> ExecutionFence:
        return ExecutionFence(
            fence_id="card13-fence:qualification",
            provider_id=self.authorization.scope.provider_id,
            coordination_epoch=self.authorization.shadow_epoch.epoch_id,
            coordination_epoch_digest=self._epoch_digest(),
            authorization_epoch=self.authorization.authorization_id,
            authorization_digest=self.authorization.authorization_digest,
            source_commit=self.authorization.scope.source_commit,
            source_digest=digest("source-tree"),
        )

    def _intent(self, arm_id: str, **overrides) -> AttemptIntent:
        values = {
            "intent_id": f"intent.case.one.{arm_id}",
            "intent_digest": digest("intent-" + arm_id),
            "configuration_digest": self.authorization.scope.configuration_digest,
            "manifest_digest": digest("manifest"),
            "case_id": "case.one",
            "case_digest": digest("case.one"),
            "arm_id": arm_id,
            "arm_digest": digest(arm_id),
            "coordination_epoch": self.authorization.shadow_epoch.epoch_id,
            "coordination_epoch_digest": self._epoch_digest(),
            "authorization_epoch": self.authorization.authorization_id,
            "authorization_digest": self.authorization.authorization_digest,
            "source_commit": self.authorization.scope.source_commit,
            "source_digest": self.fence.source_digest,
            "provider_id": self.authorization.scope.provider_id,
            "provider_profile": self.authorization.scope.provider_profile,
            "model_profile": "model.fake.v1",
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
            "qualification_scope": QualificationScope.NONSECRET,
            "working_directory": str(self.work),
            "prompt_path": str(self.prompt),
            "prompt_digest": sha256_file(self.prompt),
            "output_root": str(self.output),
        }
        values.update(overrides)
        return AttemptIntent(**values)

    def _configuration(self) -> Card13ContractDocument:
        document = {
            "configuration_sha256": self.authorization.scope.configuration_digest,
            "source_commit": self.authorization.scope.source_commit,
            "source_tree_sha256": digest("source-tree"),
            "campaign_observation_sha256": digest("campaign-observation"),
            "provider_id": "fake_provider",
            "provider_profile": "fake-provider.v1",
            "network_policy": "denied",
            "network_allowlist": [],
            "budget_profile": {"max_cost_usd": 0},
            "no_effects": {
                "canonical": "none",
                "mathematical": "none",
                "strategy": "none",
                "public": "none",
                "mission_coordination": "inactive",
            },
        }
        return Card13ContractDocument(
            document=document,
            digest_sha256=hashlib.sha256(canonical_json_bytes(document)).hexdigest(),
        )

    def _lifecycle_store(self, label: str) -> Card13LifecycleWorkspacePort:
        store, lease = WorkspaceStore.initialize_card13_nonsecret_qualification(
            WorkspacePaths.from_root(self.root / label),
            project_id=self.authorization.scope.project_id,
            canonical_authority={"source_class": "card13-reconciliation-test"},
            actor="card13-qualification-coordinator",
            authorization=self.authorization,
            configuration=self._configuration(),
            clock=lambda: self._store_now.isoformat().replace("+00:00", "Z"),
        )
        return Card13LifecycleWorkspacePort(
            store=store,
            lease=lease,
            actor="card13-qualification-coordinator",
            operation_id=self.authorization.scope.operation_id,
            authorization_digest=self.authorization.authorization_digest,
        )

    def _active_controller(self):
        store = self._lifecycle_store("lifecycle-workspace")
        controller = Card13LifecycleController.bootstrap(
            self.authorization,
            now=NOW,
            checkpoint_store=store,
        )
        activate = controller.derive_descendant(
            capability_id="capability.activate",
            action=Card13Action.ACTIVATE_SHADOW,
            arm_keys=self.authorization.scope.arm_keys,
            issued_at=NOW,
            expires_at=NOW + timedelta(hours=3),
        )
        controller.activate_shadow(activate, now=NOW)
        dispatch = controller.derive_descendant(
            capability_id="capability.dispatch",
            action=Card13Action.DISPATCH_PREREGISTERED_ARMS,
            arm_keys=self.authorization.scope.arm_keys,
            issued_at=NOW,
            expires_at=NOW + timedelta(hours=3),
        )
        controller.consume_dispatch_capability(
            dispatch,
            qualification_plan_digest=self.authorization.scope.qualification_plan_digest,
            arm_keys=self.authorization.scope.arm_keys,
            now=NOW,
        )
        return controller, store

    def _bind(self, controller, prepared) -> Card13DispatchAttemptBinding:
        binding = Card13DispatchAttemptBinding(
            arm_key=f"{prepared.intent.case_id}::{prepared.intent.arm_id}",
            attempt_id=prepared.attempt_id,
            attempt_chain_id=prepared.chain_id,
            attempt_sequence=prepared.attempt_sequence,
            fence_id=prepared.fence_id,
            intent_binding_sha256=prepared.intent.binding_digest,
            fence_binding_sha256=self.fence.binding_digest,
        )
        controller.record_dispatch_binding(binding, now=NOW)
        return binding

    def _reconcile_capability(self, controller, suffix: str):
        return controller.derive_descendant(
            capability_id="capability.reconcile." + suffix,
            action=Card13Action.RECONCILE,
            arm_keys=controller.snapshot.allowed_arm_keys,
            issued_at=self._store_now,
            expires_at=NOW + timedelta(hours=3),
        )

    def test_partial_dispatch_restarts_fenced_and_never_blind_launches(self):
        controller, store = self._active_controller()
        self.adapter.install_fence(self.fence)
        first = self.adapter.prepare(self._intent("arm.a"), fence_id=self.fence.fence_id)
        self._bind(controller, first)
        running = self.adapter.dispatch(first.attempt_id)
        self.assertEqual(running.state, AttemptState.RUNNING)

        # Simulate a crash after the next primary was prepared but before its
        # lifecycle binding or provider launch was persisted.
        second = self.adapter.prepare(self._intent("arm.b"), fence_id=self.fence.fence_id)
        self.assertEqual(second.state, AttemptState.PREPARED)
        launches_before_restart = self.backend.launch_calls
        self._store_now = NOW + timedelta(minutes=1)
        restarted = Card13LifecycleController.restore(
            self.authorization,
            now=NOW + timedelta(minutes=1),
            checkpoint_store=store,
        )
        self.assertEqual(restarted.snapshot.posture, Card13Posture.RECOVERY_BLOCKED)
        self.assertEqual(self.backend.launch_calls, launches_before_restart)

        port = WorkstationCard13ReconciliationPort(
            attempt_adapter=self.adapter,
            authorization=self.authorization,
            provider_fences=(self.fence,),
            dispatch_bindings=restarted.snapshot.dispatch_bindings,
        )
        recovered = restarted.reconcile_recovery(
            self._reconcile_capability(restarted, "partial"),
            provider=port,
            now=NOW + timedelta(minutes=1),
        )
        self.assertTrue(recovered)
        self.assertEqual(restarted.snapshot.posture, Card13Posture.PAUSED)
        self.assertEqual(self.backend.launch_calls, launches_before_restart)
        self.assertEqual(self.backend.cancel_calls, 1)
        self.assertEqual(
            self.journal.get_attempt(first.attempt_id).state, AttemptState.FENCED
        )
        self.assertEqual(
            self.journal.get_attempt(second.attempt_id).state, AttemptState.FENCED
        )

        late = ProviderObservation(
            provider_id=self.authorization.scope.provider_id,
            provider_ref=self.journal.get_attempt(first.attempt_id).provider_ref,
            state=ProviderState.SUCCEEDED,
            detail_code="fake_late_success",
        )
        self.adapter.ingest_observation(first.attempt_id, late)
        observed = port.reconcile(
            operation_id=self.authorization.scope.operation_id,
            fence_generation=restarted.snapshot.provider_fence_generation,
        )
        first_observation = next(
            item for item in observed.attempts if item.attempt_id == first.attempt_id
        )
        self.assertEqual(first_observation.lifecycle, AttemptLifecycle.FENCED)
        self.assertTrue(first_observation.evidence_only)
        self.assertEqual(first_observation.late_result_count, 1)

    def test_unknown_cancel_remains_evidence_only_and_recovery_blocked(self):
        controller, store = self._active_controller()
        self.adapter.install_fence(self.fence)
        prepared = self.adapter.prepare(
            self._intent("arm.a"), fence_id=self.fence.fence_id
        )
        self._bind(controller, prepared)
        self.adapter.dispatch(prepared.attempt_id)
        self._store_now = NOW + timedelta(minutes=1)
        restarted = Card13LifecycleController.restore(
            self.authorization,
            now=NOW + timedelta(minutes=1),
            checkpoint_store=store,
        )
        self.backend.next_cancel_error = "unknown"
        port = WorkstationCard13ReconciliationPort(
            attempt_adapter=self.adapter,
            authorization=self.authorization,
            provider_fences=(self.fence,),
            dispatch_bindings=restarted.snapshot.dispatch_bindings,
        )
        recovered = restarted.reconcile_recovery(
            self._reconcile_capability(restarted, "unknown"),
            provider=port,
            now=NOW + timedelta(minutes=1),
        )
        self.assertFalse(recovered)
        self.assertEqual(restarted.snapshot.posture, Card13Posture.RECOVERY_BLOCKED)
        self.assertEqual(
            self.journal.get_attempt(prepared.attempt_id).state, AttemptState.UNKNOWN
        )
        events = self.journal.events(prepared.attempt_id)
        self.assertTrue(
            all(
                item.evidence_only
                for item in events
                if item.state is AttemptState.UNKNOWN or item.event_type == "late_result"
            )
        )

    def test_foreign_provider_ref_cannot_clear_card13_recovery(self):
        controller, store = self._active_controller()
        self.adapter.install_fence(self.fence)
        prepared = self.adapter.prepare(
            self._intent("arm.a"), fence_id=self.fence.fence_id
        )
        self._bind(controller, prepared)
        running = self.adapter.dispatch(prepared.attempt_id)
        self._store_now = NOW + timedelta(minutes=1)
        restarted = Card13LifecycleController.restore(
            self.authorization,
            now=self._store_now,
            checkpoint_store=store,
        )

        def cancel_with_foreign_ref(_request):
            return ProviderObservation(
                provider_id=self.authorization.scope.provider_id,
                provider_ref="fake:foreign-attempt",
                state=ProviderState.CANCELLED,
                detail_code="fake_cancelled",
            )

        self.provider.cancel = cancel_with_foreign_ref
        port = WorkstationCard13ReconciliationPort(
            attempt_adapter=self.adapter,
            authorization=self.authorization,
            provider_fences=(self.fence,),
            dispatch_bindings=restarted.snapshot.dispatch_bindings,
        )
        recovered = restarted.reconcile_recovery(
            self._reconcile_capability(restarted, "foreign-ref"),
            provider=port,
            now=self._store_now,
        )
        self.assertFalse(recovered)
        self.assertEqual(restarted.snapshot.posture, Card13Posture.RECOVERY_BLOCKED)
        self.assertEqual(
            self.journal.get_attempt(running.attempt_id).state,
            AttemptState.UNKNOWN,
        )
        event = self.journal.events(running.attempt_id)[-1]
        self.assertTrue(event.evidence_only)
        self.assertEqual(event.detail_code, "provider_identity_mismatch")
        self.assertEqual(event.provider_ref, running.provider_ref)
        self.assertNotEqual(event.provider_ref, "fake:foreign-attempt")

    def test_zero_attempt_restart_installs_fence_without_launch(self):
        store = self._lifecycle_store("zero-lifecycle-workspace")
        Card13LifecycleController.bootstrap(
            self.authorization,
            now=NOW,
            checkpoint_store=store,
        )
        self._store_now = NOW + timedelta(minutes=1)
        restarted = Card13LifecycleController.restore(
            self.authorization,
            now=NOW + timedelta(minutes=1),
            checkpoint_store=store,
        )
        port = WorkstationCard13ReconciliationPort(
            attempt_adapter=self.adapter,
            authorization=self.authorization,
            provider_fences=(self.fence,),
        )
        recovered = restarted.reconcile_recovery(
            self._reconcile_capability(restarted, "zero"),
            provider=port,
            now=NOW + timedelta(minutes=1),
        )
        self.assertTrue(recovered)
        self.assertEqual(restarted.snapshot.posture, Card13Posture.PAUSED)
        self.assertEqual(self.backend.launch_calls, 0)
        _persisted, active = self.journal.get_fence(self.fence.fence_id)
        self.assertFalse(active)

    def test_binding_mismatch_fails_before_provider_fence_effect(self):
        self.adapter.install_fence(self.fence)
        wrong = self._intent("arm.a", configuration_digest=digest("wrong-config"))
        self.adapter.prepare(wrong, fence_id=self.fence.fence_id)
        port = WorkstationCard13ReconciliationPort(
            attempt_adapter=self.adapter,
            authorization=self.authorization,
            provider_fences=(self.fence,),
        )
        with self.assertRaisesRegex(Card13LifecycleError, "another Attempt binding"):
            port.fence(
                operation_id=self.authorization.scope.operation_id,
                fence_generation=1,
                reason="recovery",
            )
        _persisted, active = self.journal.get_fence(self.fence.fence_id)
        self.assertTrue(active)
        self.assertEqual(self.backend.cancel_calls, 0)


if __name__ == "__main__":
    unittest.main()
