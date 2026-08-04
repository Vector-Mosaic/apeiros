from __future__ import annotations

import copy
import sys
import unittest
from dataclasses import replace
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.workspace_commands import (  # noqa: E402
    AlertClass,
    AlertBundle,
    AlertEvent,
    AlertSummaryCode,
    AuthenticatedPrincipal,
    CommandClass,
    CommandEnvelope,
    CommandKind,
    CommandValidation,
    CommandTarget,
    OpenHold,
    OperatorRole,
    OperatorStateSnapshot,
    SensitiveContextCapability,
    SensitiveRecordReference,
    prepare_alert_bundle,
    safe_alert_presentation,
    should_emit_alert,
    validate_command_against_state,
)


DIGEST_A = "a" * 64
DIGEST_B = "b" * 64
DIGEST_C = "c" * 64
DIGEST_D = "d" * 64
TARGET = CommandTarget("mission", "mission:M1", 4)


def authorization(*, child: bool = False) -> dict:
    return {
        "authorization_id": "authorization:child" if child else "authorization:root",
        "project_id": "project:riemann_hypothesis",
        "coordination_epoch": "epoch:inactive",
        "authorization_revision": 2 if child else 1,
        "control_revision": 2 if child else 1,
        "mode": "restrictive_descendant" if child else "human_root",
        "parent_authorization_id": "authorization:root" if child else None,
        "human_approval_ref": None if child else "approval:human",
        "allowed_program_ids": ["program:rh"],
        "allowed_branch_ids": ["branch:B1"],
        "allowed_actions": ["derive"],
        "allowed_tools": ["python"],
        "allowed_providers": [] if child else ["provider:local"],
        "allowed_network_scopes": [],
        "resource_ceilings": {"tokens": 50 if child else 100},
        "allow_no_program": False,
        "expires_at": "2026-08-05T00:00:00+00:00",
    }


PRINCIPAL = AuthenticatedPrincipal(
    principal_id="principal:research operator",
    role=OperatorRole.HUMAN_OWNER,
    authentication_context_digest=DIGEST_D,
    permitted_kinds=tuple(CommandKind),
)


def payload(kind: CommandKind) -> dict:
    return {
        CommandKind.READ_NOW: {},
        CommandKind.READ_ATTENTION: {},
        CommandKind.READ_DIGEST: {},
        CommandKind.READ_CLOSEOUT: {},
        CommandKind.READ_DRILLDOWN: {"drilldown_kind": "candidate_genealogy", "target_id": "candidate:C1"},
        CommandKind.ACKNOWLEDGE_ALERT: {"alert_id": "alert:A1:item"},
        CommandKind.HANDOFF_ALERT: {"alert_id": "alert:A1:item", "target_context_id": "context:review", "closure_digest": DIGEST_A, "authorization_digest": DIGEST_B},
        CommandKind.PAUSE_AFTER_CHECKPOINT: {"checkpoint_id": "checkpoint:one", "reason_code": "operator_request"},
        CommandKind.DRAIN_THEN_PAUSE: {"reason_code": "operator_request"},
        CommandKind.STOP_NOW: {"reason_code": "safety_review"},
        CommandKind.NARROW_SCOPE: {"reason_code": "scope_reduction"},
        CommandKind.RESOLVE_A1_HOLD: {"hold_id": "hold:alert:A1:item", "alert_id": "alert:A1:item", "target_scope": ["candidate:C1"], "closure_digest": DIGEST_A, "review_context_id": "context:review", "resolution_authorization_digest": DIGEST_B},
        CommandKind.RESOLVE_A2_HOLD: {"hold_id": "hold:alert:A2:item", "alert_id": "alert:A2:item", "target_scope": ["evidence:E1"], "closure_digest": DIGEST_A, "integrity_reconciliation_digest": DIGEST_C, "resolution_authorization_digest": DIGEST_B},
        CommandKind.RESOLVE_B_HOLD: {"hold_id": "hold:alert:B:item", "alert_id": "alert:B:item", "target_scope": ["mission:M1"], "closure_digest": DIGEST_A, "option_id": "option:one", "resolution_authorization_digest": DIGEST_B},
        CommandKind.RESUME: {"reason_code": "operator_request"},
        CommandKind.SELECT_B_OPTION: {"alert_id": "alert:B:item", "hold_id": "hold:alert:B:item", "option_id": "option:one", "closure_digest": DIGEST_A},
        CommandKind.REVISE_AUTHORIZATION: {"new_authorization_id": "authorization:next", "authorization_digest": DIGEST_B},
        CommandKind.CLOSEOUT: {"disposition": "closed_no_result", "reason_code": "closeout"},
    }[kind]


def command(kind: CommandKind, **overrides) -> CommandEnvelope:
    mutating = kind.mutates_workspace
    values = {
        "command_id": f"command:{kind.value}",
        "principal": PRINCIPAL,
        "kind": kind,
        "project_id": "project:riemann_hypothesis",
        "writer_epoch": 3,
        "expected_project_commit": 8,
        "expected_root_digest": DIGEST_A,
        "canonical_authority_digest": DIGEST_B,
        "source_view_digest": DIGEST_C if mutating else None,
        "requested_effect": kind.value,
        "mission_id": "mission:M1" if mutating else None,
        "mission_revision": 4 if mutating else None,
        "authorization_revision": 1 if mutating else None,
        "control_revision": 1 if mutating else None,
        "target": TARGET if mutating else None,
        "restrictive_authorization": authorization(child=True) if kind.command_class is CommandClass.RESTRICTIVE else None,
        "payload": payload(kind),
    }
    values.update(overrides)
    return CommandEnvelope(**values)


def hold(alert_class: AlertClass, suffix: str, scope: tuple[str, ...]) -> OpenHold:
    return OpenHold(
        hold_id=f"hold:alert:{alert_class.value}:{suffix}",
        alert_id=f"alert:{alert_class.value}:{suffix}",
        alert_class=alert_class,
        target=TARGET,
        scope=scope,
        closure_digest=DIGEST_A,
    )


def state(*, holds: tuple[OpenHold, ...] = (), **overrides) -> OperatorStateSnapshot:
    values = {
        "project_id": "project:riemann_hypothesis",
        "writer_epoch": 3,
        "project_commit": 8,
        "root_digest": DIGEST_A,
        "canonical_authority_digest": DIGEST_B,
        "mission_id": "mission:M1",
        "mission_revision": 4,
        "authorization_revision": 1,
        "control_revision": 1,
        "current_views": (DIGEST_C,),
        "current_targets": (TARGET,),
        "open_holds": holds,
        "current_authorization": authorization(),
    }
    values.update(overrides)
    return OperatorStateSnapshot(**values)


class WorkspaceCommandTests(unittest.TestCase):
    def test_vocabulary_excludes_truth_publication_admission_and_dispatch(self) -> None:
        for forbidden in ("admit", "promote", "publish", "refute", "dispatch_mission"):
            with self.assertRaises(ValueError):
                CommandKind(forbidden)

    def test_every_kind_has_an_exact_closed_payload(self) -> None:
        for kind in CommandKind:
            command(kind)
            extra = payload(kind)
            extra["unexpected"] = "value"
            with self.assertRaisesRegex(ValueError, "exactly"):
                command(kind, payload=extra)

    def test_forbidden_semantics_are_rejected_in_keys_and_values(self) -> None:
        bad_key = payload(CommandKind.HANDOFF_ALERT)
        bad_key["publish"] = False
        with self.assertRaisesRegex(ValueError, "forbidden"):
            command(CommandKind.HANDOFF_ALERT, payload=bad_key)
        bad_value = payload(CommandKind.HANDOFF_ALERT)
        bad_value["target_context_id"] = "context:Public-Release"
        with self.assertRaisesRegex(ValueError, "forbidden"):
            command(CommandKind.HANDOFF_ALERT, payload=bad_value)
        camel_key = payload(CommandKind.HANDOFF_ALERT)
        camel_key["publicReleaseDecision"] = "none"
        with self.assertRaisesRegex(ValueError, "forbidden"):
            command(CommandKind.HANDOFF_ALERT, payload=camel_key)

    def test_mutations_require_principal_mission_control_target_and_current_view(self) -> None:
        for field in ("mission_id", "mission_revision", "authorization_revision", "control_revision", "target", "source_view_digest"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "every mutating"):
                command(CommandKind.ACKNOWLEDGE_ALERT, **{field: None})
        limited = AuthenticatedPrincipal("principal:reader", OperatorRole.MISSION_COORDINATOR, DIGEST_D, (CommandKind.READ_NOW,))
        with self.assertRaisesRegex(ValueError, "does not permit"):
            command(CommandKind.STOP_NOW, principal=limited)
        with self.assertRaisesRegex(ValueError, "role ceiling"):
            AuthenticatedPrincipal(
                "principal:coordinator",
                OperatorRole.MISSION_COORDINATOR,
                DIGEST_D,
                (CommandKind.RESUME,),
            )

    def test_state_snapshot_rejects_untyped_or_mismatched_authority(self) -> None:
        with self.assertRaisesRegex(TypeError, "typed CommandTarget"):
            state(current_targets=("mission:M1",))
        mismatched = authorization()
        mismatched["control_revision"] = 7
        with self.assertRaisesRegex(ValueError, "does not match"):
            state(current_authorization=mismatched)

    def test_acknowledgement_is_a_mutation_but_never_resolution(self) -> None:
        open_hold = hold(AlertClass.A1, "item", ("candidate:C1",))
        ack = command(CommandKind.ACKNOWLEDGE_ALERT)
        self.assertTrue(ack.kind.mutates_workspace)
        result = validate_command_against_state(ack, state=state(holds=(open_hold,)))
        self.assertTrue(result.accepted)
        self.assertIsNone(result.resolved_hold_id)
        self.assertEqual(result.remaining_hold_ids, (open_hold.hold_id,))
        self.assertFalse(result.writer_authority_granted)

    def test_state_snapshot_blocks_every_stale_binding_and_never_authorizes(self) -> None:
        for field, value, reason in (
            ("writer_epoch", 9, "stale_writer_epoch"),
            ("project_commit", 9, "stale_project_commit"),
            ("root_digest", DIGEST_D, "stale_root_digest"),
            ("mission_revision", 5, "stale_mission_revision"),
            ("authorization_revision", 2, "stale_authorization_revision"),
            ("control_revision", 2, "stale_control_revision"),
            ("current_views", (), "stale_operator_view"),
            ("current_targets", (), "stale_or_unknown_target"),
        ):
            with self.subTest(field=field):
                overrides = {field: value}
                if field in {"authorization_revision", "control_revision"}:
                    bound_authorization = authorization()
                    bound_authorization[field] = value
                    overrides["current_authorization"] = bound_authorization
                result = validate_command_against_state(
                    command(CommandKind.ACKNOWLEDGE_ALERT),
                    state=state(**overrides),
                )
                self.assertFalse(result.accepted)
                self.assertEqual(result.reason_code, reason)

    def test_restrictive_authorization_is_checked_as_actual_subset(self) -> None:
        accepted = validate_command_against_state(command(CommandKind.STOP_NOW), state=state())
        self.assertTrue(accepted.accepted)
        expanded = authorization(child=True)
        expanded["allowed_tools"].append("network")
        rejected = validate_command_against_state(command(CommandKind.STOP_NOW, restrictive_authorization=expanded), state=state())
        self.assertFalse(rejected.accepted)
        self.assertEqual(rejected.reason_code, "restriction_is_not_monotone")

    def test_generic_resume_cannot_release_holds(self) -> None:
        open_hold = hold(AlertClass.B, "item", ("mission:M1",))
        result = validate_command_against_state(command(CommandKind.RESUME), state=state(holds=(open_hold,)))
        self.assertFalse(result.accepted)
        self.assertEqual(result.reason_code, "blocking_hold_open")
        self.assertEqual(result.remaining_hold_ids, (open_hold.hold_id,))

    def test_class_specific_resolution_matches_exact_target_and_leaves_other_holds(self) -> None:
        a1 = hold(AlertClass.A1, "item", ("candidate:C1",))
        a2 = hold(AlertClass.A2, "other", ("evidence:E2",))
        result = validate_command_against_state(command(CommandKind.RESOLVE_A1_HOLD), state=state(holds=(a1, a2)))
        self.assertTrue(result.accepted)
        self.assertEqual(result.resolved_hold_id, a1.hold_id)
        self.assertEqual(result.remaining_hold_ids, (a2.hold_id,))

        wrong_class = copy.deepcopy(payload(CommandKind.RESOLVE_A1_HOLD))
        wrong_class["hold_id"] = a2.hold_id
        wrong_class["alert_id"] = a2.alert_id
        wrong_class["target_scope"] = list(a2.scope)
        mismatch = validate_command_against_state(command(CommandKind.RESOLVE_A1_HOLD, payload=wrong_class), state=state(holds=(a2,)))
        self.assertEqual(mismatch.reason_code, "hold_resolution_binding_mismatch")

        for alert_class, kind, command_payload in (
            (AlertClass.A2, CommandKind.RESOLVE_A2_HOLD, payload(CommandKind.RESOLVE_A2_HOLD)),
            (AlertClass.B, CommandKind.RESOLVE_B_HOLD, payload(CommandKind.RESOLVE_B_HOLD)),
        ):
            with self.subTest(alert_class=alert_class):
                exact = hold(alert_class, "item", tuple(command_payload["target_scope"]))
                exact_result = validate_command_against_state(
                    command(kind), state=state(holds=(exact,))
                )
                self.assertTrue(exact_result.accepted)
                self.assertEqual(exact_result.resolved_hold_id, exact.hold_id)

    def test_a2_contamination_must_resolve_before_overlapping_a1(self) -> None:
        a1 = hold(AlertClass.A1, "item", ("candidate:C1",))
        a2 = hold(AlertClass.A2, "other", ("candidate:C1", "evidence:E2"))
        blocked = validate_command_against_state(
            command(CommandKind.RESOLVE_A1_HOLD), state=state(holds=(a1, a2))
        )
        self.assertFalse(blocked.accepted)
        self.assertEqual(blocked.reason_code, "a2_contamination_precedence")
        self.assertEqual(set(blocked.remaining_hold_ids), {a1.hold_id, a2.hold_id})

    def test_restrictive_fence_wins_before_later_expansion(self) -> None:
        fenced = state(restrictive_fence_sequence=10, next_command_sequence=11)
        result = validate_command_against_state(command(CommandKind.RESUME), state=fenced)
        self.assertEqual(result.reason_code, "restrictive_control_won")

    def test_alert_bundle_is_frozen_before_inactive_delivery_and_a2_is_scoped(self) -> None:
        event = AlertEvent(
            alert_id="alert:A2:item",
            alert_class=AlertClass.A2,
            project_id="project:riemann_hypothesis",
            trigger_digest=DIGEST_A,
            scope=("evidence:E1",),
            summary_code=AlertSummaryCode.INTEGRITY_RECONCILIATION_REQUIRED,
            closure_digest=DIGEST_B,
            shared_root_uncertain=False,
        )
        scoped = prepare_alert_bundle(event, dependency_scope=("candidate:C1",))
        self.assertEqual(scoped.event.scope, ("candidate:C1", "evidence:E1"))
        self.assertIsNotNone(scoped.hold)
        self.assertEqual(scoped.delivery_intent.status, "inactive_not_dispatched")
        widened = prepare_alert_bundle(
            AlertEvent(
                alert_id=event.alert_id,
                alert_class=event.alert_class,
                project_id=event.project_id,
                trigger_digest=event.trigger_digest,
                scope=event.scope,
                summary_code=event.summary_code,
                closure_digest=event.closure_digest,
                shared_root_uncertain=True,
            ),
            dependency_scope=("candidate:C1",),
        )
        self.assertIn(event.project_id, widened.event.scope)

    def test_validation_and_alert_bundle_are_evaluator_issued_and_tamper_evident(self) -> None:
        issued = validate_command_against_state(
            command(CommandKind.ACKNOWLEDGE_ALERT), state=state()
        )
        issued.verify_issued()
        with self.assertRaisesRegex(ValueError, "issued only"):
            CommandValidation(
                accepted=True,
                reason_code=issued.reason_code,
                request_digest=issued.request_digest,
            )
        with self.assertRaisesRegex(ValueError, "issuer binding is stale"):
            replace(issued, reason_code="forged_acceptance")

        bundle = prepare_alert_bundle(
            AlertEvent(
                alert_id="alert:A2:issued",
                alert_class=AlertClass.A2,
                project_id="project:riemann_hypothesis",
                trigger_digest=DIGEST_A,
                scope=("evidence:E1",),
                summary_code=AlertSummaryCode.INTEGRITY_RECONCILIATION_REQUIRED,
                closure_digest=DIGEST_B,
            )
        )
        bundle.verify_issued()
        with self.assertRaisesRegex(ValueError, "issued only"):
            AlertBundle(
                event=bundle.event,
                hold=bundle.hold,
                delivery_intent=bundle.delivery_intent,
            )
        with self.assertRaisesRegex(ValueError, "issuer binding is stale"):
            replace(
                bundle,
                event=replace(bundle.event, trigger_digest=DIGEST_C),
            )

    def test_sensitive_alert_requires_exact_capability_not_boolean_or_synthetic_handle(self) -> None:
        reference = SensitiveRecordReference("evidence:E1", DIGEST_C, DIGEST_B)
        bundle = prepare_alert_bundle(
            AlertEvent(
                alert_id="alert:A1:item",
                alert_class=AlertClass.A1,
                project_id="project:riemann_hypothesis",
                trigger_digest=DIGEST_A,
                scope=("candidate:C1",),
                summary_code=AlertSummaryCode.CANDIDATE_REVIEW_REQUIRED,
                closure_digest=DIGEST_B,
                sensitive_reference=reference,
            )
        )
        self.assertTrue(safe_alert_presentation(bundle)["sensitive_content"]["withheld"])
        capability = SensitiveContextCapability(
            "capability:one", PRINCIPAL.principal_id, "context:review", bundle.event.alert_id,
            reference.reference_id, DIGEST_B, DIGEST_D,
        )
        authorized = safe_alert_presentation(bundle, principal=PRINCIPAL, sensitive_capability=capability)
        self.assertEqual(authorized["sensitive_content"]["authorized_reference_id"], reference.reference_id)
        self.assertNotIn("bytes", authorized["sensitive_content"])
        wrong = SensitiveContextCapability(
            "capability:two", PRINCIPAL.principal_id, "context:review", "alert:A1:other",
            reference.reference_id, DIGEST_B, DIGEST_D,
        )
        self.assertTrue(safe_alert_presentation(bundle, principal=PRINCIPAL, sensitive_capability=wrong)["sensitive_content"]["withheld"])

    def test_dedupe_never_implies_resolution_and_urgent_alert_needs_closure(self) -> None:
        event = AlertEvent(
            alert_id="alert:C:item", alert_class=AlertClass.C,
            project_id="project:riemann_hypothesis", trigger_digest=DIGEST_A,
            scope=("mission:M1",), summary_code=AlertSummaryCode.RESEARCH_UPDATE_AVAILABLE,
            closure_digest=None,
        )
        self.assertTrue(should_emit_alert(event, ()))
        self.assertFalse(should_emit_alert(event, (event.dedupe_digest,)))
        with self.assertRaisesRegex(ValueError, "frozen closure"):
            prepare_alert_bundle(
                AlertEvent(
                    alert_id="alert:B:item", alert_class=AlertClass.B,
                    project_id="project:riemann_hypothesis", trigger_digest=DIGEST_A,
                    scope=("mission:M1",), summary_code=AlertSummaryCode.HUMAN_OPTION_REQUIRED,
                    closure_digest=None,
                )
            )


if __name__ == "__main__":
    unittest.main()
