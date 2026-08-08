from __future__ import annotations

import hashlib
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.card13_lifecycle import (  # noqa: E402
    AttemptLifecycle,
    AttemptObservation,
    Card13Action,
    Card13AuthorizationScope,
    Card13LifecycleController,
    Card13LifecycleError,
    Card13Posture,
    CoordinationDispatchScope,
    CoordinationOwner,
    ProviderFenceReceipt,
    ProviderReconciliation,
    SemanticCoordinationEpoch,
    build_card13_authorization,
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


class Card13LifecycleTest(unittest.TestCase):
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
            provider_profile="provider.fake",
            budget_digest=digest("budget"),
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

    def _cap(self, controller, action, suffix, *, arms=None, issued=NOW, expires=None):
        return controller.derive_descendant(
            capability_id=f"capability.{suffix}",
            action=action,
            arm_keys=arms or controller.snapshot.allowed_arm_keys,
            issued_at=issued,
            expires_at=expires or NOW + timedelta(hours=3),
        )

    def test_front_loaded_exact_scope_and_distinct_semantic_epochs(self):
        authorization = self._authorization()
        self.assertFalse(authorization.interactive_approval_required)
        self.assertEqual(
            authorization.shadow_epoch.to_mapping()["database_writer_epoch"], None
        )
        controller = Card13LifecycleController(authorization, now=NOW)

        overlap_cap = self._cap(controller, Card13Action.ACTIVATE_SHADOW, "overlap")
        with self.assertRaisesRegex(Card13LifecycleError, "Campaign is not quiescent"):
            controller.activate_shadow(overlap_cap, campaign_quiescent=False, now=NOW)

        activation = self._cap(controller, Card13Action.ACTIVATE_SHADOW, "activate")
        controller.activate_shadow(activation, campaign_quiescent=True, now=NOW)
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
        self.assertEqual(controller.snapshot.dispatched_arm_keys, authorization.scope.arm_keys)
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
        controller = Card13LifecycleController(authorization, now=NOW)
        controller.activate_shadow(
            self._cap(controller, Card13Action.ACTIVATE_SHADOW, "activate"),
            campaign_quiescent=True,
            now=NOW,
        )
        pause = self._cap(controller, Card13Action.PAUSE, "pause")
        running = FakeProvider(
            (
                AttemptObservation(
                    attempt_id="attempt.one",
                    arm_key="case.one::arm.a",
                    lifecycle=AttemptLifecycle.RUNNING,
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
            campaign_quiescent=True,
            now=NOW,
        )
        limited_narrow = self._cap(
            controller,
            Card13Action.NARROW,
            "limited-narrow",
            arms=("case.one::arm.a",),
        )
        with self.assertRaisesRegex(Card13LifecycleError, "exceeds"):
            controller.narrow(
                limited_narrow,
                remaining_arm_keys=("case.one::arm.b",),
                provider=FakeProvider(),
                now=NOW,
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
        controller = Card13LifecycleController(authorization, now=NOW)
        controller.activate_shadow(
            self._cap(controller, Card13Action.ACTIVATE_SHADOW, "activate"),
            campaign_quiescent=True,
            now=NOW,
        )
        reconcile = self._cap(controller, Card13Action.RECONCILE, "restart-reconcile")
        failback = self._cap(controller, Card13Action.FAILBACK, "failback")
        repeated_failback = self._cap(
            controller, Card13Action.FAILBACK, "repeated-failback"
        )
        controller.enter_zero_launch_recovery()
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
        controller = Card13LifecycleController(authorization, now=NOW)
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
        self.assertTrue(
            controller.stop(safety, provider=FakeProvider(), now=after_expiry)
        )
        self.assertEqual(controller.snapshot.posture, Card13Posture.STOPPED)


if __name__ == "__main__":
    unittest.main()
