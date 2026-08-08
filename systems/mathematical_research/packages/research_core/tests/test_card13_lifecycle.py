from __future__ import annotations

import hashlib
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.card13_lifecycle import (  # noqa: E402
    AttemptLifecycle,
    AttemptObservation,
    Card13Action,
    Card13AuthorizationScope,
    Card13DispatchAttemptBinding,
    Card13LifecycleController,
    Card13LifecycleError,
    Card13LifecycleWorkspacePort,
    Card13Posture,
    CoordinationDispatchScope,
    CoordinationOwner,
    ProviderFenceReceipt,
    ProviderReconciliation,
    SemanticCoordinationEpoch,
    build_card13_authorization,
)
from research_core.card13_contract import Card13ContractDocument  # noqa: E402
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_store import (  # noqa: E402
    WorkspaceIntegrityError,
    WorkspaceStore,
)


def digest(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


NOW = datetime(2026, 8, 8, 12, 0, tzinfo=timezone.utc)


class FakeProvider:
    def __init__(self, attempts=()):
        self.attempts = tuple(attempts)
        self.fences: list[tuple[str, int, str]] = []

    def fence(self, *, operation_id: str, fence_generation: int, reason: str):
        self.fences.append((operation_id, fence_generation, reason))
        return ProviderFenceReceipt(
            operation_id=operation_id,
            fence_generation=fence_generation,
            accepted=True,
            provider_dispatch_blocked=True,
        )

    def reconcile(self, *, operation_id: str, fence_generation: int):
        return ProviderReconciliation(
            operation_id=operation_id,
            fence_generation=fence_generation,
            attempts=self.attempts,
        )


class ControlledProvider:
    def __init__(
        self,
        *,
        attempts=(),
        fence_error: Exception | None = None,
        reconcile_error: Exception | None = None,
        accepted: bool = True,
        blocked: bool = True,
        on_fence=None,
    ):
        self.attempts = tuple(attempts)
        self.fence_error = fence_error
        self.reconcile_error = reconcile_error
        self.accepted = accepted
        self.blocked = blocked
        self.on_fence = on_fence
        self.fence_calls = 0
        self.reconcile_calls = 0

    def fence(self, *, operation_id: str, fence_generation: int, reason: str):
        self.fence_calls += 1
        if self.on_fence is not None:
            self.on_fence(operation_id, fence_generation, reason)
        if self.fence_error is not None:
            raise self.fence_error
        return ProviderFenceReceipt(
            operation_id=operation_id,
            fence_generation=fence_generation,
            accepted=self.accepted,
            provider_dispatch_blocked=self.blocked,
        )

    def reconcile(self, *, operation_id: str, fence_generation: int):
        self.reconcile_calls += 1
        if self.reconcile_error is not None:
            raise self.reconcile_error
        return ProviderReconciliation(
            operation_id=operation_id,
            fence_generation=fence_generation,
            attempts=self.attempts,
        )


class Card13LifecycleTest(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self._root = Path(self._temp.name).resolve()
        self._store_sequence = 0
        self._now = NOW

    def tearDown(self) -> None:
        self._temp.cleanup()

    def _store(
        self,
        authorization,
        label: str = "lifecycle",
    ) -> Card13LifecycleWorkspacePort:
        self._store_sequence += 1
        document = {
            "configuration_sha256": authorization.scope.configuration_digest,
            "source_commit": authorization.scope.source_commit,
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
        configuration = Card13ContractDocument(
            document=document,
            digest_sha256=hashlib.sha256(canonical_json_bytes(document)).hexdigest(),
        )
        workspace, lease = WorkspaceStore.initialize_card13_nonsecret_qualification(
            WorkspacePaths.from_root(
                self._root / f"{label}-{self._store_sequence}"
            ),
            project_id=authorization.scope.project_id,
            canonical_authority={"source_class": "card13-lifecycle-test"},
            actor="card13-qualification-coordinator",
            authorization=authorization,
            configuration=configuration,
            clock=lambda: self._now.isoformat().replace("+00:00", "Z"),
        )
        return Card13LifecycleWorkspacePort(
            store=workspace,
            lease=lease,
            actor="card13-qualification-coordinator",
            operation_id=authorization.scope.operation_id,
            authorization_digest=authorization.authorization_digest,
        )

    def _controller(self, authorization, *, store=None):
        selected = store or self._store(authorization)
        return (
            Card13LifecycleController.bootstrap(
                authorization, now=NOW, checkpoint_store=selected
            ),
            selected,
        )

    def _authorization(self, *, arm_keys=None):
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
            arm_keys=arm_keys or ("case.one::arm.a", "case.one::arm.b"),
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

    def _cap(self, controller, action, suffix, *, arms=None, issued=NOW, expires=None):
        return controller.derive_descendant(
            capability_id=f"capability.{suffix}",
            action=action,
            arm_keys=arms or controller.snapshot.allowed_arm_keys,
            issued_at=issued,
            expires_at=expires or NOW + timedelta(hours=3),
        )

    @staticmethod
    def _binding(arm_key="case.one::arm.a", suffix="one"):
        return Card13DispatchAttemptBinding(
            arm_key=arm_key,
            attempt_id=f"attempt.{suffix}",
            attempt_chain_id=f"chain.{suffix}",
            attempt_sequence=1,
            fence_id="fence.card13",
            intent_binding_sha256=digest("intent-" + suffix),
            fence_binding_sha256=digest("fence"),
        )

    def test_front_loaded_exact_scope_and_distinct_semantic_epochs(self):
        authorization = self._authorization()
        self.assertFalse(authorization.interactive_approval_required)
        self.assertEqual(
            authorization.shadow_epoch.to_mapping()["database_writer_epoch"], None
        )
        controller, _store = self._controller(authorization)

        activation = self._cap(controller, Card13Action.ACTIVATE_SHADOW, "activate")
        controller.activate_shadow(activation, now=NOW)
        self.assertEqual(controller.snapshot.posture, Card13Posture.SHADOW_ACTIVE)
        self.assertTrue(controller.snapshot.launch_allowed)
        self.assertEqual(
            controller.snapshot.active_coordination_epoch.owner,
            CoordinationOwner.SHADOW_QUALIFICATION,
        )

        dispatch = self._cap(
            controller, Card13Action.DISPATCH_PREREGISTERED_ARMS, "dispatch"
        )
        controller.consume_dispatch_capability(
            dispatch,
            qualification_plan_digest=authorization.scope.qualification_plan_digest,
            arm_keys=authorization.scope.arm_keys,
            now=NOW,
        )
        self.assertEqual(controller.snapshot.dispatched_arm_keys, ())
        controller.record_dispatch_binding(self._binding(), now=NOW)
        self.assertEqual(controller.snapshot.dispatched_arm_keys, ("case.one::arm.a",))
        with self.assertRaisesRegex(Card13LifecycleError, "consumed"):
            controller.consume_dispatch_capability(
                dispatch,
                qualification_plan_digest=authorization.scope.qualification_plan_digest,
                arm_keys=authorization.scope.arm_keys,
                now=NOW,
            )
        with self.assertRaisesRegex(Card13LifecycleError, "expand"):
            self._cap(
                controller,
                Card13Action.PAUSE,
                "expanded",
                arms=("case.one::arm.a", "case.two::arm.c"),
            )

    def test_restrictive_controls_fence_and_unknown_recovery_never_launches(self):
        authorization = self._authorization()
        controller, _store = self._controller(authorization)
        controller.activate_shadow(
            self._cap(controller, Card13Action.ACTIVATE_SHADOW, "activate"),
            now=NOW,
        )
        pause = self._cap(controller, Card13Action.PAUSE, "pause")
        running = FakeProvider(
            (
                AttemptObservation(
                    attempt_id="attempt.one",
                    arm_key="case.one::arm.a",
                    lifecycle=AttemptLifecycle.RUNNING,
                    evidence_only=True,
                ),
            )
        )
        self.assertFalse(controller.pause(pause, provider=running, now=NOW))
        self.assertEqual(controller.snapshot.posture, Card13Posture.RECOVERY_BLOCKED)
        self.assertFalse(controller.snapshot.launch_allowed)

        reconcile = self._cap(controller, Card13Action.RECONCILE, "reconcile")
        clear = FakeProvider(
            (
                AttemptObservation(
                    attempt_id="attempt.one",
                    arm_key="case.one::arm.a",
                    lifecycle=AttemptLifecycle.CANCELLED,
                    evidence_only=True,
                ),
            )
        )
        self.assertTrue(
            controller.reconcile_recovery(reconcile, provider=clear, now=NOW)
        )
        self.assertEqual(controller.snapshot.posture, Card13Posture.PAUSED)
        self.assertFalse(controller.snapshot.launch_allowed)

        controller.activate_shadow(
            self._cap(controller, Card13Action.ACTIVATE_SHADOW, "reactivate"),
            now=NOW,
        )
        with self.assertRaisesRegex(Exception, "scope|cover|authority validation"):
            self._cap(
                controller,
                Card13Action.NARROW,
                "limited-narrow",
                arms=("case.one::arm.a",),
            )
        narrow = self._cap(controller, Card13Action.NARROW, "narrow")
        self.assertTrue(
            controller.narrow(
                narrow,
                remaining_arm_keys=("case.one::arm.a",),
                provider=FakeProvider(),
                now=NOW,
            )
        )
        self.assertEqual(controller.snapshot.allowed_arm_keys, ("case.one::arm.a",))
        self.assertEqual(controller.snapshot.posture, Card13Posture.PAUSED)

        revoke = self._cap(controller, Card13Action.REVOKE, "revoke")
        self.assertTrue(controller.revoke(revoke, provider=FakeProvider(), now=NOW))
        self.assertEqual(controller.snapshot.posture, Card13Posture.REVOKED)
        self.assertTrue(controller.snapshot.revoked)
        self.assertFalse(controller.snapshot.launch_allowed)

    def test_zero_launch_restart_and_explicit_failback_create_new_campaign_epoch(self):
        authorization = self._authorization()
        controller, _store = self._controller(authorization)
        controller.activate_shadow(
            self._cap(controller, Card13Action.ACTIVATE_SHADOW, "activate"),
            now=NOW,
        )
        reconcile = self._cap(controller, Card13Action.RECONCILE, "restart-reconcile")
        failback = self._cap(controller, Card13Action.FAILBACK, "failback")
        repeated_failback = self._cap(
            controller, Card13Action.FAILBACK, "repeated-failback"
        )
        controller.enter_zero_launch_recovery(now=NOW)
        self.assertFalse(controller.snapshot.launch_allowed)
        self.assertTrue(
            controller.reconcile_recovery(reconcile, provider=FakeProvider(), now=NOW)
        )
        self.assertEqual(controller.snapshot.posture, Card13Posture.PAUSED)
        self.assertTrue(
            controller.failback(
                failback,
                new_campaign_epoch_id="epoch.campaign.failback.43",
                provider=FakeProvider(),
                now=NOW,
            )
        )
        snapshot = controller.snapshot
        self.assertEqual(snapshot.posture, Card13Posture.FAILED_BACK)
        self.assertEqual(snapshot.active_coordination_epoch.sequence, 43)
        self.assertEqual(snapshot.active_coordination_epoch.owner, CoordinationOwner.CAMPAIGN)
        self.assertEqual(
            snapshot.active_coordination_epoch.predecessor_epoch_id,
            authorization.shadow_epoch.epoch_id,
        )
        self.assertIsNone(snapshot.database_writer_epoch)
        self.assertFalse(snapshot.launch_allowed)
        with self.assertRaisesRegex(Card13LifecycleError, "no longer owns"):
            controller.failback(
                repeated_failback,
                new_campaign_epoch_id="epoch.campaign.failback.44",
                provider=FakeProvider(),
                now=NOW,
            )

    def test_expiry_blocks_launch_but_not_prebounded_safety(self):
        authorization = self._authorization()
        controller, _store = self._controller(authorization)
        safety = self._cap(
            controller,
            Card13Action.STOP,
            "long-safety",
            expires=NOW + timedelta(hours=8),
        )
        after_expiry = NOW + timedelta(hours=5)
        with self.assertRaisesRegex(Card13LifecycleError, "expir"):
            self._cap(
                controller,
                Card13Action.ACTIVATE_SHADOW,
                "late-activate",
                issued=after_expiry,
                expires=after_expiry + timedelta(hours=1),
            )
        self._now = after_expiry
        self.assertTrue(
            controller.stop(safety, provider=FakeProvider(), now=after_expiry)
        )
        self.assertEqual(controller.snapshot.posture, Card13Posture.STOPPED)

    def test_expiry_and_revocation_block_prelaunch_attempt_binding(self):
        authorization = self._authorization()
        expired, _store = self._controller(authorization)
        expired.activate_shadow(
            self._cap(expired, Card13Action.ACTIVATE_SHADOW, "expiry-activate"),
            now=NOW,
        )
        expired.consume_dispatch_capability(
            self._cap(
                expired,
                Card13Action.DISPATCH_PREREGISTERED_ARMS,
                "expiry-dispatch",
            ),
            qualification_plan_digest=authorization.scope.qualification_plan_digest,
            arm_keys=authorization.scope.arm_keys,
            now=NOW,
        )
        with self.assertRaisesRegex(Card13LifecycleError, "expired"):
            expired.record_dispatch_binding(
                self._binding(),
                now=NOW + timedelta(hours=5),
            )
        self.assertEqual(expired.snapshot.dispatch_bindings, ())

        revoked, _store = self._controller(authorization)
        revoked.activate_shadow(
            self._cap(revoked, Card13Action.ACTIVATE_SHADOW, "revoke-activate"),
            now=NOW,
        )
        revoked.consume_dispatch_capability(
            self._cap(
                revoked,
                Card13Action.DISPATCH_PREREGISTERED_ARMS,
                "revoke-dispatch",
            ),
            qualification_plan_digest=authorization.scope.qualification_plan_digest,
            arm_keys=authorization.scope.arm_keys,
            now=NOW,
        )
        self.assertTrue(
            revoked.revoke(
                self._cap(revoked, Card13Action.REVOKE, "revoke"),
                provider=FakeProvider(),
                now=NOW,
            )
        )
        with self.assertRaisesRegex(Card13LifecycleError, "cannot launch"):
            revoked.record_dispatch_binding(self._binding(), now=NOW)
        self.assertEqual(revoked.snapshot.dispatch_bindings, ())

    def test_consumption_and_recovery_posture_survive_process_restart(self):
        authorization = self._authorization()
        store = self._store(authorization, "restart")
        controller, _ = self._controller(authorization, store=store)
        activation = self._cap(
            controller, Card13Action.ACTIVATE_SHADOW, "durable-activate"
        )
        controller.activate_shadow(activation, now=NOW)
        pause = self._cap(controller, Card13Action.PAUSE, "durable-pause")
        running = FakeProvider(
            (
                AttemptObservation(
                    attempt_id="attempt.one",
                    arm_key="case.one::arm.a",
                    lifecycle=AttemptLifecycle.RUNNING,
                    evidence_only=True,
                ),
            )
        )
        self.assertFalse(controller.pause(pause, provider=running, now=NOW))

        self._now = NOW + timedelta(minutes=5)
        restarted = Card13LifecycleController.restore(
            authorization,
            now=NOW + timedelta(minutes=5),
            checkpoint_store=store,
        )
        self.assertEqual(restarted.snapshot.posture, Card13Posture.RECOVERY_BLOCKED)
        self.assertEqual(restarted.snapshot.pending_posture, Card13Posture.PAUSED)
        self.assertFalse(restarted.snapshot.launch_allowed)
        self.assertIn(
            activation.capability_digest,
            restarted.snapshot.consumed_capability_digests,
        )
        with self.assertRaisesRegex(Card13LifecycleError, "consumed"):
            restarted.activate_shadow(
                activation, now=NOW + timedelta(minutes=5)
            )

    def test_partial_dispatch_binding_is_durable_and_restart_never_launches(self):
        authorization = self._authorization()
        store = self._store(authorization, "partial")
        controller, _ = self._controller(authorization, store=store)
        controller.activate_shadow(
            self._cap(controller, Card13Action.ACTIVATE_SHADOW, "partial-activate"),
            now=NOW,
        )
        dispatch = self._cap(
            controller, Card13Action.DISPATCH_PREREGISTERED_ARMS, "partial-dispatch"
        )
        controller.consume_dispatch_capability(
            dispatch,
            qualification_plan_digest=authorization.scope.qualification_plan_digest,
            arm_keys=authorization.scope.arm_keys,
            now=NOW,
        )
        first = self._binding()
        controller.record_dispatch_binding(first, now=NOW)

        self._now = NOW + timedelta(minutes=1)
        restarted = Card13LifecycleController.restore(
            authorization,
            now=NOW + timedelta(minutes=1),
            checkpoint_store=store,
        )
        self.assertEqual(restarted.snapshot.dispatched_arm_keys, (first.arm_key,))
        self.assertFalse(restarted.snapshot.dispatch_complete)
        self.assertFalse(restarted.snapshot.launch_allowed)
        with self.assertRaisesRegex(Card13LifecycleError, "cannot launch"):
            restarted.record_dispatch_binding(
                self._binding("case.one::arm.b", "two"),
                now=NOW + timedelta(minutes=1),
            )

        reconcile = self._cap(
            restarted,
            Card13Action.RECONCILE,
            "partial-reconcile",
            issued=NOW + timedelta(minutes=1),
        )
        fenced = FakeProvider(
            (
                AttemptObservation(
                    attempt_id=first.attempt_id,
                    arm_key=first.arm_key,
                    lifecycle=AttemptLifecycle.FENCED,
                    evidence_only=True,
                ),
            )
        )
        self.assertTrue(
            restarted.reconcile_recovery(
                reconcile,
                provider=fenced,
                now=NOW + timedelta(minutes=1),
            )
        )
        self.assertEqual(restarted.snapshot.posture, Card13Posture.PAUSED)

    def test_checkpoint_tamper_and_authorization_substitution_fail_closed(self):
        authorization = self._authorization()
        store = self._store(authorization, "tamper")
        _controller, _ = self._controller(authorization, store=store)
        connection = sqlite3.connect(store.store.paths.database)
        try:
            row = connection.execute(
                "SELECT snapshot_json FROM card13_lifecycle_transition "
                "WHERE operation_id = ? AND state_sequence = 1",
                (authorization.scope.operation_id,),
            ).fetchone()
            self.assertIsNotNone(row)
            connection.execute(
                "UPDATE card13_lifecycle_transition SET snapshot_json = ? "
                "WHERE operation_id = ? AND state_sequence = 1",
                (
                    str(row[0]).replace('"authorized"', '"shadow_active"', 1),
                    authorization.scope.operation_id,
                ),
            )
            connection.commit()
        finally:
            connection.close()
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "digest|invalid|forged|mismatch|inconsistent",
        ):
            Card13LifecycleController.restore(
                authorization, now=NOW, checkpoint_store=store
            )

        other_store = self._store(authorization, "other-authorization")
        _controller, _ = self._controller(authorization, store=other_store)
        other_scope = Card13AuthorizationScope(
            project_id=authorization.scope.project_id,
            operation_id=authorization.scope.operation_id,
            source_commit=authorization.scope.source_commit,
            configuration_digest=digest("other-configuration"),
            qualification_plan_digest=authorization.scope.qualification_plan_digest,
            provider_id=authorization.scope.provider_id,
            provider_profile=authorization.scope.provider_profile,
            budget_digest=authorization.scope.budget_digest,
            arm_keys=authorization.scope.arm_keys,
        )
        substituted = build_card13_authorization(
            authorization_id=authorization.authorization_id,
            task_authorization_ref=authorization.task_authorization_ref,
            scope=other_scope,
            campaign_epoch=authorization.campaign_epoch,
            shadow_epoch=authorization.shadow_epoch,
            issued_at=authorization.issued_at,
            expires_at=authorization.expires_at,
        )
        with self.assertRaisesRegex(Card13LifecycleError, "exact Card13 authorization"):
            Card13LifecycleController.restore(
                substituted, now=NOW, checkpoint_store=other_store
            )

    def test_restrictive_diagnostic_is_durable_before_provider_effect(self):
        authorization = self._authorization()
        controller, store = self._controller(authorization)
        controller.activate_shadow(
            self._cap(controller, Card13Action.ACTIVATE_SHADOW, "d-activate"),
            now=NOW,
        )

        def assert_durable_before_effect(_operation_id, _generation, _reason):
            snapshot = controller.snapshot
            self.assertEqual(snapshot.posture, Card13Posture.RECOVERY_BLOCKED)
            self.assertIsNotNone(snapshot.required_restrictive_alert_bundle_digest)
            self.assertEqual(
                snapshot.persisted_restrictive_alert_bundle_digest,
                snapshot.required_restrictive_alert_bundle_digest,
            )
            control = store.store.read_operator_control_snapshot()
            diagnostics = [item for item in control.alerts if item["severity"] == "D"]
            self.assertEqual(len(diagnostics), 1)
            self.assertEqual(control.holds, ())

        provider = ControlledProvider(on_fence=assert_durable_before_effect)
        self.assertTrue(
            controller.pause(
                self._cap(controller, Card13Action.PAUSE, "d-pause"),
                provider=provider,
                now=NOW,
            )
        )
        self.assertEqual(provider.fence_calls, 1)
        self.assertEqual(provider.reconcile_calls, 1)
        self.assertIsNone(controller.snapshot.required_restrictive_alert_bundle_digest)
        self.assertIsNone(controller.snapshot.persisted_restrictive_alert_bundle_digest)
        control = store.store.read_operator_control_snapshot()
        self.assertEqual(len([item for item in control.alerts if item["severity"] == "D"]), 1)
        self.assertEqual(control.holds, ())
        store.store.verify_integrity()

    def test_provider_uncertainty_opens_a2_and_requires_explicit_reconcile(self):
        for label, failing_provider in (
            (
                "exception",
                ControlledProvider(fence_error=RuntimeError("private provider text")),
            ),
            ("invalid", ControlledProvider(accepted=False, blocked=False)),
        ):
            with self.subTest(label=label):
                authorization = self._authorization()
                controller, store = self._controller(
                    authorization,
                    store=self._store(authorization, f"uncertainty-{label}"),
                )
                controller.activate_shadow(
                    self._cap(
                        controller,
                        Card13Action.ACTIVATE_SHADOW,
                        f"uncertainty-{label}-activate",
                    ),
                    now=NOW,
                )
                with self.assertRaisesRegex(Card13LifecycleError, "provider fence"):
                    controller.pause(
                        self._cap(
                            controller,
                            Card13Action.PAUSE,
                            f"uncertainty-{label}-pause",
                        ),
                        provider=failing_provider,
                        now=NOW,
                    )
                self.assertEqual(controller.snapshot.posture, Card13Posture.RECOVERY_BLOCKED)
                control = store.store.read_operator_control_snapshot()
                a2 = [item for item in control.alerts if item["severity"] == "A2"]
                self.assertEqual(len(a2), 1)
                self.assertEqual(len(control.holds), 1)
                self.assertFalse(control.holds[0]["resolved"])
                self.assertNotIn("private provider text", repr(control.to_mapping()))

                unapproved = ControlledProvider()
                with self.assertRaisesRegex(Card13LifecycleError, "explicit reconcile"):
                    controller.resume_pending_fence(provider=unapproved, now=NOW)
                self.assertEqual(unapproved.fence_calls, 0)

                self.assertTrue(
                    controller.reconcile_recovery(
                        self._cap(
                            controller,
                            Card13Action.RECONCILE,
                            f"uncertainty-{label}-reconcile",
                        ),
                        provider=ControlledProvider(),
                        now=NOW,
                    )
                )
                control = store.store.read_operator_control_snapshot()
                self.assertTrue(control.holds[0]["resolved"])
                self.assertEqual(controller.snapshot.posture, Card13Posture.PAUSED)
                store.store.verify_integrity()

    def test_repeated_nonclear_reuses_one_a2_and_rejects_scope_escape(self):
        authorization = self._authorization()
        controller, store = self._controller(authorization)
        controller.activate_shadow(
            self._cap(controller, Card13Action.ACTIVATE_SHADOW, "repeat-activate"),
            now=NOW,
        )
        first = AttemptObservation(
            attempt_id="attempt.unbound.one",
            arm_key="case.one::arm.a",
            lifecycle=AttemptLifecycle.RUNNING,
            evidence_only=True,
        )
        self.assertFalse(
            controller.pause(
                self._cap(controller, Card13Action.PAUSE, "repeat-pause"),
                provider=ControlledProvider(attempts=(first,)),
                now=NOW,
            )
        )
        self.assertFalse(
            controller.reconcile_recovery(
                self._cap(controller, Card13Action.RECONCILE, "repeat-reconcile"),
                provider=ControlledProvider(
                    attempts=(
                        AttemptObservation(
                            attempt_id=first.attempt_id,
                            arm_key=first.arm_key,
                            lifecycle=AttemptLifecycle.UNKNOWN,
                            unknown_effect=True,
                            evidence_only=True,
                        ),
                    )
                ),
                now=NOW,
            )
        )
        control = store.store.read_operator_control_snapshot()
        self.assertEqual(len([item for item in control.alerts if item["severity"] == "A2"]), 1)
        self.assertEqual(len(control.holds), 1)
        self.assertFalse(control.holds[0]["resolved"])

        with self.assertRaisesRegex(Card13LifecycleError, "scope"):
            controller.resume_pending_fence(
                provider=ControlledProvider(
                    attempts=(
                        first,
                        AttemptObservation(
                            attempt_id="attempt.unbound.two",
                            arm_key="case.one::arm.b",
                            lifecycle=AttemptLifecycle.UNKNOWN,
                            unknown_effect=True,
                            evidence_only=True,
                        ),
                    )
                ),
                now=NOW,
            )
        control = store.store.read_operator_control_snapshot()
        self.assertEqual(len([item for item in control.alerts if item["severity"] == "A2"]), 1)
        self.assertEqual(len(control.holds), 1)
        self.assertFalse(control.holds[0]["resolved"])
        self.assertEqual(controller.snapshot.posture, Card13Posture.RECOVERY_BLOCKED)
        store.store.verify_integrity()

    def test_narrow_reconciles_removed_bound_and_evidence_only_attempts(self):
        authorization = self._authorization()
        controller, _store = self._controller(authorization)
        controller.activate_shadow(
            self._cap(controller, Card13Action.ACTIVATE_SHADOW, "removed-activate"),
            now=NOW,
        )
        controller.consume_dispatch_capability(
            self._cap(
                controller,
                Card13Action.DISPATCH_PREREGISTERED_ARMS,
                "removed-dispatch",
            ),
            qualification_plan_digest=authorization.scope.qualification_plan_digest,
            arm_keys=authorization.scope.arm_keys,
            now=NOW,
        )
        binding = self._binding("case.one::arm.b", "removed")
        controller.record_dispatch_binding(binding, now=NOW)
        provider = ControlledProvider(
            attempts=(
                AttemptObservation(
                    attempt_id=binding.attempt_id,
                    arm_key=binding.arm_key,
                    lifecycle=AttemptLifecycle.CANCELLED,
                ),
                AttemptObservation(
                    attempt_id="attempt.removed.late",
                    arm_key=binding.arm_key,
                    lifecycle=AttemptLifecycle.CANCELLED,
                    evidence_only=True,
                    late_result_count=1,
                ),
            )
        )
        self.assertTrue(
            controller.narrow(
                self._cap(controller, Card13Action.NARROW, "removed-narrow"),
                remaining_arm_keys=("case.one::arm.a",),
                provider=provider,
                now=NOW,
            )
        )
        self.assertEqual(controller.snapshot.allowed_arm_keys, ("case.one::arm.a",))
        self.assertEqual(controller.snapshot.posture, Card13Posture.PAUSED)

    def test_resolved_a2_restart_finalizes_without_second_provider_effect(self):
        authorization = self._authorization()
        store = self._store(authorization, "resolved-crash")
        controller, _ = self._controller(authorization, store=store)
        controller.activate_shadow(
            self._cap(controller, Card13Action.ACTIVATE_SHADOW, "resolved-activate"),
            now=NOW,
        )
        running = AttemptObservation(
            attempt_id="attempt.resolution",
            arm_key="case.one::arm.a",
            lifecycle=AttemptLifecycle.RUNNING,
            evidence_only=True,
        )
        self.assertFalse(
            controller.pause(
                self._cap(controller, Card13Action.PAUSE, "resolved-pause"),
                provider=ControlledProvider(attempts=(running,)),
                now=NOW,
            )
        )
        original_resolve = store.resolve_current_fence_a2

        def lose_reply_after_resolution(*args, **kwargs):
            original_resolve(*args, **kwargs)
            raise ConnectionError("simulated crash after hold resolution")

        store.resolve_current_fence_a2 = lose_reply_after_resolution
        try:
            with self.assertRaisesRegex(ConnectionError, "simulated crash"):
                controller.reconcile_recovery(
                    self._cap(controller, Card13Action.RECONCILE, "resolved-reconcile"),
                    provider=ControlledProvider(
                        attempts=(
                            AttemptObservation(
                                attempt_id=running.attempt_id,
                                arm_key=running.arm_key,
                                lifecycle=AttemptLifecycle.CANCELLED,
                                evidence_only=True,
                            ),
                        )
                    ),
                    now=NOW,
                )
        finally:
            store.resolve_current_fence_a2 = original_resolve

        self.assertTrue(
            store.current_fence_a2_state(controller.snapshot)["resolved"]
        )
        self._now = NOW + timedelta(minutes=1)
        restarted = Card13LifecycleController.restore(
            authorization,
            now=NOW + timedelta(minutes=1),
            checkpoint_store=store,
        )
        must_not_run = ControlledProvider(
            fence_error=AssertionError("provider effect repeated after resolution")
        )
        self.assertTrue(
            restarted.resume_pending_fence(
                provider=must_not_run,
                now=NOW + timedelta(minutes=1),
            )
        )
        self.assertEqual(must_not_run.fence_calls, 0)
        self.assertEqual(must_not_run.reconcile_calls, 0)
        self.assertEqual(restarted.snapshot.posture, Card13Posture.PAUSED)
        store.store.verify_integrity()

    def test_dispatch_transition_encoding_is_injective_and_reopen_valid(self):
        collision_arms = ("case:one::arm.a", "case::one:arm.a")
        authorization = self._authorization(arm_keys=collision_arms)
        controller, store = self._controller(authorization)
        controller.activate_shadow(
            self._cap(controller, Card13Action.ACTIVATE_SHADOW, "encoding-activate"),
            now=NOW,
        )
        controller.consume_dispatch_capability(
            self._cap(
                controller,
                Card13Action.DISPATCH_PREREGISTERED_ARMS,
                "encoding-dispatch",
            ),
            qualification_plan_digest=authorization.scope.qualification_plan_digest,
            arm_keys=authorization.scope.arm_keys,
            now=NOW,
        )
        controller.record_dispatch_binding(
            self._binding(collision_arms[0], "encoding-one"), now=NOW
        )
        controller.record_dispatch_binding(
            self._binding(collision_arms[1], "encoding-two"), now=NOW
        )
        with store.store.snapshot_connection() as connection:
            transitions = tuple(
                str(row["transition_kind"])
                for row in connection.execute(
                    "SELECT transition_kind FROM card13_lifecycle_transition "
                    "WHERE transition_kind LIKE 'dispatch_bound:%' ORDER BY state_sequence"
                )
            )
        self.assertEqual(len(transitions), 2)
        self.assertEqual(len(set(transitions)), 2)
        self.assertTrue(all(len(item.split(":", 1)[1]) == 64 for item in transitions))
        store.store.verify_integrity()
        reopened = store.load()
        self.assertEqual(reopened.snapshot.dispatched_arm_keys, collision_arms)

    def test_restrictive_alert_lost_reply_is_adopted_without_duplicate_rows(self):
        authorization = self._authorization()
        controller, store = self._controller(authorization)
        controller.activate_shadow(
            self._cap(controller, Card13Action.ACTIVATE_SHADOW, "d-replay-activate"),
            now=NOW,
        )
        lost = False

        def lose_only_restrictive_alert(command_id: str) -> None:
            nonlocal lost
            if ".alert.restrictive_control." in command_id and not lost:
                lost = True
                raise ConnectionError("lost restrictive alert reply")

        with patch.object(store.store, "_after_commit", side_effect=lose_only_restrictive_alert):
            with self.assertRaisesRegex(ConnectionError, "lost restrictive"):
                controller.pause(
                    self._cap(controller, Card13Action.PAUSE, "d-replay-pause"),
                    provider=ControlledProvider(),
                    now=NOW,
                )
        self.assertTrue(lost)
        self.assertIsNone(controller.snapshot.persisted_restrictive_alert_bundle_digest)
        control = store.store.read_operator_control_snapshot()
        self.assertEqual(len([item for item in control.alerts if item["severity"] == "D"]), 1)
        self.assertTrue(
            controller.resume_pending_fence(provider=ControlledProvider(), now=NOW)
        )
        control = store.store.read_operator_control_snapshot()
        self.assertEqual(len([item for item in control.alerts if item["severity"] == "D"]), 1)
        self.assertEqual(control.holds, ())
        store.store.verify_integrity()


if __name__ == "__main__":
    unittest.main()
