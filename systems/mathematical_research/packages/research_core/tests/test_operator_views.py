from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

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
    build_task_presentation_from_control_snapshot,
    refresh_view_freshness,
)
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_store import (  # noqa: E402
    AuxiliaryTable,
    AuxiliaryWrite,
    RevisionCommandFamily,
    WorkspaceIntegrityError,
    WorkspaceStore,
    _issue_revision_command_authority,
)
from research_core.workspace_commands import (  # noqa: E402
    AlertClass,
    AlertEvent,
    AlertSummaryCode,
    CommandKind,
    CommandTarget,
    prepare_alert_bundle,
    validate_command_against_state,
)
from research_core_test_support import (  # noqa: E402
    operator_command as operator_command_fixture,
    operator_hold as operator_hold_fixture,
    operator_state as operator_state_fixture,
)


DIGEST_A = "a" * 64
DIGEST_B = "b" * 64
SOURCE = SourceRevisionBinding("project:rh", 9, 2, DIGEST_A, DIGEST_B)
NOW = "2026-08-04T18:00:00Z"
EMPTY_RESOURCES = ResourceSummary(())
GOLDEN_FIRST_SCREEN = (
    PACKAGE_ROOT / "tests" / "fixtures" / "research_workspace" / "operator_first_screen_golden.json"
)


def record(record_id: str, kind: SafeRecordKind, status: SafeRecordStatus, digest: str = DIGEST_A) -> SafeViewRecord:
    return SafeViewRecord(record_id, kind, status, digest)


def alert(alert_class: AlertClass, suffix: str, scope: tuple[str, ...] | None = None):
    summary = {
        AlertClass.A1: AlertSummaryCode.CANDIDATE_REVIEW_REQUIRED,
        AlertClass.A2: AlertSummaryCode.INTEGRITY_RECONCILIATION_REQUIRED,
        AlertClass.B: AlertSummaryCode.OWNER_DECISION_REQUIRED,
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
    def test_golden_first_screen_answers_all_locked_operator_questions(self) -> None:
        expected = json.loads(GOLDEN_FIRST_SCREEN.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as temporary:
            paths = WorkspacePaths.from_root(Path(temporary) / "workspace")
            authority = {
                "source_class": "synthetic_fixture",
                "canonical_state_sha256": DIGEST_A,
                "canonical_schema_version": 2,
            }
            store = WorkspaceStore.initialize(
                paths,
                project_id="riemann_hypothesis",
                canonical_authority=authority,
                actor="fixture-author",
            )
            metadata = store.read_metadata()
            lease = store.claim_writer(
                owner="coordinator",
                creation_basis="operator-view-fixture",
                expected_project_commit=int(metadata["current_project_commit"]),
                expected_root_digest=str(metadata["current_root_digest"]),
                expected_canonical_authority_digest=str(
                    metadata["canonical_authority_digest"]
                ),
            )
            command = operator_command_fixture(
                CommandKind.ACKNOWLEDGE_ALERT,
                writer_epoch=lease.epoch,
                expected_project_commit=int(metadata["current_project_commit"]),
                expected_root_digest=str(metadata["current_root_digest"]),
                canonical_authority_digest=str(
                    metadata["canonical_authority_digest"]
                ),
                payload={"alert_id": "alert:A1:claimed-chain"},
                target=CommandTarget("alert", "alert:A1:claimed-chain", 1),
            )
            open_hold = operator_hold_fixture(
                AlertClass.A1,
                "claimed-chain",
                ("mission:M1",),
            )
            validation = validate_command_against_state(
                command,
                state=operator_state_fixture(
                    holds=(open_hold,),
                    current_targets=(command.target, open_hold.target),
                    writer_epoch=lease.epoch,
                    project_commit=int(metadata["current_project_commit"]),
                    root_digest=str(metadata["current_root_digest"]),
                    canonical_authority_digest=str(
                        metadata["canonical_authority_digest"]
                    ),
                ),
            )
            self.assertTrue(validation.accepted)
            claimed_chain_alert = prepare_alert_bundle(
                AlertEvent(
                    alert_id=command.payload["alert_id"],
                    alert_class=AlertClass.A1,
                    project_id=store.project_id,
                    trigger_digest=DIGEST_A,
                    scope=("mission:M1",),
                    summary_code=AlertSummaryCode.CANDIDATE_REVIEW_REQUIRED,
                    closure_digest=DIGEST_B,
                )
            )
            source = claimed_chain_alert
            auxiliary_writes = (
                AuxiliaryWrite(
                    AuxiliaryTable.ALERT_EVENT,
                    {
                        "alert_id": claimed_chain_alert.event.alert_id,
                        "severity": claimed_chain_alert.event.alert_class.value,
                        "summary_json": {
                            "summary_code": claimed_chain_alert.event.summary_code.value,
                            "trigger_digest": claimed_chain_alert.event.trigger_digest,
                            "closure_digest": claimed_chain_alert.event.closure_digest,
                        },
                    },
                ),
                AuxiliaryWrite(
                    AuxiliaryTable.ALERT_SCOPE,
                    {
                        "alert_id": claimed_chain_alert.event.alert_id,
                        "ordinal": 0,
                        "scope_kind": "typed_reference",
                        "scope_id": "mission:M1",
                    },
                ),
                AuxiliaryWrite(
                    AuxiliaryTable.ALERT_DELIVERY_INTENT,
                    {
                        "delivery_intent_id": (
                            claimed_chain_alert.delivery_intent.delivery_intent_id
                        ),
                        "alert_id": claimed_chain_alert.event.alert_id,
                        "transport_kind": "task_only",
                    },
                ),
                AuxiliaryWrite(
                    AuxiliaryTable.HOLD,
                    {
                        "hold_id": claimed_chain_alert.hold.hold_id,
                        "alert_id": claimed_chain_alert.event.alert_id,
                        "exact_scope_json": ["mission:M1"],
                        "lifecycle": "open",
                    },
                ),
            )
            command_id = "command:persist-alert:claimed-chain"
            command_kind = "persist_alert_bundle"
            request = {
                "alert_bundle_digest": hashlib.sha256(
                    canonical_json_bytes(claimed_chain_alert.to_mapping())
                ).hexdigest()
            }
            authority_token = _issue_revision_command_authority(
                family=RevisionCommandFamily.OPERATOR,
                source=source,
                project_id=store.project_id,
                root_identity=store.paths.root_identity,
                command_id=command_id,
                actor="coordinator",
                command_kind=command_kind,
                request=request,
                writes=(),
                auxiliary_writes=auxiliary_writes,
                result={"accepted": True, "canonical_effect": "none"},
                expected_project_commit=int(metadata["current_project_commit"]),
                expected_root_digest=str(metadata["current_root_digest"]),
                expected_canonical_authority_digest=str(
                    metadata["canonical_authority_digest"]
                ),
            )
            store.apply_revision_command(
                lease=lease,
                command_authority=authority_token,
                command_id=command_id,
                actor="coordinator",
                command_kind=command_kind,
                request=request,
                writes=(),
                auxiliary_writes=auxiliary_writes,
                result={"accepted": True, "canonical_effect": "none"},
                expected_project_commit=int(metadata["current_project_commit"]),
                expected_root_digest=str(metadata["current_root_digest"]),
                expected_canonical_authority_digest=str(
                    metadata["canonical_authority_digest"]
                ),
            )
            snapshot = store.read_operator_control_snapshot()
            after = store.read_metadata()
            source_revisions = SourceRevisionBinding(
                store.project_id,
                snapshot.project_commit,
                lease.epoch,
                snapshot.root_digest,
                str(after["canonical_authority_digest"]),
            )
            before_adapter = store.read_metadata()
            packet = build_task_presentation_from_control_snapshot(
                snapshot=snapshot,
                source_revisions=source_revisions,
                generated_at=NOW,
                proof_status=ProofStatusBinding(
                    RHProofStatus.INCOMPLETE,
                    str(after["canonical_authority_digest"]),
                ),
            ).to_mapping()
            self.assertEqual(store.read_metadata(), before_adapter)
            self.assertEqual(
                packet,
                build_task_presentation_from_control_snapshot(
                    snapshot=snapshot,
                    source_revisions=source_revisions,
                    generated_at=NOW,
                    proof_status=ProofStatusBinding(
                        RHProofStatus.INCOMPLETE,
                        str(after["canonical_authority_digest"]),
                    ),
                ).to_mapping(),
            )
            with self.assertRaisesRegex(ValueError, "not bound"):
                build_task_presentation_from_control_snapshot(
                    snapshot=snapshot,
                    source_revisions=replace(
                        source_revisions,
                        project_commit=source_revisions.project_commit + 1,
                    ),
                    generated_at=NOW,
                    proof_status=ProofStatusBinding(
                        RHProofStatus.INCOMPLETE,
                        str(after["canonical_authority_digest"]),
                    ),
                )
            with self.assertRaisesRegex(
                WorkspaceIntegrityError,
                "not issued by this store process",
            ):
                build_task_presentation_from_control_snapshot(
                    snapshot=replace(
                        snapshot,
                        delivery_intents=(
                            {
                                **dict(snapshot.delivery_intents[0]),
                                "transport_kind": "email",
                            },
                        ),
                    ),
                    source_revisions=source_revisions,
                    generated_at=NOW,
                    proof_status=ProofStatusBinding(
                        RHProofStatus.INCOMPLETE,
                        str(after["canonical_authority_digest"]),
                    ),
                )
            for stale_binding in (
                replace(source_revisions, project_id="riemann_hypothesis.other"),
                replace(
                    source_revisions,
                    canonical_authority_digest="0" * 64,
                ),
                replace(source_revisions, writer_epoch=source_revisions.writer_epoch + 1),
            ):
                with self.assertRaisesRegex(ValueError, "not bound|writer epoch"):
                    build_task_presentation_from_control_snapshot(
                        snapshot=snapshot,
                        source_revisions=stale_binding,
                        generated_at=NOW,
                        proof_status=ProofStatusBinding(
                            RHProofStatus.INCOMPLETE,
                            str(after["canonical_authority_digest"]),
                        ),
                    )
            with self.assertRaisesRegex(ValueError, "authority differ"):
                build_task_presentation_from_control_snapshot(
                    snapshot=snapshot,
                    source_revisions=source_revisions,
                    generated_at=NOW,
                    proof_status=ProofStatusBinding(
                        RHProofStatus.INCOMPLETE,
                        "0" * 64,
                    ),
                )
        views = {item["kind"]: item for item in packet["views"]}

        def resolve(path):
            value = views[path[0]]
            for part in path[1:]:
                value = value[part] if isinstance(part, str) else value[part]
            return value

        observed = {
            item["question_id"]: resolve(item["answer_path"])
            for item in expected["questions"]
        }
        self.assertEqual(
            observed,
            {item["question_id"]: item["expected"] for item in expected["questions"]},
        )
        self.assertEqual(tuple(views), ("now", "attention"))
        self.assertEqual(packet["channel"], "task_only")
        self.assertFalse(packet["external_delivery_authorized"])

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
