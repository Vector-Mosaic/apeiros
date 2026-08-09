from __future__ import annotations

import hashlib
import sys
import unittest
from dataclasses import replace
from pathlib import Path

from jsonschema import Draft202012Validator


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from research_core.attempt_contract import (  # noqa: E402
    ATTEMPT_RESULT_ENVELOPE_SCHEMA_REPO_PATH,
    SESSION_EXECUTION_INTENT_SCHEMA_REPO_PATH,
    AttemptSettlementTransition,
    ResearchAttemptResultEnvelope,
    inactive_inbox_record,
    inactive_outbox_record,
    issue_attempt_settlement_transition,
    session_semantic_intent_digest,
    validate_attempt_result_envelope,
    validate_attempt_timing_against_mission,
    validate_intent_against_mission,
    validate_retry_result,
    validate_session_execution_intent,
)
from research_core.json_support import (  # noqa: E402
    canonical_json_bytes,
    loads_strict_json_object,
)
from research_core.mission_model import (  # noqa: E402
    MissionFenceReason,
    apply_atomic_session_creation,
    append_workstation_attempt_reference,
    close_mission,
    fence_mission,
    settle_session_once,
    validate_atomic_session_creation,
    validate_mission_bundle,
)
from research_core.research_model import deep_thaw  # noqa: E402
from research_core_test_support import (  # noqa: E402
    intent_document,
    mission_bundle_document,
    planned_session_creation_payload,
    result_document,
    successor_mission_control_document,
)


class AttemptContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.intent_schema = loads_strict_json_object(
            (REPO_ROOT / SESSION_EXECUTION_INTENT_SCHEMA_REPO_PATH).read_bytes()
        )
        cls.result_schema = loads_strict_json_object(
            (REPO_ROOT / ATTEMPT_RESULT_ENVELOPE_SCHEMA_REPO_PATH).read_bytes()
        )
        Draft202012Validator.check_schema(cls.intent_schema)
        Draft202012Validator.check_schema(cls.result_schema)

    def test_inactive_intent_is_strict_and_non_dispatching(self) -> None:
        result = validate_session_execution_intent(intent_document(), repo_root=REPO_ROOT)
        self.assertTrue(result.ok, result.failure)
        outbox = inactive_outbox_record(result.value)
        self.assertEqual(outbox.state, "inactive")
        self.assertFalse(outbox.delivery_allowed)
        self.assertFalse(result.value.document["dispatch_authorized"])
        self.assertEqual(result.value.document["coordination_mode"], "campaign_v4_incumbent")

        extra = intent_document()
        extra["provider_launch"] = True
        result = validate_session_execution_intent(extra, repo_root=REPO_ROOT)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "attempt_contract_invalid")

        drifted = intent_document()
        drifted["question"] = "a different mathematical question"
        result = validate_session_execution_intent(drifted, repo_root=REPO_ROOT)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "attempt_contract_invalid")

    def test_candidate_none_and_network_semantics_are_closed(self) -> None:
        document = intent_document()
        document["explicit_no_candidate"] = True
        result = validate_session_execution_intent(document, repo_root=REPO_ROOT)
        self.assertFalse(result.ok)

        document = intent_document()
        document["network_allowlist"] = ["example.com:443"]
        result = validate_session_execution_intent(document, repo_root=REPO_ROOT)
        self.assertFalse(result.ok)

    def test_intent_is_a_restrictive_projection_of_mission_authority(self) -> None:
        intent = validate_session_execution_intent(intent_document(), repo_root=REPO_ROOT).value
        mission = validate_mission_bundle(mission_bundle_document()).value
        result = validate_intent_against_mission(intent, mission)
        self.assertTrue(result.ok, result.failure)

        expanded = intent_document()
        expanded["allowed_tools"].append("shell")
        expanded["semantic_intent_sha256"] = session_semantic_intent_digest(expanded)
        expanded_intent = validate_session_execution_intent(expanded, repo_root=REPO_ROOT).value
        result = validate_intent_against_mission(expanded_intent, mission)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "attempt_mission_scope_invalid")

    def test_only_active_session_can_launch_and_reservation_is_multidimensional(self) -> None:
        intent = validate_session_execution_intent(
            intent_document(), repo_root=REPO_ROOT
        ).value

        planned_document = mission_bundle_document()
        planned_document["sessions"][0]["lifecycle"] = "planned"
        planned = validate_mission_bundle(planned_document).value
        blocked = validate_intent_against_mission(intent, planned)
        self.assertFalse(blocked.ok)
        self.assertEqual(blocked.failure.code, "attempt_mission_scope_invalid")

        closed_document = mission_bundle_document()
        for reservation in closed_document["reservations"]:
            reservation["status"] = "released"
        releasable = validate_mission_bundle(closed_document).value
        closed = close_mission(releasable, "mission.1")
        self.assertTrue(closed.ok, closed.failure)
        blocked = validate_intent_against_mission(intent, closed.value)
        self.assertFalse(blocked.ok)

        under_reserved_document = mission_bundle_document()
        for reservation in under_reserved_document["reservations"]:
            if reservation["resource_kind"] == "memory_mb":
                reservation["amount"] = 1
        under_reserved = validate_mission_bundle(under_reserved_document).value
        blocked = validate_intent_against_mission(intent, under_reserved)
        self.assertFalse(blocked.ok)
        self.assertEqual(blocked.failure.code, "attempt_reservation_incomplete")

        missing_derived_document = mission_bundle_document()
        missing_derived_document["reservations"] = [
            item
            for item in missing_derived_document["reservations"]
            if item["resource_kind"] != "vcpu_hours"
        ]
        missing_derived = validate_mission_bundle(missing_derived_document).value
        blocked = validate_intent_against_mission(intent, missing_derived)
        self.assertFalse(blocked.ok)
        self.assertEqual(blocked.failure.code, "attempt_reservation_incomplete")

    def test_later_unrelated_reservation_does_not_stale_frozen_intent(self) -> None:
        intent = validate_session_execution_intent(
            intent_document(), repo_root=REPO_ROOT
        ).value
        document = mission_bundle_document()
        document["authorizations"][1]["resource_ceilings"]["session_count"] = 2
        base = validate_mission_bundle(document).value
        creation = validate_atomic_session_creation(
            planned_session_creation_payload(
                "unrelated-control", control_revision=2
            ),
            existing=base,
        )
        self.assertTrue(creation.ok, creation.failure)
        advanced = apply_atomic_session_creation(base, creation.value)
        self.assertTrue(advanced.ok, advanced.failure)
        self.assertEqual(
            advanced.value.document["missions"][0]["control_revision"], 3
        )
        original_session = next(
            item
            for item in advanced.value.document["sessions"]
            if item["session_id"] == "session.1"
        )
        self.assertEqual(original_session["control_revision"], 2)
        still_valid = validate_intent_against_mission(intent, advanced.value)
        self.assertTrue(still_valid.ok, still_valid.failure)

    def test_authorization_expiry_is_derived_from_exact_timestamps(self) -> None:
        mission = validate_mission_bundle(mission_bundle_document()).value
        expired_intent_document = intent_document()
        expired_intent_document["created_at"] = "2026-12-01T00:00:00Z"
        expired_intent_document["semantic_intent_sha256"] = (
            session_semantic_intent_digest(expired_intent_document)
        )
        expired_intent = validate_session_execution_intent(
            expired_intent_document, repo_root=REPO_ROOT
        ).value
        blocked = validate_intent_against_mission(expired_intent, mission)
        self.assertFalse(blocked.ok)
        self.assertEqual(blocked.failure.code, "attempt_authorization_expired")

    def test_old_coordination_epoch_result_cannot_advance_current_strategy(self) -> None:
        old_document = intent_document()
        old_document["coordination_epoch"] = "epoch.0"
        old_document["semantic_intent_sha256"] = session_semantic_intent_digest(
            old_document
        )
        old_intent = validate_session_execution_intent(
            old_document, repo_root=REPO_ROOT
        )
        self.assertTrue(old_intent.ok, old_intent.failure)

        old_result_document = result_document()
        old_result_document["semantic_intent_sha256"] = old_document[
            "semantic_intent_sha256"
        ]
        old_result = validate_attempt_result_envelope(
            old_result_document,
            repo_root=REPO_ROOT,
            intent=old_intent.value,
        )
        self.assertTrue(old_result.ok, old_result.failure)
        self.assertEqual(old_result.value.document["mathematical_effect"], "none")
        self.assertEqual(old_result.value.document["strategy_effect"], "none")

        mission = validate_mission_bundle(mission_bundle_document()).value
        before_digest = mission.digest_sha256
        timed = validate_attempt_timing_against_mission(
            old_intent.value, old_result.value, mission
        )
        self.assertFalse(timed.ok)
        self.assertEqual(timed.failure.code, "attempt_settlement_stale")
        bound = append_workstation_attempt_reference(
            mission, old_intent.value, old_result.value
        )
        self.assertFalse(bound.ok)
        self.assertEqual(bound.failure.code, "attempt_mission_scope_invalid")
        settled = settle_session_once(
            mission,
            old_intent.value,
            old_result.value,
            settlement_id="settlement.old.epoch",
            reservation_ids=[
                item["reservation_id"] for item in mission.document["reservations"]
            ],
        )
        self.assertFalse(settled.ok)
        self.assertEqual(settled.failure.code, "attempt_settlement_stale")
        self.assertEqual(mission.digest_sha256, before_digest)

        intent = validate_session_execution_intent(
            intent_document(), repo_root=REPO_ROOT
        ).value
        late_start_document = result_document(late=True)
        late_start_document["started_at"] = "2026-12-01T00:00:00Z"
        late_start_document["finished_at"] = "2026-12-01T00:01:00Z"
        late_start = validate_attempt_result_envelope(
            late_start_document, repo_root=REPO_ROOT, intent=intent
        ).value
        blocked = validate_attempt_timing_against_mission(
            intent, late_start, mission
        )
        self.assertFalse(blocked.ok)
        self.assertEqual(blocked.failure.code, "attempt_authorization_expired")

    def test_attempt_reference_can_only_be_appended_from_bound_workstation_result(self) -> None:
        intent = validate_session_execution_intent(
            intent_document(), repo_root=REPO_ROOT
        ).value
        result = validate_attempt_result_envelope(
            result_document(), repo_root=REPO_ROOT, intent=intent
        ).value
        mission = validate_mission_bundle(mission_bundle_document()).value
        bound = append_workstation_attempt_reference(mission, intent, result)
        self.assertTrue(bound.ok, bound.failure)
        self.assertEqual(
            bound.value.document["sessions"][0]["attempt_refs"],
            ("attempt.1",),
        )
        replay = append_workstation_attempt_reference(bound.value, intent, result)
        self.assertTrue(replay.ok, replay.failure)
        self.assertTrue(replay.metrics["attempt_reference_replayed"])

        fabricated = mission_bundle_document()
        fabricated["sessions"][0]["attempt_refs"] = ["attempt.fabricated"]
        rejected = validate_mission_bundle(fabricated)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "mission_topology_invalid")

        stale = intent_document()
        stale["control_revision"] = 1
        stale["semantic_intent_sha256"] = session_semantic_intent_digest(stale)
        stale_intent = validate_session_execution_intent(stale, repo_root=REPO_ROOT).value
        result = validate_intent_against_mission(stale_intent, mission)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "attempt_mission_scope_invalid")

    def test_workstation_result_maps_lifecycle_and_raw_refs_only(self) -> None:
        intent = validate_session_execution_intent(intent_document(), repo_root=REPO_ROOT).value
        result = validate_attempt_result_envelope(
            result_document(), repo_root=REPO_ROOT, intent=intent
        )
        self.assertTrue(result.ok, result.failure)
        self.assertEqual(result.value.document["attempt_owner"], "workstation_control")
        self.assertEqual(result.value.document["mathematical_effect"], "none")
        self.assertEqual(result.value.document["strategy_effect"], "none")
        self.assertNotIn("telemetry", result.value.document["raw_measurement_refs"][0])
        inbox = inactive_inbox_record(result.value)
        self.assertFalse(inbox.delivery_allowed)
        self.assertEqual(inbox.semantic_settlement, "eligible")

    def test_unknown_preserves_reservation_and_blocks_retry(self) -> None:
        unknown = validate_attempt_result_envelope(
            result_document(lifecycle="unknown"), repo_root=REPO_ROOT
        )
        self.assertTrue(unknown.ok, unknown.failure)
        self.assertEqual(inactive_inbox_record(unknown.value).semantic_settlement, "blocked_unknown")

        retry = validate_attempt_result_envelope(
            result_document(lifecycle="running", attempt_id="attempt.2", retry_of="attempt.1"),
            repo_root=REPO_ROOT,
        )
        self.assertTrue(retry.ok, retry.failure)
        blocked = validate_retry_result(unknown.value, retry.value)
        self.assertFalse(blocked.ok)
        self.assertEqual(blocked.failure.code, "attempt_unknown_blocks")

    def test_timestamp_order_and_lifecycle_parity_are_local_contracts(self) -> None:
        naive = intent_document()
        naive["created_at"] = "2026-08-04T12:00:00"
        naive["semantic_intent_sha256"] = session_semantic_intent_digest(naive)
        result = validate_session_execution_intent(naive, repo_root=REPO_ROOT)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "attempt_timestamp_invalid")

        running = result_document(lifecycle="running")
        running["finished_at"] = "2026-08-04T12:02:00Z"
        result = validate_attempt_result_envelope(running, repo_root=REPO_ROOT)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "attempt_lifecycle_invalid")

        reversed_time = result_document()
        reversed_time["finished_at"] = "2026-08-04T11:59:00Z"
        result = validate_attempt_result_envelope(reversed_time, repo_root=REPO_ROOT)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "attempt_timestamp_invalid")

        intent = validate_session_execution_intent(intent_document(), repo_root=REPO_ROOT).value
        early = result_document()
        early["started_at"] = "2026-08-04T11:59:00Z"
        early["finished_at"] = "2026-08-04T12:01:00Z"
        result = validate_attempt_result_envelope(early, repo_root=REPO_ROOT, intent=intent)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "attempt_timestamp_invalid")

    def test_late_terminal_result_is_evidence_only_and_never_strategy_effect(self) -> None:
        late = validate_attempt_result_envelope(
            result_document(late=True), repo_root=REPO_ROOT
        )
        self.assertTrue(late.ok, late.failure)
        inbox = inactive_inbox_record(late.value)
        self.assertEqual(inbox.semantic_settlement, "evidence_only")
        self.assertEqual(late.value.document["strategy_effect"], "none")

        bad = result_document(late=True)
        bad["settlement_state"] = "eligible"
        result = validate_attempt_result_envelope(bad, repo_root=REPO_ROOT)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "attempt_late_result_invalid")

    def test_post_revocation_result_is_evidence_only_and_cannot_restore_authority(self) -> None:
        intent = validate_session_execution_intent(
            intent_document(), repo_root=REPO_ROOT
        ).value
        active = validate_mission_bundle(mission_bundle_document()).value
        revoked = fence_mission(
            active,
            "mission.1",
            expected_mission_revision=1,
            reason=MissionFenceReason.REVOKED,
            effective_at="2026-08-04T12:00:30+00:00",
        )
        self.assertTrue(revoked.ok, revoked.failure)

        forward = validate_intent_against_mission(intent, revoked.value)
        self.assertFalse(forward.ok)
        self.assertEqual(forward.failure.code, "attempt_mission_scope_invalid")

        late_document = result_document(late=True)
        late_document["started_at"] = "2026-08-04T12:00:00Z"
        late_document["finished_at"] = "2026-08-04T12:01:00Z"
        late = validate_attempt_result_envelope(
            late_document, repo_root=REPO_ROOT, intent=intent
        )
        self.assertTrue(late.ok, late.failure)
        timed = validate_attempt_timing_against_mission(
            intent, late.value, revoked.value
        )
        self.assertTrue(timed.ok, timed.failure)
        inbox = inactive_inbox_record(late.value)
        self.assertEqual(inbox.semantic_settlement, "evidence_only")
        self.assertEqual(late.value.document["strategy_effect"], "none")

        bound = append_workstation_attempt_reference(
            revoked.value, intent, late.value
        )
        self.assertTrue(bound.ok, bound.failure)
        settlement = settle_session_once(
            bound.value,
            intent,
            late.value,
            settlement_id="settlement.late.revoked",
            reservation_ids=[
                item["reservation_id"] for item in bound.value.document["reservations"]
            ],
        )
        self.assertFalse(settlement.ok)
        self.assertEqual(settlement.failure.code, "attempt_settlement_invalid")

    def test_on_time_attempt_can_be_ingested_and_settled_after_mission_fence(self) -> None:
        intent = validate_session_execution_intent(
            intent_document(), repo_root=REPO_ROOT
        ).value
        result = validate_attempt_result_envelope(
            result_document(), repo_root=REPO_ROOT, intent=intent
        ).value
        active = validate_mission_bundle(mission_bundle_document()).value
        fenced = fence_mission(
            active,
            "mission.1",
            expected_mission_revision=1,
            reason=MissionFenceReason.REVOKED,
            effective_at="2026-08-04T12:03:00+00:00",
        )
        self.assertTrue(fenced.ok, fenced.failure)
        self.assertEqual(fenced.value.document["missions"][0]["control_revision"], 3)
        self.assertEqual(fenced.value.document["sessions"][0]["control_revision"], 2)
        self.assertFalse(validate_intent_against_mission(intent, fenced.value).ok)

        bound = append_workstation_attempt_reference(fenced.value, intent, result)
        self.assertTrue(bound.ok, bound.failure)
        reservation_ids = tuple(
            item["reservation_id"] for item in bound.value.document["reservations"]
        )
        settled = settle_session_once(
            bound.value,
            intent,
            result,
            settlement_id="settlement.on-time.after-fence",
            reservation_ids=reservation_ids,
        )
        self.assertTrue(settled.ok, settled.failure)
        self.assertTrue(
            all(
                item["status"] == "settled"
                for item in settled.value.document["reservations"]
            )
        )
        self.assertEqual(settled.value.document["missions"][0]["lifecycle"], "held")
        self.assertFalse(settled.value.document["missions"][0]["effective"])
        self.assertEqual(settled.value.document["missions"][0]["control_revision"], 4)
        self.assertEqual(settled.value.document["sessions"][0]["control_revision"], 2)
        self.assertEqual(settled.metrics["mission_control_revision_before"], 3)
        self.assertEqual(settled.metrics["mission_control_revision_after"], 4)
        self.assertEqual(result.document["mathematical_effect"], "none")
        self.assertEqual(result.document["strategy_effect"], "none")

        issued = issue_attempt_settlement_transition(
            fenced.value,
            settled.value,
            intent,
            result,
            settlement_id="settlement.on-time.after-fence",
            reservation_ids=reservation_ids,
        )
        self.assertTrue(issued.ok, issued.failure)
        self.assertEqual(issued.value.mathematical_effect, "none")

    def test_held_attempt_settles_after_successor_mission_becomes_effective(self) -> None:
        intent = validate_session_execution_intent(
            intent_document(), repo_root=REPO_ROOT
        ).value
        result = validate_attempt_result_envelope(
            result_document(), repo_root=REPO_ROOT, intent=intent
        ).value
        active = validate_mission_bundle(mission_bundle_document()).value
        fenced = fence_mission(
            active,
            "mission.1",
            expected_mission_revision=1,
            reason=MissionFenceReason.REVOKED,
            effective_at="2026-08-04T12:03:00+00:00",
        )
        self.assertTrue(fenced.ok, fenced.failure)
        successor = validate_mission_bundle(
            successor_mission_control_document(deep_thaw(fenced.value.document))
        )
        self.assertTrue(successor.ok, successor.failure)
        successor_missions = {
            item["mission_id"]: item
            for item in successor.value.document["missions"]
        }
        self.assertEqual(successor_missions["mission.1"]["control_revision"], 3)
        self.assertEqual(successor_missions["mission.2"]["control_revision"], 3)
        self.assertEqual(
            next(
                item["control_revision"]
                for item in successor.value.document["sessions"]
                if item["session_id"] == "session.1"
            ),
            2,
        )

        forward = validate_intent_against_mission(intent, successor.value)
        self.assertFalse(forward.ok)
        self.assertEqual(forward.failure.code, "attempt_mission_scope_invalid")

        bound = append_workstation_attempt_reference(successor.value, intent, result)
        self.assertTrue(bound.ok, bound.failure)
        reservation_ids = tuple(
            item["reservation_id"]
            for item in bound.value.document["reservations"]
            if item["session_id"] == "session.1"
        )
        settled = settle_session_once(
            bound.value,
            intent,
            result,
            settlement_id="settlement.held.after-successor",
            reservation_ids=reservation_ids,
        )
        self.assertTrue(settled.ok, settled.failure)
        self.assertTrue(
            all(
                item["status"] == "settled"
                for item in settled.value.document["reservations"]
                if item["session_id"] == "session.1"
            )
        )
        missions = {
            item["mission_id"]: item
            for item in settled.value.document["missions"]
        }
        self.assertFalse(missions["mission.1"]["effective"])
        self.assertTrue(missions["mission.2"]["effective"])
        self.assertEqual(missions["mission.1"]["control_revision"], 4)
        self.assertEqual(missions["mission.2"]["control_revision"], 3)
        self.assertEqual(
            next(
                item["control_revision"]
                for item in settled.value.document["sessions"]
                if item["session_id"] == "session.1"
            ),
            2,
        )
        self.assertEqual(settled.metrics["mission_control_revision_before"], 3)
        self.assertEqual(settled.metrics["mission_control_revision_after"], 4)

    def test_later_bundle_evaluation_cannot_move_the_revocation_boundary(self) -> None:
        intent = validate_session_execution_intent(
            intent_document(), repo_root=REPO_ROOT
        ).value
        active = validate_mission_bundle(mission_bundle_document()).value
        fenced = fence_mission(
            active,
            "mission.1",
            expected_mission_revision=1,
            reason=MissionFenceReason.REVOKED,
            effective_at="2026-08-04T12:00:30+00:00",
        )
        self.assertTrue(fenced.ok, fenced.failure)
        advanced = deep_thaw(fenced.value.document)
        advanced["evaluated_at"] = "2026-08-04T12:02:00+00:00"
        revalidated = validate_mission_bundle(advanced)
        self.assertTrue(revalidated.ok, revalidated.failure)
        self.assertEqual(
            revalidated.value.document["missions"][0]["fenced_at"],
            "2026-08-04T12:00:30+00:00",
        )

        post_fence = result_document(late=True)
        post_fence["started_at"] = "2026-08-04T12:00:45Z"
        post_fence["finished_at"] = "2026-08-04T12:01:00Z"
        result = validate_attempt_result_envelope(
            post_fence, repo_root=REPO_ROOT, intent=intent
        )
        self.assertTrue(result.ok, result.failure)
        timed = validate_attempt_timing_against_mission(
            intent, result.value, revalidated.value
        )
        self.assertFalse(timed.ok)
        self.assertEqual(timed.failure.code, "attempt_authorization_expired")

    def test_retry_gets_new_attempt_identity_but_identical_semantics(self) -> None:
        original = validate_attempt_result_envelope(
            result_document(lifecycle="failed"), repo_root=REPO_ROOT
        ).value
        retry = validate_attempt_result_envelope(
            result_document(lifecycle="running", attempt_id="attempt.2", retry_of="attempt.1"),
            repo_root=REPO_ROOT,
        ).value
        result = validate_retry_result(original, retry)
        self.assertTrue(result.ok, result.failure)

        drifted_document = result_document(
            lifecycle="running", attempt_id="attempt.3", retry_of="attempt.1"
        )
        drifted_document["semantic_intent_sha256"] = "9" * 64
        drifted = validate_attempt_result_envelope(drifted_document, repo_root=REPO_ROOT).value
        result = validate_retry_result(original, drifted)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "attempt_retry_semantic_drift")

        succeeded = validate_attempt_result_envelope(
            result_document(), repo_root=REPO_ROOT
        ).value
        result = validate_retry_result(succeeded, retry)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "attempt_retry_invalid")

        wrong_chain_document = result_document(
            lifecycle="running",
            attempt_id="attempt.4",
            retry_of="attempt.1",
            attempt_chain_id="chain.other",
            attempt_sequence=2,
        )
        wrong_chain = validate_attempt_result_envelope(
            wrong_chain_document, repo_root=REPO_ROOT
        ).value
        result = validate_retry_result(original, wrong_chain)
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "attempt_retry_invalid")

    def test_settlement_consumes_only_current_on_time_validated_result(self) -> None:
        intent = validate_session_execution_intent(intent_document(), repo_root=REPO_ROOT).value
        mission = validate_mission_bundle(mission_bundle_document()).value
        result = validate_attempt_result_envelope(
            result_document(), repo_root=REPO_ROOT, intent=intent
        ).value
        bound = append_workstation_attempt_reference(mission, intent, result)
        self.assertTrue(bound.ok, bound.failure)
        mission = bound.value
        reservation_ids = [
            item["reservation_id"] for item in mission.document["reservations"]
        ]
        incomplete = settle_session_once(
            mission,
            intent,
            result,
            settlement_id="settlement.incomplete",
            reservation_ids=reservation_ids[:-1],
        )
        self.assertFalse(incomplete.ok)
        self.assertEqual(incomplete.failure.code, "mission_accounting_invalid")
        settled = settle_session_once(
            mission,
            intent,
            result,
            settlement_id="settlement.1",
            reservation_ids=reservation_ids,
        )
        self.assertTrue(settled.ok, settled.failure)
        self.assertEqual(settled.value.document["missions"][0]["control_revision"], 3)
        self.assertEqual(settled.value.document["sessions"][0]["control_revision"], 2)
        self.assertEqual(settled.metrics["mission_control_revision_before"], 2)
        self.assertEqual(settled.metrics["mission_control_revision_after"], 3)
        again = settle_session_once(
            settled.value,
            intent,
            result,
            settlement_id="settlement.2",
            reservation_ids=reservation_ids,
        )
        self.assertFalse(again.ok)
        self.assertEqual(again.failure.code, "mission_settlement_conflict")
        self.assertEqual(settled.value.document["missions"][0]["control_revision"], 3)

        late = validate_attempt_result_envelope(
            result_document(late=True), repo_root=REPO_ROOT, intent=intent
        ).value
        rejected = settle_session_once(
            mission,
            intent,
            late,
            settlement_id="settlement.late",
            reservation_ids=reservation_ids,
        )
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "attempt_settlement_invalid")

        stale_document = intent_document()
        stale_document["control_revision"] = 1
        stale_document["semantic_intent_sha256"] = session_semantic_intent_digest(stale_document)
        stale_intent = validate_session_execution_intent(
            stale_document, repo_root=REPO_ROOT
        ).value
        stale_result_document = result_document()
        stale_result_document["semantic_intent_sha256"] = stale_document["semantic_intent_sha256"]
        stale_result = validate_attempt_result_envelope(
            stale_result_document, repo_root=REPO_ROOT, intent=stale_intent
        ).value
        rejected = settle_session_once(
            mission,
            stale_intent,
            stale_result,
            settlement_id="settlement.stale",
            reservation_ids=reservation_ids,
        )
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "attempt_settlement_stale")

    def test_settlement_transition_binds_exact_derived_before_and_after_states(self) -> None:
        intent = validate_session_execution_intent(
            intent_document(), repo_root=REPO_ROOT
        ).value
        result = validate_attempt_result_envelope(
            result_document(), repo_root=REPO_ROOT, intent=intent
        ).value
        before = validate_mission_bundle(mission_bundle_document()).value
        reservation_ids = tuple(
            item["reservation_id"] for item in before.document["reservations"]
        )
        bound = append_workstation_attempt_reference(before, intent, result).value
        after = settle_session_once(
            bound,
            intent,
            result,
            settlement_id="settlement.1",
            reservation_ids=reservation_ids,
        ).value

        issued = issue_attempt_settlement_transition(
            before,
            after,
            intent,
            result,
            settlement_id="settlement.1",
            reservation_ids=reservation_ids,
        )
        self.assertTrue(issued.ok, issued.failure)
        transition = issued.value
        transition.verify_issued()
        self.assertEqual(transition.before_mission.digest_sha256, before.digest_sha256)
        self.assertEqual(transition.after_mission.digest_sha256, after.digest_sha256)
        self.assertEqual(transition.intent.digest_sha256, intent.digest_sha256)
        self.assertEqual(transition.result.digest_sha256, result.digest_sha256)
        self.assertEqual(transition.adapter_state, "inactive")
        self.assertEqual(transition.mathematical_effect, "none")

        mismatched = issue_attempt_settlement_transition(
            before,
            bound,
            intent,
            result,
            settlement_id="settlement.1",
            reservation_ids=reservation_ids,
        )
        self.assertFalse(mismatched.ok)
        self.assertEqual(
            mismatched.failure.code, "attempt_settlement_transition_mismatch"
        )

    def test_settlement_transition_rejects_construction_replacement_and_tampering(self) -> None:
        intent = validate_session_execution_intent(
            intent_document(), repo_root=REPO_ROOT
        ).value
        result = validate_attempt_result_envelope(
            result_document(), repo_root=REPO_ROOT, intent=intent
        ).value
        before = validate_mission_bundle(mission_bundle_document()).value
        reservation_ids = tuple(
            item["reservation_id"] for item in before.document["reservations"]
        )
        bound = append_workstation_attempt_reference(before, intent, result).value
        after = settle_session_once(
            bound,
            intent,
            result,
            settlement_id="settlement.1",
            reservation_ids=reservation_ids,
        ).value
        transition = issue_attempt_settlement_transition(
            before,
            after,
            intent,
            result,
            settlement_id="settlement.1",
            reservation_ids=reservation_ids,
        ).value

        with self.assertRaises(ValueError):
            AttemptSettlementTransition(
                before_mission=before,
                after_mission=after,
                intent=intent,
                result=result,
                evidence_binding=None,
                settlement_id="settlement.1",
                reservation_ids=reservation_ids,
                transition_sha256=transition.transition_sha256,
            )
        with self.assertRaises(ValueError):
            replace(transition, settlement_id="settlement.forged")
        with self.assertRaises(ValueError):
            replace(transition, _issuer_seal="")

        forged_document = result_document()
        forged_document["unvalidated_source_claim"] = "workstation_control"
        forged_result = ResearchAttemptResultEnvelope(
            forged_document,
            hashlib.sha256(canonical_json_bytes(forged_document)).hexdigest(),
        )
        blocked = issue_attempt_settlement_transition(
            before,
            after,
            intent,
            forged_result,
            settlement_id="settlement.1",
            reservation_ids=reservation_ids,
        )
        self.assertFalse(blocked.ok)
        self.assertEqual(
            blocked.failure.code, "attempt_settlement_transition_invalid"
        )

        object.__setattr__(transition, "settlement_id", "settlement.tampered")
        with self.assertRaises(ValueError):
            transition.verify_issued()

    def test_schema_rejects_embedded_raw_telemetry(self) -> None:
        document = result_document()
        document["raw_measurement_refs"][0]["telemetry"] = {"cpu": [1, 2, 3]}
        errors = list(Draft202012Validator(self.result_schema).iter_errors(document))
        self.assertTrue(errors)
        result = validate_attempt_result_envelope(document, repo_root=REPO_ROOT)
        self.assertFalse(result.ok)


if __name__ == "__main__":
    unittest.main()
