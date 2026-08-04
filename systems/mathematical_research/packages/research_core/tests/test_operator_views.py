from __future__ import annotations

import sys
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.operator_views import (  # noqa: E402
    MissionDisposition,
    OperatorView,
    ProofStatusBinding,
    RHProofStatus,
    RecommendedAction,
    ResourceKind,
    ResourceSummary,
    SafeRecordKind,
    SafeRecordStatus,
    SafeViewRecord,
    SessionFunction,
    SourceRevisionBinding,
    TaskPresentationPacket,
    ViewKind,
    build_attention_view,
    build_closeout_view,
    build_digest_view,
    build_drilldown_view,
    build_now_view,
    refresh_view_freshness,
)
from research_core.workspace_commands import (  # noqa: E402
    AlertClass,
    AlertEvent,
    AlertSummaryCode,
    prepare_alert_bundle,
)


DIGEST_A = "a" * 64
DIGEST_B = "b" * 64
SOURCE = SourceRevisionBinding("project:rh", 9, 2, DIGEST_A, DIGEST_B)
NOW = "2026-08-04T18:00:00Z"
EMPTY_RESOURCES = ResourceSummary(())


def record(record_id: str, kind: SafeRecordKind, status: SafeRecordStatus, digest: str = DIGEST_A) -> SafeViewRecord:
    return SafeViewRecord(record_id, kind, status, digest)


def alert(alert_class: AlertClass, suffix: str, scope: tuple[str, ...] | None = None):
    summary = {
        AlertClass.A1: AlertSummaryCode.CANDIDATE_REVIEW_REQUIRED,
        AlertClass.A2: AlertSummaryCode.INTEGRITY_RECONCILIATION_REQUIRED,
        AlertClass.B: AlertSummaryCode.HUMAN_OPTION_REQUIRED,
        AlertClass.C: AlertSummaryCode.RESEARCH_UPDATE_AVAILABLE,
        AlertClass.D: AlertSummaryCode.DIAGNOSTIC_RECORDED,
    }[alert_class]
    return prepare_alert_bundle(
        AlertEvent(
            alert_id=f"alert:{alert_class.value}:{suffix}",
            alert_class=alert_class,
            project_id="project:rh",
            trigger_digest=DIGEST_A,
            scope=scope or (f"scope:{suffix}",),
            summary_code=summary,
            closure_digest=(DIGEST_B if alert_class in {AlertClass.A1, AlertClass.A2, AlertClass.B} else None),
        )
    )


class OperatorViewTests(unittest.TestCase):
    def test_now_view_is_deterministic_typed_and_proof_status_source_bound(self) -> None:
        kwargs = dict(
            source_revisions=SOURCE,
            generated_at=NOW,
            mission=record("mission:M1", SafeRecordKind.MISSION, SafeRecordStatus.ACTIVE),
            current_question=record("question:Q1", SafeRecordKind.QUESTION, SafeRecordStatus.OPEN),
            active_session_functions=(SessionFunction.DERIVE, SessionFunction.ATTACK),
            meaningful_change=record("change:C1", SafeRecordKind.CHANGE, SafeRecordStatus.CHANGED),
            alert_state=AlertClass.C,
            consumption=ResourceSummary(((ResourceKind.TOKENS, 10),)),
            ceiling=ResourceSummary(((ResourceKind.TOKENS, 100),)),
            checkpoint=record("checkpoint:one", SafeRecordKind.CHECKPOINT, SafeRecordStatus.CURRENT),
            proof_status=ProofStatusBinding(RHProofStatus.INCOMPLETE, DIGEST_B),
        )
        first = build_now_view(**kwargs)
        second = build_now_view(**kwargs)
        self.assertEqual(first.digest_sha256, second.digest_sha256)
        self.assertEqual(first.payload["proof_status"]["status_literal"], "rh_proof_incomplete")
        self.assertEqual(first.authority_class, "derived_read_only")
        self.assertEqual(first.mathematical_effect, "none")
        with self.assertRaisesRegex(ValueError, "not bound"):
            build_now_view(**dict(kwargs, proof_status=ProofStatusBinding(RHProofStatus.INCOMPLETE, DIGEST_A)))
        with self.assertRaises(TypeError):
            build_now_view(**dict(kwargs, proof_status="incomplete"))

    def test_attention_models_a2_contamination_before_a1_b_c_and_excludes_d(self) -> None:
        shared = ("candidate:C1",)
        view = build_attention_view(
            source_revisions=SOURCE,
            generated_at=NOW,
            open_alerts=(
                alert(AlertClass.D, "d"),
                alert(AlertClass.C, "c"),
                alert(AlertClass.B, "b"),
                alert(AlertClass.A1, "a", shared),
                alert(AlertClass.A2, "e", shared),
            ),
        )
        self.assertEqual([item["alert_class"] for item in view.payload["urgent"]], ["A2", "A1", "B"])
        a1 = view.payload["urgent"][1]
        self.assertEqual(a1["blocked_by_a2_alert_ids"], ("alert:A2:e",))
        self.assertEqual([item["alert_class"] for item in view.payload["unbatched"]], ["C"])
        self.assertNotIn("D", str(view.payload))

    def test_digest_accepts_only_typed_status_correct_records_and_one_action(self) -> None:
        view = build_digest_view(
            source_revisions=SOURCE,
            generated_at=NOW,
            survivors=(record("candidate:C1", SafeRecordKind.CANDIDATE, SafeRecordStatus.SURVIVED),),
            falsifiers=(),
            dormant=(),
            no_inference=(record("attempt:A1", SafeRecordKind.ATTEMPT, SafeRecordStatus.NO_INFERENCE),),
            resources=EMPTY_RESOURCES,
            recommended_next_action=RecommendedAction.INDEPENDENT_REDERIVATION,
        )
        self.assertEqual(view.payload["recommended_next_actions"], ("independent_rederivation",))
        with self.assertRaises(TypeError):
            build_digest_view(
                source_revisions=SOURCE, generated_at=NOW, survivors=(), falsifiers=(), dormant=(), no_inference=(),
                resources=EMPTY_RESOURCES, recommended_next_action="prove it",
            )
        with self.assertRaisesRegex(ValueError, "status survived"):
            build_digest_view(
                source_revisions=SOURCE, generated_at=NOW,
                survivors=(record("candidate:C1", SafeRecordKind.CANDIDATE, SafeRecordStatus.ACTIVE),),
                falsifiers=(), dormant=(), no_inference=(), resources=EMPTY_RESOURCES,
                recommended_next_action=RecommendedAction.PAUSE_SUBTREE,
            )

    def test_stale_view_is_detected_from_full_typed_source_binding(self) -> None:
        view = build_digest_view(
            source_revisions=SOURCE, generated_at=NOW, survivors=(), falsifiers=(), dormant=(), no_inference=(),
            resources=EMPTY_RESOURCES, recommended_next_action=RecommendedAction.PAUSE_SUBTREE,
        )
        self.assertEqual(refresh_view_freshness(view, SOURCE).freshness, "current")
        advanced = SourceRevisionBinding("project:rh", 10, 2, DIGEST_A, DIGEST_B)
        self.assertEqual(refresh_view_freshness(view, advanced).freshness, "stale")

    def test_direct_payload_rejects_normalized_sensitive_and_truth_claim_fields(self) -> None:
        for bad in (
            {"Proof-Probability": 0.5},
            {"nested": {"safe_summary": "caller bytes"}},
            {"settlement": {"mathematical_effect": "proved"}},
            {"nested": {"canonicalEffect": "changed"}},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                OperatorView(ViewKind.NOW, SOURCE, NOW, "safe", "current", bad)

    def test_closeout_nested_records_cannot_contradict_outer_neutrality(self) -> None:
        view = build_closeout_view(
            source_revisions=SOURCE,
            generated_at=NOW,
            mission_disposition=MissionDisposition.CLOSED_NO_RESULT,
            session_settlements=(record("session:S1", SafeRecordKind.SESSION_SETTLEMENT, SafeRecordStatus.SETTLED),),
            retained_candidates=(record("candidate:C1", SafeRecordKind.CANDIDATE, SafeRecordStatus.RETAINED),),
            retained_branches=(record("branch:B1", SafeRecordKind.BRANCH, SafeRecordStatus.RETAINED),),
            unresolved_holds=(),
        )
        self.assertEqual(view.payload["mathematical_effect"], "none")
        self.assertEqual(view.payload["canonical_effect"], "none")
        with self.assertRaises(TypeError):
            build_closeout_view(
                source_revisions=SOURCE, generated_at=NOW, mission_disposition="proved",
                session_settlements=(), retained_candidates=(), retained_branches=(), unresolved_holds=(),
            )

    def test_drilldown_is_closed_typed_and_task_packet_cannot_externalize(self) -> None:
        view = build_drilldown_view(
            source_revisions=SOURCE,
            generated_at=NOW,
            drilldown_kind="candidate_genealogy",
            records=(record("candidate:C1", SafeRecordKind.CANDIDATE, SafeRecordStatus.ACTIVE),),
        )
        packet = TaskPresentationPacket((view,))
        self.assertEqual(packet.channel, "task_only")
        self.assertEqual(len(packet.digest_sha256), 64)
        with self.assertRaisesRegex(ValueError, "unsupported"):
            build_drilldown_view(source_revisions=SOURCE, generated_at=NOW, drilldown_kind="publish", records=())
        with self.assertRaises(TypeError):
            build_drilldown_view(
                source_revisions=SOURCE, generated_at=NOW, drilldown_kind="mathematical_audit",
                records=({"candidate_proof_bytes": "sensitive derivation"},),
            )
        with self.assertRaisesRegex(ValueError, "external"):
            TaskPresentationPacket((view,), channel="email")


if __name__ == "__main__":
    unittest.main()
