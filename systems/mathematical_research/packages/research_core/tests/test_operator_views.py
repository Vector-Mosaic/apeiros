from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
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
    build_card13_task_presentation_from_store_snapshots,
    build_closeout_view,
    build_digest_view,
    build_drilldown_view,
    build_now_view,
    build_task_presentation_from_control_snapshot,
    refresh_view_freshness,
)
from research_core.card13_contract import Card13ContractDocument  # noqa: E402
from research_core.card13_lifecycle import (  # noqa: E402
    AttemptLifecycle,
    AttemptObservation,
    Card13Action,
    Card13AuthorizationScope,
    Card13LifecycleController,
    Card13LifecycleWorkspacePort,
    Card13Posture,
    CoordinationDispatchScope,
    CoordinationOwner,
    ProviderReconciliation,
    SemanticCoordinationEpoch,
    build_card13_authorization,
    issue_card13_hold_resolution_source,
    issue_card13_reconciliation_alert_source,
    issue_card13_restrictive_alert_source,
)
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_store import (  # noqa: E402
    AuxiliaryTable,
    AuxiliaryWrite,
    RevisionCommandFamily,
    WorkspaceIntegrityError,
    WorkspaceStore,
    _issue_operator_control_snapshot,
    _issue_research_control_store_snapshot,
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
CARD13_INSTANT = datetime(2026, 8, 8, 12, 0, tzinfo=timezone.utc)
GOLDEN_FIRST_SCREEN = (
    PACKAGE_ROOT / "tests" / "fixtures" / "research_workspace" / "operator_first_screen_golden.json"
)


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
    @staticmethod
    def _digest(label: str) -> str:
        return hashlib.sha256(label.encode("utf-8")).hexdigest()

    def _card13_pre_alert_snapshot(self, root: Path):
        campaign = SemanticCoordinationEpoch(
            epoch_id="epoch.campaign.view.41",
            sequence=41,
            owner=CoordinationOwner.CAMPAIGN,
            dispatch_scope=CoordinationDispatchScope.CAMPAIGN_INCUMBENT,
        )
        shadow = SemanticCoordinationEpoch(
            epoch_id="epoch.card13.view.42",
            sequence=42,
            owner=CoordinationOwner.SHADOW_QUALIFICATION,
            dispatch_scope=(
                CoordinationDispatchScope.CARD13_PREREGISTERED_ARMS_ONLY
            ),
            predecessor_epoch_id=campaign.epoch_id,
        )
        budget = {"max_cost_usd": 0}
        scope = Card13AuthorizationScope(
            project_id="project.rh",
            operation_id="operation.card13.view",
            source_commit="a" * 40,
            configuration_digest=self._digest("card13-view-configuration"),
            qualification_plan_digest=self._digest("card13-view-plan"),
            provider_id="fake_provider",
            provider_profile="fake-provider.v1",
            budget_digest=hashlib.sha256(canonical_json_bytes(budget)).hexdigest(),
            arm_keys=("case.one::arm.a", "case.one::arm.b"),
        )
        authorization = build_card13_authorization(
            authorization_id="authorization.card13.view",
            task_authorization_ref="task.card13.view",
            scope=scope,
            campaign_epoch=campaign,
            shadow_epoch=shadow,
            issued_at=CARD13_INSTANT,
            expires_at=CARD13_INSTANT + timedelta(hours=4),
        )
        configuration_document = {
            "configuration_sha256": scope.configuration_digest,
            "source_commit": scope.source_commit,
            "source_tree_sha256": self._digest("card13-view-source-tree"),
            "campaign_observation_sha256": self._digest(
                "card13-view-campaign-observation"
            ),
            "provider_id": scope.provider_id,
            "provider_profile": scope.provider_profile,
            "network_policy": "denied",
            "network_allowlist": [],
            "budget_profile": budget,
            "no_effects": {
                "canonical": "none",
                "mathematical": "none",
                "strategy": "none",
                "public": "none",
                "mission_coordination": "inactive",
            },
        }
        configuration = Card13ContractDocument(
            document=configuration_document,
            digest_sha256=hashlib.sha256(
                canonical_json_bytes(configuration_document)
            ).hexdigest(),
        )
        store, lease = WorkspaceStore.initialize_card13_nonsecret_qualification(
            WorkspacePaths.from_root(root / "workspace"),
            project_id=scope.project_id,
            canonical_authority={"source_class": "card13-operator-view-test"},
            actor="card13-view-coordinator",
            authorization=authorization,
            configuration=configuration,
            clock=lambda: CARD13_INSTANT.isoformat().replace("+00:00", "Z"),
        )
        port = Card13LifecycleWorkspacePort(
            store=store,
            lease=lease,
            actor="card13-view-coordinator",
            operation_id=scope.operation_id,
            authorization_digest=authorization.authorization_digest,
        )
        controller = Card13LifecycleController.bootstrap(
            authorization,
            now=CARD13_INSTANT,
            checkpoint_store=port,
        )
        activation = controller.derive_descendant(
            capability_id="capability.card13.view.activate",
            action=Card13Action.ACTIVATE_SHADOW,
            arm_keys=scope.arm_keys,
            issued_at=CARD13_INSTANT,
            expires_at=CARD13_INSTANT + timedelta(hours=3),
        )
        controller.activate_shadow(activation, now=CARD13_INSTANT)
        pause = controller.derive_descendant(
            capability_id="capability.card13.view.pause",
            action=Card13Action.PAUSE,
            arm_keys=scope.arm_keys,
            issued_at=CARD13_INSTANT,
            expires_at=CARD13_INSTANT + timedelta(hours=3),
        )
        consumed = controller._consume(  # noqa: SLF001 - exact pre-D fault boundary
            pause,
            expected_action=Card13Action.PAUSE,
            now=CARD13_INSTANT,
        )
        # Persist the crash-safe fence checkpoint but deliberately stop before
        # the separate class-D alert transaction.
        controller._begin_fence(  # noqa: SLF001 - exact pre-D fault boundary
            reason="pause",
            target=Card13Posture.PAUSED,
            capability=pause,
            consumed_capability_digests=consumed,
            now=CARD13_INSTANT,
        )
        return (
            store,
            lease,
            authorization,
            port,
            controller,
            store.read_research_control_snapshot(),
        )

    @staticmethod
    def _reissue_card13_research_snapshot(snapshot, **lifecycle_updates):
        """Issue a presentation-layer fixture without bypassing production reads.

        The lifecycle/store suites own transition persistence.  This focused
        view test changes only the already-validated head packet so it can
        exercise the post-D and impossible-marker presentation branches.
        """

        heads = [deep_thaw(item) for item in snapshot.card13_lifecycle_heads]
        lifecycle = heads[0]["snapshot"]
        lifecycle.update(lifecycle_updates)
        heads[0]["snapshot_sha256"] = hashlib.sha256(
            canonical_json_bytes(lifecycle)
        ).hexdigest()
        heads[0]["record_sha256"] = hashlib.sha256(
            canonical_json_bytes(
                {
                    "view_fixture": "card13-lifecycle-head",
                    "snapshot_sha256": heads[0]["snapshot_sha256"],
                }
            )
        ).hexdigest()
        return _issue_research_control_store_snapshot(
            project_id=snapshot.project_id,
            project_commit=snapshot.project_commit,
            root_digest=snapshot.root_digest,
            canonical_authority_digest=snapshot.canonical_authority_digest,
            current_writer_epoch=snapshot.current_writer_epoch,
            writer_epoch_high_watermark=snapshot.writer_epoch_high_watermark,
            mission_bundle_sha256=snapshot.mission_bundle_sha256,
            card13_lifecycle_heads=tuple(heads),
            card13_shadow_activation_quiescent=(
                snapshot.card13_shadow_activation_quiescent
            ),
            effective_coordination_owner=snapshot.effective_coordination_owner,
            source_snapshot=snapshot.source_snapshot,
            projection=snapshot.projection,
            adapter_state=snapshot.adapter_state,
            mathematical_effect=snapshot.mathematical_effect,
        )

    def test_card13_paired_view_exposes_restrictive_state_and_persisted_attention(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store, lease, authorization, port, controller, pre_alert = (
                self._card13_pre_alert_snapshot(Path(temporary))
            )
            proof_status = ProofStatusBinding(
                RHProofStatus.INCOMPLETE,
                pre_alert.canonical_authority_digest,
            )
            pre_packet = build_card13_task_presentation_from_store_snapshots(
                research_control_snapshot=pre_alert,
                operator_control_snapshot=store.read_operator_control_snapshot(),
                generated_at=NOW,
                proof_status=proof_status,
            )
            pre_control = pre_packet.views[0].payload["card13_control"]
            self.assertEqual(pre_control["operation_id"], "operation.card13.view")
            self.assertEqual(pre_control["posture"], "recovery_blocked")
            self.assertEqual(
                pre_control["state_sequence"], controller.snapshot.state_sequence
            )
            self.assertFalse(pre_control["launch_allowed"])
            self.assertEqual(pre_control["pending_reason"], "pause")
            self.assertEqual(pre_control["provider_fence_generation"], 1)
            self.assertFalse(pre_control["revoked"])
            self.assertEqual(pre_control["allowed_arm_count"], 2)
            self.assertEqual(pre_control["dispatched_arm_count"], 0)
            self.assertEqual(
                pre_control["effective_coordination_owner"],
                "card13_shadow_qualification",
            )
            self.assertTrue(pre_control["restrictive_alert_required"])
            self.assertFalse(pre_control["restrictive_alert_durable"])
            self.assertEqual(pre_packet.channel, "task_only")
            self.assertFalse(pre_packet.external_delivery_authorized)

            required_digest = (
                controller.snapshot.required_restrictive_alert_bundle_digest
            )
            self.assertIsNotNone(required_digest)
            restrictive_source = issue_card13_restrictive_alert_source(
                authorization=authorization,
                checkpoint=port.load(),
                writer_epoch=lease.epoch,
            )
            store.persist_card13_lifecycle_alert(
                lease=lease,
                source=restrictive_source,
                actor="card13-view-coordinator",
            )
            controller._commit(  # noqa: SLF001 - exact post-D marker boundary
                replace(
                    controller.snapshot,
                    persisted_restrictive_alert_bundle_digest=required_digest,
                ),
                transition="restrictive_alert_persisted:" + required_digest,
                now=CARD13_INSTANT,
            )
            nonclear = ProviderReconciliation(
                operation_id=authorization.scope.operation_id,
                fence_generation=controller.snapshot.provider_fence_generation,
                attempts=(
                    AttemptObservation(
                        attempt_id="attempt.card13.view.unbound",
                        arm_key="case.one::arm.a",
                        lifecycle=AttemptLifecycle.RUNNING,
                        evidence_only=True,
                    ),
                ),
            )
            a2_source = issue_card13_reconciliation_alert_source(
                authorization=authorization,
                checkpoint=port.load(),
                writer_epoch=lease.epoch,
                reconciliation=nonclear,
            )
            store.persist_card13_lifecycle_alert(
                lease=lease,
                source=a2_source,
                actor="card13-view-coordinator",
            )
            post_alert = store.read_research_control_snapshot()
            open_operator = store.read_operator_control_snapshot()
            post_packet = build_card13_task_presentation_from_store_snapshots(
                research_control_snapshot=post_alert,
                operator_control_snapshot=open_operator,
                generated_at=NOW,
                proof_status=proof_status,
            )
            post_control = post_packet.views[0].payload["card13_control"]
            self.assertTrue(post_control["restrictive_alert_required"])
            self.assertTrue(post_control["restrictive_alert_durable"])
            self.assertNotIn(
                required_digest,
                canonical_json_bytes(post_packet.to_mapping()).decode("utf-8"),
            )
            self.assertIn("D", {item["severity"] for item in open_operator.alerts})
            attention = post_packet.views[1].payload
            self.assertEqual(
                [item["alert_class"] for item in attention["urgent"]],
                ["A2"],
            )
            self.assertNotIn("diagnostic_recorded", str(attention))
            self.assertEqual(post_packet.channel, "task_only")
            self.assertFalse(post_packet.external_delivery_authorized)

            reconcile = controller.derive_descendant(
                capability_id="capability.card13.view.reconcile",
                action=Card13Action.RECONCILE,
                arm_keys=controller.snapshot.allowed_arm_keys,
                issued_at=CARD13_INSTANT,
                expires_at=CARD13_INSTANT + timedelta(hours=3),
            )
            consumed = controller._consume(  # noqa: SLF001 - resolution seam
                reconcile,
                expected_action=Card13Action.RECONCILE,
                now=CARD13_INSTANT,
            )
            controller._commit(  # noqa: SLF001 - resolution authorization seam
                replace(
                    controller.snapshot,
                    consumed_capability_digests=consumed,
                    reconciliation_authorization_capability_digest=(
                        reconcile.capability_digest
                    ),
                ),
                transition="provider_reconcile_authorized",
                capability=reconcile,
                now=CARD13_INSTANT,
            )
            resolution_source = issue_card13_hold_resolution_source(
                authorization=authorization,
                checkpoint=port.load(),
                writer_epoch=lease.epoch,
                reconciliation=ProviderReconciliation(
                    operation_id=authorization.scope.operation_id,
                    fence_generation=controller.snapshot.provider_fence_generation,
                    attempts=(
                        AttemptObservation(
                            attempt_id="attempt.card13.view.unbound",
                            arm_key="case.one::arm.a",
                            lifecycle=AttemptLifecycle.FENCED,
                            evidence_only=True,
                        ),
                    ),
                ),
                alert_id=a2_source.bundle.event.alert_id,
                hold_id=a2_source.bundle.hold.hold_id,
                target_scope=a2_source.bundle.hold.scope,
                closure_digest=a2_source.bundle.hold.closure_digest,
            )
            store.resolve_card13_lifecycle_a2_hold(
                lease=lease,
                source=resolution_source,
                actor="card13-view-coordinator",
            )
            resolved_research = store.read_research_control_snapshot()
            resolved_packet = build_card13_task_presentation_from_store_snapshots(
                research_control_snapshot=resolved_research,
                operator_control_snapshot=store.read_operator_control_snapshot(),
                generated_at=NOW,
                proof_status=proof_status,
            )
            self.assertEqual(resolved_packet.views[1].payload["urgent"], ())
            self.assertEqual(resolved_packet.views[1].payload["unbatched"], ())

    def test_card13_paired_view_rejects_every_store_revision_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store, _lease, _authorization, _port, _controller, research = (
                self._card13_pre_alert_snapshot(Path(temporary))
            )
            operator = store.read_operator_control_snapshot()
            proof_status = ProofStatusBinding(
                RHProofStatus.INCOMPLETE,
                research.canonical_authority_digest,
            )
            mismatch_values = {
                "project_id": "project.rh.other",
                "project_commit": operator.project_commit + 1,
                "root_digest": "0" * 64,
                "canonical_authority_digest": "1" * 64,
                "current_writer_epoch": None,
                "writer_epoch_high_watermark": (
                    operator.writer_epoch_high_watermark + 1
                ),
            }
            for field_name, changed_value in mismatch_values.items():
                values = deep_thaw(operator.to_mapping())
                values[field_name] = changed_value
                changed = _issue_operator_control_snapshot(**values)
                with self.subTest(field_name=field_name), self.assertRaisesRegex(
                    ValueError,
                    field_name,
                ):
                    build_card13_task_presentation_from_store_snapshots(
                        research_control_snapshot=research,
                        operator_control_snapshot=changed,
                        generated_at=NOW,
                        proof_status=proof_status,
                    )

    def test_card13_paired_view_requires_one_head_and_valid_alert_markers(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store, _lease, _authorization, _port, controller, research = (
                self._card13_pre_alert_snapshot(Path(temporary))
            )
            proof_status = ProofStatusBinding(
                RHProofStatus.INCOMPLETE,
                research.canonical_authority_digest,
            )
            operator = store.read_operator_control_snapshot()
            no_head = _issue_research_control_store_snapshot(
                project_id=research.project_id,
                project_commit=research.project_commit,
                root_digest=research.root_digest,
                canonical_authority_digest=research.canonical_authority_digest,
                current_writer_epoch=research.current_writer_epoch,
                writer_epoch_high_watermark=research.writer_epoch_high_watermark,
                mission_bundle_sha256=research.mission_bundle_sha256,
                card13_lifecycle_heads=(),
                card13_shadow_activation_quiescent=True,
                effective_coordination_owner="card13_nonsecret_campaign_premise",
                source_snapshot=research.source_snapshot,
                projection=research.projection,
                adapter_state=research.adapter_state,
                mathematical_effect=research.mathematical_effect,
            )
            with self.assertRaisesRegex(ValueError, "one exact lifecycle head"):
                build_card13_task_presentation_from_store_snapshots(
                    research_control_snapshot=no_head,
                    operator_control_snapshot=operator,
                    generated_at=NOW,
                    proof_status=proof_status,
                )

            required_digest = (
                controller.snapshot.required_restrictive_alert_bundle_digest
            )
            self.assertIsNotNone(required_digest)
            impossible_durable = self._reissue_card13_research_snapshot(
                research,
                required_restrictive_alert_bundle_digest=None,
                persisted_restrictive_alert_bundle_digest=required_digest,
            )
            with self.assertRaisesRegex(ValueError, "marker is impossible"):
                build_card13_task_presentation_from_store_snapshots(
                    research_control_snapshot=impossible_durable,
                    operator_control_snapshot=operator,
                    generated_at=NOW,
                    proof_status=proof_status,
                )
            impossible_pending = self._reissue_card13_research_snapshot(
                research,
                pending_fence_reason=None,
            )
            with self.assertRaisesRegex(ValueError, "pending state disagree"):
                build_card13_task_presentation_from_store_snapshots(
                    research_control_snapshot=impossible_pending,
                    operator_control_snapshot=operator,
                    generated_at=NOW,
                    proof_status=proof_status,
                )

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
