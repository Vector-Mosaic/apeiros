from __future__ import annotations

import hashlib
import sqlite3
import stat
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
WORKSTATION_PACKAGES = Path(__file__).resolve().parents[5] / "systems" / "workstation_control" / "packages"
REPO_ROOT = Path(__file__).resolve().parents[5]
for value in (PACKAGE_ROOT, WORKSTATION_PACKAGES, Path(__file__).resolve().parent):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from research_attempt_adapter import (  # noqa: E402
    AttemptState,
    FakeSourceVerifier,
    InjectedCrash,
    OutputArtifact,
    ProviderObservation,
    ProviderState,
    ResearchAttemptAdapter,
    sha256_file,
)
from research_core.mission_attempt_runtime import (  # noqa: E402
    MissionAttemptExecutionConfiguration,
    MissionAttemptRuntimeError,
    build_mission_session_execution_intent,
    dispatch_prepared_mission_session_attempt,
    prepare_mission_session_attempt,
    reconcile_mission_session_attempt,
    workstation_attempt_intent,
    workstation_execution_fence,
)
from research_core.evidence_store import (  # noqa: E402
    ClosureMember,
    ClosureReference,
    EvidenceCAS,
    EvidenceItemRevision,
    build_closure_manifest,
)
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.attempt_contract import (  # noqa: E402
    AttemptEvidenceBinding,
    issue_attempt_settlement_transition,
    session_semantic_intent_digest,
    validate_attempt_result_envelope,
    validate_frozen_intent_binding,
    validate_session_execution_intent,
)
from research_core.mission_model import (  # noqa: E402
    CURRENT_CUMULATIVE_RESOURCE_KINDS,
    CURRENT_PEAK_RESOURCE_KINDS,
    append_workstation_attempt_reference,
    settle_session_once,
)
from research_core.mission_runtime import (  # noqa: E402
    BranchWorkSessionRequest,
    MissionRuntimeError,
    plan_and_activate_branch_work_session,
)
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.workspace_recovery import (  # noqa: E402
    derive_mission_attempt_recovery_readback,
)
from research_core.workspace_schema import IdentityKind, TypedWorkspaceId  # noqa: E402
from research_core.workspace_store import (  # noqa: E402
    RevisionWrite,
    StaleCommandError,
    WorkspaceIntegrityError,
)
from research_core_test_support import (  # noqa: E402
    StoreBoundMissionSemanticOutputFixture,
    autonomous_loop_compose_store_context,
    autonomous_loop_reload_and_close_semantic_session,
    current_attempt_reservations,
    current_single_attempt_policy,
)


EXECUTION_REQUIREMENTS = {
    "resource_minimum": "hard",
    "tool_minimum": "hard",
    "network_minimum": "hard",
    "sandbox_minimum": "hard",
}




class MissionAttemptRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        fixture = StoreBoundMissionSemanticOutputFixture(self)
        self.fixture = fixture
        self.root = fixture.root
        self.work = fixture.work
        self.output = fixture.output
        self.paths = fixture.paths
        self.authority = deep_thaw(
            fixture.canonical_snapshot.authority_vector.to_mapping()
        )
        self.store = fixture.store
        self.lease = fixture.lease
        self.backend = fixture.backend
        self.provider = fixture.provider
        self.mission = fixture.mission
        self.journal = fixture.journal
        self.source_verifier = FakeSourceVerifier()
        self.adapter = fixture.adapter
        self.configuration = fixture.configuration

    def preconditions(self):
        metadata = self.store.read_metadata()
        return {
            "expected_project_commit": int(metadata["current_project_commit"]),
            "expected_root_digest": str(metadata["current_root_digest"]),
            "expected_canonical_authority_digest": str(
                metadata["canonical_authority_digest"]
            ),
        }

    def make_adapter(self, failure_injector=None):
        return ResearchAttemptAdapter(
            self.journal,
            [self.provider],
            source_verifier=self.source_verifier,
            failure_injector=failure_injector,
        )

    def arrange_success(self) -> None:
        def complete(request) -> None:
            output = Path(request.execution_spec.output_directory) / "result.txt"
            output.write_text("exact provider result\n", encoding="utf-8")
            self.backend.observations[request.attempt_id] = ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{request.attempt_id}",
                state=ProviderState.SUCCEEDED,
                detail_code="fake_succeeded",
                exit_code=0,
                artifacts=(
                    OutputArtifact(
                        name="result",
                        path=str(output),
                        sha256=sha256_file(output),
                        size_bytes=output.stat().st_size,
                        media_type="text/plain",
                        encoding="utf-8",
                    ),
                ),
            )

        self.backend.on_launch = complete

    def prepare_and_dispatch(self, **overrides):
        values = {
            "store": self.store,
            "lease": self.lease,
            "adapter": self.adapter,
            "mission_bundle": self.mission,
            "session_id": "session.1",
            "configuration": self.configuration,
            "repo_root": REPO_ROOT,
        }
        values.update(overrides)
        prepare_mission_session_attempt(**values)
        dispatch_values = {
            key: values[key]
            for key in (
                "store",
                "lease",
                "adapter",
                "mission_bundle",
                "session_id",
                "repo_root",
            )
        }
        if "actor" in values:
            dispatch_values["actor"] = values["actor"]
        return dispatch_prepared_mission_session_attempt(**dispatch_values)

    def test_fresh_success_materializes_ordinary_evidence_before_settlement(self) -> None:
        self.arrange_success()
        with patch.object(
            self.adapter,
            "verify_sealed_artifacts",
            wraps=self.adapter.verify_sealed_artifacts,
        ) as verified:
            outcome = self.prepare_and_dispatch(
                store=self.store,
                lease=self.lease,
                adapter=self.adapter,
                mission_bundle=self.mission,
                session_id="session.1",
                configuration=self.configuration,
                repo_root=REPO_ROOT,
            )
        verified.assert_called_once()
        self.assertEqual(outcome.status, "settled")
        self.assertTrue(outcome.provider_launch_performed)
        self.assertEqual(self.backend.launch_calls, 1)
        snapshot = self.store.read_mission_attempt_snapshot(session_id="session.1")
        self.assertIsNotNone(snapshot.intent)
        self.assertIsNotNone(snapshot.prepared_binding)
        self.assertEqual(len(snapshot.result_receipts), 1)
        result_envelope = snapshot.result_receipts[0]["envelope"]
        self.assertEqual(result_envelope["schema_version"], 5)
        self.assertEqual(result_envelope["branch_id"], "branch.theta")
        self.assertEqual(result_envelope["strategy_id"], "strategy.theta.1")
        self.assertIsNotNone(snapshot.attempt_reference)
        self.assertIsNotNone(snapshot.evidence_binding)
        self.assertIsNotNone(snapshot.settlement)
        self.assertEqual(snapshot.settlement["settlement_contract_version"], 7)
        self.assertEqual(len(snapshot.dispositions), 1)
        self.assertEqual(snapshot.dispositions[0]["action"], "semantic_pending")
        self.assertEqual(
            snapshot.settlement["evidence_binding_id"],
            snapshot.evidence_binding["binding_id"],
        )
        self.assertEqual(
            snapshot.evidence_binding["result_digest"],
            snapshot.result_receipts[0]["envelope_digest"],
        )
        current_mission = self.store.read_mission_runtime_snapshot().mission_bundle
        frozen_intent = validate_session_execution_intent(
            deep_thaw(snapshot.intent["envelope"]),
            repo_root=REPO_ROOT,
        )
        self.assertTrue(frozen_intent.ok, frozen_intent.failure)
        retained = validate_frozen_intent_binding(
            frozen_intent.value,
            current_mission,
        )
        self.assertTrue(retained.ok, retained.failure)
        recovery = derive_mission_attempt_recovery_readback(
            self.store,
            session_id="session.1",
            workstation_journal=self.journal,
        )
        self.assertEqual(recovery.classification, "settled")
        self.assertFalse(recovery.blind_relaunch_permitted)
        self.store.verify_integrity()

    def test_large_complete_packet_reaches_durable_semantic_close(self) -> None:
        session = next(
            item
            for item in self.mission.document["sessions"]
            if item["session_id"] == "session.1"
        )
        self.assertGreater(session["context_packet_byte_length"], 262_144)
        self.fixture.arrange_output(self.fixture.exact_output())
        self.fixture.execute()

        verified, outcome = autonomous_loop_reload_and_close_semantic_session(
            self.fixture,
            session_id="session.1",
            command_id="mission-attempt-runtime.semantic-close",
        )

        self.assertGreater(outcome.project_commit, 0)
        current = self.store.read_mission_runtime_snapshot().mission_bundle
        closed = next(
            item
            for item in current.document["sessions"]
            if item["session_id"] == "session.1"
        )
        self.assertEqual(closed["lifecycle"], "closed")
        self.assertEqual(
            closed["semantic_outcome_binding"]["result_digest"],
            verified.result_digest,
        )
        self.assertEqual(self.backend.launch_calls, 1)
        self.store.verify_integrity()

    def test_closed_current_session_without_contract7_accounting_fails_control_read(
        self,
    ) -> None:
        self.fixture.arrange_output(self.fixture.exact_output())
        self.fixture.execute()
        autonomous_loop_reload_and_close_semantic_session(
            self.fixture,
            session_id="session.1",
            command_id="mission-attempt-runtime.missing-final-accounting",
        )

        connection = sqlite3.connect(self.paths.database)
        try:
            connection.execute(
                "DELETE FROM session_settlement WHERE session_id = ? ",
                ("session.1",),
            )
            connection.commit()
        finally:
            connection.close()

        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "closed current Session lacks Store-owned contract-7 final accounting",
        ):
            self.store.read_mission_runtime_snapshot()

    def test_sealed_cumulative_charge_blocks_next_proposal_after_peak_release(
        self,
    ) -> None:
        self.fixture.arrange_output(self.fixture.exact_output())
        self.fixture.execute()
        autonomous_loop_reload_and_close_semantic_session(
            self.fixture,
            session_id="session.1",
            command_id="mission-attempt-runtime.cumulative-ceiling",
        )

        settled = self.store.read_mission_runtime_snapshot()
        usage = settled.research_control.current_authorization_resource_usage[
            "auth.child.2"
        ]
        for resource_kind in CURRENT_PEAK_RESOURCE_KINDS:
            self.assertEqual(usage[resource_kind], 0)
        for resource_kind in CURRENT_CUMULATIVE_RESOURCE_KINDS:
            self.assertGreater(usage[resource_kind], 0)

        composed = autonomous_loop_compose_store_context(
            store=self.store,
            canonical_snapshot=self.fixture.canonical_snapshot,
            projections=self.fixture.projections,
            topology="branch_work",
            session_id="session.after-settlement.1",
            context_id="context.after-settlement.1",
            semantic_output_kind="research_synthesis_outcome",
            strategy_id="strategy.theta.1",
            program_revision="program.theta@1",
            repo_root=REPO_ROOT,
        )
        before = self.store.read_metadata()
        with self.assertRaises(MissionRuntimeError) as captured:
            plan_and_activate_branch_work_session(
                self.store,
                adapter=self.adapter,
                lease=self.lease,
                canonical_snapshot=self.fixture.canonical_snapshot,
                projections=self.fixture.projections,
                request=BranchWorkSessionRequest(
                    composed_context=composed,
                    resource_reservations=current_attempt_reservations(
                        identity_prefix="reservation.after-settlement",
                        max_output_bytes=self.fixture.max_output_bytes,
                    ),
                    attempt_policy=current_single_attempt_policy(),
                ),
                actor="mission-attempt-runtime-test",
            )
        self.assertEqual(captured.exception.code, "mission_accounting_invalid")
        self.assertIn(
            "attempt_count exceeds the effective authorization ceiling",
            captured.exception.message,
        )
        self.assertEqual(self.store.read_metadata(), before)

    def test_branch_work_v5_intent_forbids_nonowning_input_references(self) -> None:
        intent = build_mission_session_execution_intent(
            self.mission,
            store=self.store,
            session_id="session.1",
            configuration=self.configuration,
            adapter=self.adapter,
            repo_root=REPO_ROOT,
        )
        self.assertEqual(intent.document["schema_version"], 5)
        self.assertEqual(intent.document["result_schema_version"], 5)
        self.assertEqual(intent.document["topology"], "branch_work")
        self.assertEqual(intent.document["input_references"], ())
        self.assertEqual(
            workstation_attempt_intent(intent).binding_schema,
            "wc.research_attempt_intent_binding.v5",
        )

        tampered = deep_thaw(intent.document)
        tampered["input_references"] = [
            {
                "kind": "branch",
                "identity": "branch.theta",
                "revision": 1,
            }
        ]
        tampered["semantic_intent_sha256"] = session_semantic_intent_digest(
            tampered
        )
        rejected = validate_session_execution_intent(tampered, repo_root=REPO_ROOT)
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "attempt_contract_invalid")
        self.assertIn("input_references", rejected.failure.location)

        support = deep_thaw(intent.document)
        support.update(
            {
                "topology": "mission_support",
                "session_function": "strategy_work",
                "branch_id": None,
                "branch_digest": None,
                "branch_revision": None,
                "strategy_id": None,
                "strategy_digest": None,
                "strategy_revision": None,
                "input_references": [
                    {
                        "kind": "branch",
                        "identity": "branch.theta",
                        "revision": 1,
                    }
                ],
            }
        )
        support["semantic_intent_sha256"] = session_semantic_intent_digest(support)
        supported = validate_session_execution_intent(support, repo_root=REPO_ROOT)
        self.assertTrue(supported.ok, supported.failure)
        support["input_references"] = []
        support["semantic_intent_sha256"] = session_semantic_intent_digest(support)
        rejected = validate_session_execution_intent(support, repo_root=REPO_ROOT)
        self.assertFalse(rejected.ok)
        self.assertIn("input_references", rejected.failure.location)

    def test_prompt_authority_is_derived_only_from_the_persisted_session_packet(
        self,
    ) -> None:
        self.assertNotIn(
            "prompt_path",
            MissionAttemptExecutionConfiguration.__dataclass_fields__,
        )
        self.assertNotIn(
            "prompt_digest",
            MissionAttemptExecutionConfiguration.__dataclass_fields__,
        )
        intent = build_mission_session_execution_intent(
            self.mission,
            store=self.store,
            session_id="session.1",
            configuration=self.configuration,
            adapter=self.adapter,
            repo_root=REPO_ROOT,
        )
        session = next(
            item
            for item in self.mission.document["sessions"]
            if item["session_id"] == "session.1"
        )
        expected_path = EvidenceCAS(self.store.paths).path_for_digest(
            session["context_packet_sha256"]
        ).resolve()
        self.assertEqual(intent.document["prompt_digest"], session["context_packet_sha256"])
        self.assertEqual(Path(intent.document["prompt_path"]), expected_path)
        workstation = workstation_attempt_intent(intent)
        self.assertEqual(workstation.prompt_digest, session["context_packet_sha256"])
        self.assertEqual(Path(workstation.prompt_path), expected_path)

        original = expected_path.read_bytes()
        expected_path.chmod(stat.S_IREAD | stat.S_IWRITE)
        expected_path.write_bytes(original + b"\n")
        with self.assertRaises(MissionAttemptRuntimeError) as captured:
            build_mission_session_execution_intent(
                self.mission,
                store=self.store,
                session_id="session.1",
                configuration=self.configuration,
            adapter=self.adapter,
                repo_root=REPO_ROOT,
            )
        self.assertEqual(captured.exception.code, "context_packet_source_invalid")

    def test_v4_result_forbids_partial_branch_strategy_ownership(self) -> None:
        self.arrange_success()
        outcome = self.prepare_and_dispatch()
        snapshot = self.store.read_mission_attempt_snapshot(
            session_id=outcome.session_id
        )
        result = deep_thaw(snapshot.result_receipts[0]["envelope"])
        self.assertEqual(result["schema_version"], 5)
        result["strategy_id"] = None
        rejected = validate_attempt_result_envelope(
            result,
            repo_root=REPO_ROOT,
        )
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "attempt_contract_invalid")
        self.assertIn("branch_id", rejected.failure.location)

    def test_prepare_and_reconcile_never_dispatch_until_deliberate_dispatch(self) -> None:
        self.arrange_success()
        prepared = prepare_mission_session_attempt(
            store=self.store,
            lease=self.lease,
            adapter=self.adapter,
            mission_bundle=self.mission,
            session_id="session.1",
            configuration=self.configuration,
            repo_root=REPO_ROOT,
        )
        self.assertEqual(prepared.status, "prepared")
        self.assertFalse(prepared.provider_launch_performed)
        self.assertEqual(self.backend.launch_calls, 0)

        recovered = reconcile_mission_session_attempt(
            store=self.store,
            lease=self.lease,
            adapter=self.adapter,
            mission_bundle=self.mission,
            session_id="session.1",
            repo_root=REPO_ROOT,
        )
        self.assertEqual(recovered.status, "prepared")
        self.assertFalse(recovered.provider_launch_performed)
        self.assertEqual(self.backend.launch_calls, 0)

        dispatched = dispatch_prepared_mission_session_attempt(
            store=self.store,
            lease=self.lease,
            adapter=self.adapter,
            mission_bundle=self.mission,
            session_id="session.1",
            repo_root=REPO_ROOT,
        )
        self.assertEqual(dispatched.status, "settled")
        self.assertTrue(dispatched.provider_launch_performed)
        self.assertEqual(self.backend.launch_calls, 1)

        # Once the exact Store settlement exists, replay consumes that durable
        # terminal chain.  It must not re-evaluate historical Branch/Strategy
        # revisions, which may have advanced after semantic Session closure.
        with patch(
            "research_core.mission_attempt_runtime.validate_frozen_intent_binding",
            side_effect=AssertionError("settled replay revalidated mutable topology"),
        ):
            replay = dispatch_prepared_mission_session_attempt(
                store=self.store,
                lease=self.lease,
                adapter=self.adapter,
                mission_bundle=self.mission,
                session_id="session.1",
                repo_root=REPO_ROOT,
            )
            reconciled = reconcile_mission_session_attempt(
                store=self.store,
                lease=self.lease,
                adapter=self.adapter,
                mission_bundle=self.mission,
                session_id="session.1",
                repo_root=REPO_ROOT,
            )
        self.assertEqual(replay.status, "settled")
        self.assertFalse(replay.provider_launch_performed)
        self.assertEqual(reconciled.status, "settled")
        self.assertFalse(reconciled.provider_launch_performed)
        self.assertEqual(self.backend.launch_calls, 1)

    def test_artifact_change_between_verification_and_ingestion_blocks_evidence(self) -> None:
        self.arrange_success()
        real_verify = self.adapter.verify_sealed_artifacts

        def verify_then_tamper(attempt_id, artifacts):
            verified = real_verify(attempt_id, artifacts)
            sealed_path = Path(verified[0].path)
            changed = b"wrong provider result!\n"
            self.assertEqual(len(changed), verified[0].size_bytes)
            sealed_path.chmod(0o600)
            sealed_path.write_bytes(changed)
            return verified

        with patch.object(
            self.adapter,
            "verify_sealed_artifacts",
            side_effect=verify_then_tamper,
        ):
            with self.assertRaises(MissionAttemptRuntimeError) as captured:
                self.prepare_and_dispatch(
                    store=self.store,
                    lease=self.lease,
                    adapter=self.adapter,
                    mission_bundle=self.mission,
                    session_id="session.1",
                    configuration=self.configuration,
                    repo_root=REPO_ROOT,
                )
        self.assertEqual(captured.exception.code, "artifact_ingest_binding_changed")
        snapshot = self.store.read_mission_attempt_snapshot(session_id="session.1")
        self.assertEqual(len(snapshot.result_receipts), 1)
        self.assertIsNone(snapshot.evidence_binding)
        self.assertIsNone(snapshot.settlement)
        with self.store.snapshot_connection() as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM evidence_item_revision "
                    "WHERE subtype = 'research_attempt_result'"
                ).fetchone()[0],
                0,
            )

    def test_unknown_result_preserves_reservations_and_never_settles(self) -> None:
        self.backend.next_launch_error = "unknown"
        outcome = self.prepare_and_dispatch(
            store=self.store,
            lease=self.lease,
            adapter=self.adapter,
            mission_bundle=self.mission,
            session_id="session.1",
            configuration=self.configuration,
            repo_root=REPO_ROOT,
        )
        self.assertEqual(outcome.status, "blocked_unknown")
        snapshot = self.store.read_mission_attempt_snapshot(session_id="session.1")
        self.assertIsNotNone(snapshot.attempt_reference)
        self.assertEqual(
            snapshot.result_receipts[0]["envelope"]["lifecycle"],
            "unknown",
        )
        self.assertEqual(
            snapshot.result_receipts[0]["envelope"][
                "termination_observation"
            ]["termination_class"],
            "unknown_effect",
        )
        self.assertFalse(snapshot.dispositions)
        self.assertIsNone(snapshot.evidence_binding)
        self.assertIsNone(snapshot.settlement)
        recovery = derive_mission_attempt_recovery_readback(
            self.store,
            session_id="session.1",
            workstation_journal=self.journal,
        )
        self.assertEqual(recovery.classification, "blocked_unknown")
        self.assertEqual(recovery.next_action, "reconcile_without_dispatch")
        resumed = reconcile_mission_session_attempt(
            store=self.store,
            lease=self.lease,
            adapter=self.adapter,
            mission_bundle=self.mission,
            session_id="session.1",
            repo_root=REPO_ROOT,
        )
        self.assertEqual(resumed.status, "blocked_unknown")
        self.assertFalse(resumed.provider_launch_performed)
        self.assertEqual(self.backend.launch_calls, 1)

    def test_readback_rejects_tampered_evidence_head_and_closure(self) -> None:
        self.arrange_success()
        with patch.object(
            self.store,
            "apply_attempt_settlement",
            side_effect=InjectedCrash(),
        ) as blocked_settlement:
            with self.assertRaises(InjectedCrash):
                self.prepare_and_dispatch(
                    store=self.store,
                    lease=self.lease,
                    adapter=self.adapter,
                    mission_bundle=self.mission,
                    session_id="session.1",
                    configuration=self.configuration,
                    repo_root=REPO_ROOT,
                )
        blocked_settlement.assert_called_once()
        transition = blocked_settlement.call_args.args[0]
        settlement_arguments = blocked_settlement.call_args.kwargs
        snapshot = self.store.read_mission_attempt_snapshot(session_id="session.1")
        binding = snapshot.evidence_binding
        assert binding is not None
        self.assertIsNone(snapshot.settlement)
        connection = sqlite3.connect(self.paths.database)
        try:
            connection.execute(
                "UPDATE evidence_item_head SET payload_digest = ? WHERE evidence_id = ?",
                ("f" * 64, binding["evidence_id"]),
            )
            connection.commit()
            with self.assertRaisesRegex(WorkspaceIntegrityError, "head"):
                self.store.read_mission_attempt_snapshot(session_id="session.1")
            with self.assertRaisesRegex(
                WorkspaceIntegrityError,
                "attempt_evidence_semantic_mismatch",
            ):
                self.store.apply_attempt_settlement(
                    transition,
                    **settlement_arguments,
                )
            connection.execute(
                "UPDATE evidence_item_head SET payload_digest = ? WHERE evidence_id = ?",
                (binding["evidence_payload_digest"], binding["evidence_id"]),
            )
            connection.execute(
                "UPDATE closure_manifest SET root_digest = ? WHERE closure_id = ?",
                ("f" * 64, binding["closure_id"]),
            )
            connection.commit()
            with self.assertRaisesRegex(WorkspaceIntegrityError, "closure"):
                self.store.read_mission_attempt_snapshot(session_id="session.1")
            with self.assertRaisesRegex(
                WorkspaceIntegrityError,
                "attempt_evidence_semantic_mismatch",
            ):
                self.store.apply_attempt_settlement(
                    transition,
                    **settlement_arguments,
                )
            connection.execute(
                "UPDATE closure_manifest SET root_digest = ? WHERE closure_id = ?",
                (binding["closure_digest"], binding["closure_id"]),
            )
            connection.commit()
        finally:
            connection.close()
        self.store.apply_attempt_settlement(transition, **settlement_arguments)
        self.assertIsNotNone(
            self.store.read_mission_attempt_snapshot(session_id="session.1").settlement
        )
        self.store.verify_integrity()

    def test_lost_reply_reopens_by_reconcile_without_second_launch(self) -> None:
        self.arrange_success()

        def crash(point, _record) -> None:
            if point == "after_provider_launch_before_result_persisted":
                raise InjectedCrash()

        crashing = self.make_adapter(failure_injector=crash)
        with self.assertRaises(InjectedCrash):
            self.prepare_and_dispatch(
                store=self.store,
                lease=self.lease,
                adapter=crashing,
                mission_bundle=self.mission,
                session_id="session.1",
                configuration=self.configuration,
                repo_root=REPO_ROOT,
            )
        before = self.store.read_mission_attempt_snapshot(session_id="session.1")
        self.assertIsNotNone(before.prepared_binding)
        self.assertFalse(before.result_receipts)
        recovery = derive_mission_attempt_recovery_readback(
            self.store,
            session_id="session.1",
            workstation_journal=self.journal,
        )
        self.assertEqual(recovery.classification, "result_persistence_pending")
        self.assertEqual(recovery.next_action, "reconcile_without_dispatch")
        resumed = reconcile_mission_session_attempt(
            store=self.store,
            lease=self.lease,
            adapter=self.make_adapter(),
            mission_bundle=self.mission,
            session_id="session.1",
            repo_root=REPO_ROOT,
        )
        self.assertEqual(resumed.status, "settled")
        self.assertFalse(resumed.provider_launch_performed)
        self.assertEqual(self.backend.launch_calls, 1)
        self.assertEqual(self.backend.reconcile_calls, 1)

    def test_atomic_evidence_binding_lost_reply_reconciles_without_recommit(self) -> None:
        self.arrange_success()
        commit = self.store.commit_verified_attempt_evidence_binding

        def commit_then_crash(*args, **kwargs):
            commit(*args, **kwargs)
            raise InjectedCrash()

        with patch.object(
            self.store,
            "commit_verified_attempt_evidence_binding",
            side_effect=commit_then_crash,
        ):
            with self.assertRaises(InjectedCrash):
                self.prepare_and_dispatch(
                    store=self.store,
                    lease=self.lease,
                    adapter=self.adapter,
                    mission_bundle=self.mission,
                    session_id="session.1",
                    configuration=self.configuration,
                    repo_root=REPO_ROOT,
                )
        committed = self.store.read_mission_attempt_snapshot(session_id="session.1")
        self.assertIsNotNone(committed.evidence_binding)
        self.assertIsNone(committed.settlement)
        binding_id = committed.evidence_binding["binding_id"]

        with patch.object(
            self.store,
            "commit_verified_attempt_evidence_binding",
            wraps=commit,
        ) as replayed_commit:
            resumed = reconcile_mission_session_attempt(
                store=self.store,
                lease=self.lease,
                adapter=self.adapter,
                mission_bundle=self.mission,
                session_id="session.1",
                repo_root=REPO_ROOT,
            )
        replayed_commit.assert_not_called()
        self.assertEqual(resumed.status, "settled")
        self.assertFalse(resumed.provider_launch_performed)
        self.assertEqual(self.backend.launch_calls, 1)
        settled = self.store.read_mission_attempt_snapshot(session_id="session.1")
        self.assertEqual(settled.evidence_binding["binding_id"], binding_id)
        self.assertIsNotNone(settled.settlement)

    def test_pre_binding_crash_gap_reconstructs_prepared_without_dispatch(self) -> None:
        intent = build_mission_session_execution_intent(
            self.mission,
            store=self.store,
            session_id="session.1",
            configuration=self.configuration,
            adapter=self.adapter,
            repo_root=REPO_ROOT,
        )
        self.store.persist_session_execution_intent(
            intent,
            lease=self.lease,
            command_id=f"mission-attempt.intent.{intent.document['intent_id']}",
            actor="mission-attempt-runtime",
            **self.preconditions(),
        )
        workstation_intent = workstation_attempt_intent(intent)
        fence = workstation_execution_fence(
            intent,
            fence_id=f"fence.{intent.document['intent_id']}",
        )
        self.adapter.install_fence(fence)
        prepared = self.adapter.prepare(workstation_intent, fence_id=fence.fence_id)
        before = self.store.read_mission_attempt_snapshot(session_id="session.1")
        self.assertIsNone(before.prepared_binding)
        recovered = reconcile_mission_session_attempt(
            store=self.store,
            lease=self.lease,
            adapter=self.adapter,
            mission_bundle=self.mission,
            session_id="session.1",
            repo_root=REPO_ROOT,
        )
        self.assertEqual(recovered.status, "prepared")
        self.assertEqual(recovered.attempt_id, prepared.attempt_id)
        self.assertFalse(recovered.provider_launch_performed)
        self.assertEqual(self.backend.launch_calls, 0)
        after = self.store.read_mission_attempt_snapshot(session_id="session.1")
        self.assertIsNotNone(after.prepared_binding)

    def test_intent_only_restart_prepares_once_without_dispatch(self) -> None:
        intent = build_mission_session_execution_intent(
            self.mission,
            store=self.store,
            session_id="session.1",
            configuration=self.configuration,
            adapter=self.adapter,
            repo_root=REPO_ROOT,
        )
        self.store.persist_session_execution_intent(
            intent,
            lease=self.lease,
            command_id=f"mission-attempt.intent.{intent.document['intent_id']}",
            actor="mission-attempt-runtime",
            **self.preconditions(),
        )
        self.assertFalse(self.journal.list_attempts())
        with patch.object(
            self.adapter,
            "prepare",
            wraps=self.adapter.prepare,
        ) as prepared:
            recovered = reconcile_mission_session_attempt(
                store=self.store,
                lease=self.lease,
                adapter=self.adapter,
                mission_bundle=self.mission,
                session_id="session.1",
                repo_root=REPO_ROOT,
            )
            replay = reconcile_mission_session_attempt(
                store=self.store,
                lease=self.lease,
                adapter=self.adapter,
                mission_bundle=self.mission,
                session_id="session.1",
                repo_root=REPO_ROOT,
            )
        prepared.assert_called_once()
        self.assertEqual(recovered.status, "prepared")
        self.assertEqual(replay.status, "prepared")
        self.assertEqual(recovered.attempt_id, replay.attempt_id)
        self.assertFalse(recovered.provider_launch_performed)
        self.assertFalse(replay.provider_launch_performed)
        self.assertEqual(self.backend.launch_calls, 0)
        self.assertEqual(len(self.journal.list_attempts()), 1)
        snapshot = self.store.read_mission_attempt_snapshot(session_id="session.1")
        self.assertIsNotNone(snapshot.prepared_binding)

    def test_custom_fence_survives_pre_binding_crash_and_exact_settlement(self) -> None:
        self.arrange_success()
        custom_fence_id = "fence.caller-selected"
        intent = build_mission_session_execution_intent(
            self.mission,
            store=self.store,
            session_id="session.1",
            configuration=self.configuration,
            adapter=self.adapter,
            repo_root=REPO_ROOT,
            provider_fence_id=custom_fence_id,
        )
        self.store.persist_session_execution_intent(
            intent,
            lease=self.lease,
            command_id=f"mission-attempt.intent.{intent.document['intent_id']}",
            actor="mission-attempt-runtime",
            **self.preconditions(),
        )
        fence = workstation_execution_fence(
            intent,
            fence_id=custom_fence_id,
        )
        self.adapter.install_fence(fence)
        prepared_record = self.adapter.prepare(
            workstation_attempt_intent(intent),
            fence_id=fence.fence_id,
        )

        recovered = reconcile_mission_session_attempt(
            store=self.store,
            lease=self.lease,
            adapter=self.adapter,
            mission_bundle=self.mission,
            session_id="session.1",
            repo_root=REPO_ROOT,
        )
        self.assertEqual(recovered.status, "prepared")
        self.assertFalse(recovered.provider_launch_performed)
        self.assertEqual(self.backend.launch_calls, 0)
        prepared_snapshot = self.store.read_mission_attempt_snapshot(
            session_id="session.1"
        )
        self.assertEqual(
            prepared_snapshot.prepared_binding.fence_id,
            fence.fence_id,
        )
        self.assertEqual(
            prepared_snapshot.prepared_binding.fence_digest,
            fence.binding_digest,
        )

        self.adapter.dispatch(prepared_record.attempt_id)
        settled = reconcile_mission_session_attempt(
            store=self.store,
            lease=self.lease,
            adapter=self.adapter,
            mission_bundle=self.mission,
            session_id="session.1",
            repo_root=REPO_ROOT,
        )
        self.assertEqual(settled.status, "settled")
        self.assertFalse(settled.provider_launch_performed)
        self.assertEqual(self.backend.launch_calls, 1)
        snapshot = self.store.read_mission_attempt_snapshot(session_id="session.1")
        self.assertEqual(snapshot.prepared_binding.fence_id, fence.fence_id)
        self.assertEqual(
            snapshot.prepared_binding.fence_digest,
            fence.binding_digest,
        )
        self.assertEqual(
            snapshot.result_receipts[0]["envelope"]["provider_fence_id"],
            fence.fence_id,
        )
        self.assertEqual(
            snapshot.result_receipts[0]["envelope"]["provider_fence_digest"],
            fence.binding_digest,
        )
        self.assertIsNotNone(snapshot.settlement)

    def test_custom_fence_survives_crash_immediately_after_intent_commit(self) -> None:
        self.arrange_success()
        custom_fence_id = "fence.caller-selected-before-crash"
        expected_intent = build_mission_session_execution_intent(
            self.mission,
            store=self.store,
            session_id="session.1",
            configuration=self.configuration,
            adapter=self.adapter,
            repo_root=REPO_ROOT,
            provider_fence_id=custom_fence_id,
        )
        expected_fence = workstation_execution_fence(
            expected_intent,
            fence_id=custom_fence_id,
        )
        persist_intent = self.store.persist_session_execution_intent

        def persist_then_crash(*args, **kwargs):
            persist_intent(*args, **kwargs)
            raise InjectedCrash()

        with patch.object(
            self.store,
            "persist_session_execution_intent",
            side_effect=persist_then_crash,
        ):
            with self.assertRaises(InjectedCrash):
                self.prepare_and_dispatch(
                    store=self.store,
                    lease=self.lease,
                    adapter=self.adapter,
                    mission_bundle=self.mission,
                    session_id="session.1",
                    configuration=self.configuration,
                    repo_root=REPO_ROOT,
                    fence_id=custom_fence_id,
                )
        intent_only = self.store.read_mission_attempt_snapshot(session_id="session.1")
        self.assertEqual(
            intent_only.intent["envelope"]["provider_fence_id"],
            custom_fence_id,
        )
        self.assertFalse(self.journal.list_attempts())

        recovered = reconcile_mission_session_attempt(
            store=self.store,
            lease=self.lease,
            adapter=self.adapter,
            mission_bundle=self.mission,
            session_id="session.1",
            repo_root=REPO_ROOT,
        )
        replay = reconcile_mission_session_attempt(
            store=self.store,
            lease=self.lease,
            adapter=self.adapter,
            mission_bundle=self.mission,
            session_id="session.1",
            repo_root=REPO_ROOT,
        )
        self.assertEqual(recovered.status, "prepared")
        self.assertEqual(replay.status, "prepared")
        self.assertEqual(recovered.attempt_id, replay.attempt_id)
        self.assertFalse(recovered.provider_launch_performed)
        self.assertFalse(replay.provider_launch_performed)
        self.assertEqual(self.backend.launch_calls, 0)
        self.assertEqual(len(self.journal.list_attempts()), 1)
        prepared = self.store.read_mission_attempt_snapshot(session_id="session.1")
        self.assertEqual(prepared.prepared_binding.fence_id, custom_fence_id)
        self.assertEqual(
            prepared.prepared_binding.fence_digest,
            expected_fence.binding_digest,
        )

        self.adapter.dispatch(recovered.attempt_id)
        settled = reconcile_mission_session_attempt(
            store=self.store,
            lease=self.lease,
            adapter=self.adapter,
            mission_bundle=self.mission,
            session_id="session.1",
            repo_root=REPO_ROOT,
        )
        self.assertEqual(settled.status, "settled")
        self.assertFalse(settled.provider_launch_performed)
        self.assertEqual(self.backend.launch_calls, 1)
        snapshot = self.store.read_mission_attempt_snapshot(session_id="session.1")
        self.assertEqual(snapshot.prepared_binding.fence_id, custom_fence_id)
        self.assertEqual(
            snapshot.result_receipts[0]["envelope"]["provider_fence_id"],
            custom_fence_id,
        )
        self.assertEqual(
            snapshot.result_receipts[0]["envelope"]["provider_fence_digest"],
            expected_fence.binding_digest,
        )
        self.assertIsNotNone(snapshot.settlement)

    def test_fresh_prepare_fence_mismatch_blocks_before_dispatch(self) -> None:
        intent = build_mission_session_execution_intent(
            self.mission,
            store=self.store,
            session_id="session.1",
            configuration=self.configuration,
            adapter=self.adapter,
            repo_root=REPO_ROOT,
        )
        actual_fence = workstation_execution_fence(
            intent,
            fence_id="fence.actual-journal",
        )
        self.adapter.install_fence(actual_fence)
        real_prepare = self.adapter.prepare

        def prepare_under_other_fence(workstation_intent, *, fence_id):
            self.assertEqual(fence_id, "fence.requested-runtime")
            return real_prepare(
                workstation_intent,
                fence_id=actual_fence.fence_id,
            )

        with patch.object(
            self.adapter,
            "prepare",
            side_effect=prepare_under_other_fence,
        ):
            with self.assertRaises(MissionAttemptRuntimeError) as captured:
                self.prepare_and_dispatch(
                    store=self.store,
                    lease=self.lease,
                    adapter=self.adapter,
                    mission_bundle=self.mission,
                    session_id="session.1",
                    configuration=self.configuration,
                    repo_root=REPO_ROOT,
                    fence_id="fence.requested-runtime",
                )
        self.assertEqual(
            captured.exception.code,
            "workstation_fence_binding_mismatch",
        )
        snapshot = self.store.read_mission_attempt_snapshot(session_id="session.1")
        self.assertIsNotNone(snapshot.intent)
        self.assertIsNone(snapshot.prepared_binding)
        self.assertFalse(snapshot.result_receipts)
        self.assertIsNone(snapshot.evidence_binding)
        self.assertIsNone(snapshot.settlement)
        self.assertEqual(self.backend.launch_calls, 0)

    def test_false_terminal_adapter_record_cannot_outvote_nonterminal_journal(self) -> None:
        def false_terminal(attempt_id):
            self.journal.append_event(
                attempt_id=attempt_id,
                operation_key="adversarial_launch_requested",
                event_type="launch_requested",
                state=AttemptState.LAUNCH_REQUESTED,
                detail_code="launch_requested",
            )
            durable = self.journal.get_attempt(attempt_id)
            return replace(durable, state=AttemptState.FAILED)

        with patch.object(self.adapter, "dispatch", side_effect=false_terminal):
            with self.assertRaises(MissionAttemptRuntimeError) as captured:
                self.prepare_and_dispatch(
                    store=self.store,
                    lease=self.lease,
                    adapter=self.adapter,
                    mission_bundle=self.mission,
                    session_id="session.1",
                    configuration=self.configuration,
                    repo_root=REPO_ROOT,
                )
        self.assertEqual(
            captured.exception.code,
            "workstation_record_journal_mismatch",
        )
        snapshot = self.store.read_mission_attempt_snapshot(session_id="session.1")
        self.assertIsNotNone(snapshot.prepared_binding)
        self.assertFalse(snapshot.result_receipts)
        self.assertIsNone(snapshot.evidence_binding)
        self.assertIsNone(snapshot.settlement)
        journal_record = self.journal.get_attempt(snapshot.prepared_binding.attempt_id)
        self.assertEqual(journal_record.state, AttemptState.LAUNCH_REQUESTED)
        self.assertEqual(self.backend.launch_calls, 0)

    def test_stale_adapter_record_cannot_hide_terminal_journal_head(self) -> None:
        self.arrange_success()
        real_dispatch = self.adapter.dispatch

        def stale_after_terminal(attempt_id):
            stale = self.journal.get_attempt(attempt_id)
            terminal = real_dispatch(attempt_id)
            self.assertEqual(terminal.state, AttemptState.SUCCEEDED)
            return stale

        with patch.object(self.adapter, "dispatch", side_effect=stale_after_terminal):
            with self.assertRaises(MissionAttemptRuntimeError) as captured:
                self.prepare_and_dispatch(
                    store=self.store,
                    lease=self.lease,
                    adapter=self.adapter,
                    mission_bundle=self.mission,
                    session_id="session.1",
                    configuration=self.configuration,
                    repo_root=REPO_ROOT,
                )
        self.assertEqual(
            captured.exception.code,
            "workstation_record_journal_mismatch",
        )
        before = self.store.read_mission_attempt_snapshot(session_id="session.1")
        self.assertFalse(before.result_receipts)
        self.assertIsNone(before.evidence_binding)
        self.assertIsNone(before.settlement)
        self.assertEqual(
            self.journal.get_attempt(before.prepared_binding.attempt_id).state,
            AttemptState.SUCCEEDED,
        )

        recovered = reconcile_mission_session_attempt(
            store=self.store,
            lease=self.lease,
            adapter=self.adapter,
            mission_bundle=self.mission,
            session_id="session.1",
            repo_root=REPO_ROOT,
        )
        self.assertEqual(recovered.status, "settled")
        self.assertFalse(recovered.provider_launch_performed)
        self.assertEqual(self.backend.launch_calls, 1)

    def test_store_rejects_settlement_without_evidence_head_and_closure(self) -> None:
        self.arrange_success()
        with patch(
            "research_core.mission_attempt_runtime._materialize_evidence",
            side_effect=InjectedCrash(),
        ):
            with self.assertRaises(InjectedCrash):
                self.prepare_and_dispatch(
                    store=self.store,
                    lease=self.lease,
                    adapter=self.adapter,
                    mission_bundle=self.mission,
                    session_id="session.1",
                    configuration=self.configuration,
                    repo_root=REPO_ROOT,
                )
        snapshot = self.store.read_mission_attempt_snapshot(session_id="session.1")
        self.assertIsNotNone(snapshot.attempt_reference)
        self.assertIsNone(snapshot.evidence_binding)
        intent_validation = validate_session_execution_intent(
            snapshot.intent["envelope"],
            repo_root=REPO_ROOT,
        )
        self.assertTrue(intent_validation.ok, intent_validation.failure)
        self.assertIsNotNone(snapshot.prepared_binding)
        termination_observation = (
            self.adapter.issue_attempt_termination_observation(
                snapshot.prepared_binding.attempt_id
            )
        )
        result_validation = validate_attempt_result_envelope(
            snapshot.result_receipts[-1]["envelope"],
            repo_root=REPO_ROOT,
            intent=intent_validation.value,
            termination_observation=termination_observation,
            attempt_adapter=self.adapter,
        )
        self.assertTrue(result_validation.ok, result_validation.failure)
        intent = intent_validation.value
        result = result_validation.value
        forged = AttemptEvidenceBinding(
            binding_id=f"evidence-binding.{result.document['attempt_id']}",
            attempt_id=result.document["attempt_id"],
            result_receipt_id=snapshot.result_receipts[-1]["receipt_id"],
            result_digest=result.digest_sha256,
            evidence_id=f"evidence.attempt.{result.document['attempt_id']}",
            evidence_revision=1,
            evidence_payload_digest="e" * 64,
            closure_id=f"closure.attempt.{result.document['attempt_id']}",
            closure_digest="f" * 64,
        )
        reservation_ids = tuple(
            sorted(
                item["reservation_id"]
                for item in self.mission.document["reservations"]
                if item["session_id"] == intent.document["session_id"]
            )
        )
        transition = issue_attempt_settlement_transition(
            self.mission,
            None,
            intent,
            result,
            evidence_binding=forged,
            settlement_id=f"settlement.{result.document['attempt_id']}",
            reservation_ids=reservation_ids,
            prepared_binding=snapshot.prepared_binding,
            termination_observation=termination_observation,
            attempt_adapter=self.adapter,
        )
        self.assertTrue(transition.ok, transition.failure)
        writes = []
        for kind, collection, identity_key in (
            (IdentityKind.MISSION, "missions", "mission_id"),
            (IdentityKind.SESSION, "sessions", "session_id"),
        ):
            for record in transition.value.after_mission.document[collection]:
                object_id = TypedWorkspaceId(kind, record[identity_key])
                head = self.store.get_head(object_id)
                writes.append(
                    RevisionWrite(
                        object_id,
                        record,
                        expected_revision=head.reference.revision,
                        authorization={"basis": "negative-test"},
                    )
                )
        with self.assertRaises(StaleCommandError):
            self.store.apply_attempt_settlement(
                transition.value,
                lease=self.lease,
                command_id="mission-attempt.forged-settlement",
                actor="mission-attempt-runtime",
                writes=tuple(writes),
                **self.preconditions(),
            )

    def test_unrelated_ordinary_evidence_cannot_bind_attempt_result(self) -> None:
        self.arrange_success()
        with patch(
            "research_core.mission_attempt_runtime._materialize_evidence",
            side_effect=InjectedCrash(),
        ):
            with self.assertRaises(InjectedCrash):
                self.prepare_and_dispatch(
                    store=self.store,
                    lease=self.lease,
                    adapter=self.adapter,
                    mission_bundle=self.mission,
                    session_id="session.1",
                    configuration=self.configuration,
                    repo_root=REPO_ROOT,
                )
        attempt_snapshot = self.store.read_mission_attempt_snapshot(
            session_id="session.1"
        )
        self.assertIsNotNone(attempt_snapshot.attempt_reference)
        self.assertEqual(len(attempt_snapshot.result_receipts), 1)
        result_receipt = attempt_snapshot.result_receipts[0]
        result = result_receipt["envelope"]

        cas = EvidenceCAS(self.store.paths)
        installed = cas.ingest_bytes(
            b"ordinary evidence about an unrelated candidate\n",
            original_name="unrelated.txt",
            media_type="text/plain",
            encoding="utf-8",
        )
        blob = replace(
            installed.record,
            availability_state="verified_available",
        )
        evidence = EvidenceItemRevision(
            evidence_id="evidence.unrelated.candidate",
            revision=1,
            subtype="derivation",
            subject={"candidate_id": "candidate.unrelated"},
            exact_scope="an unrelated mathematical derivation",
            rigor="ordinary",
            limitations=("not an Attempt result",),
            non_inferences=("does not describe this Workstation Attempt",),
            security_classification="internal",
            retention="retain",
            blob_roles=(("primary", blob.sha256),),
            availability_state="verified_available",
        )
        evidence_digest = hashlib.sha256(
            canonical_json_bytes(evidence.to_payload())
        ).hexdigest()
        provenance = {
            "provenance_id": "provenance.unrelated.candidate",
            "evidence_id": evidence.evidence_id,
            "evidence_revision": evidence.revision,
            "origin": {"kind": "unrelated_fixture"},
            "activity": {"kind": "ordinary_derivation"},
            "agent": {"id": "fixture"},
            "tool": {"id": "fixture"},
            "input": {"candidate_id": "candidate.unrelated"},
            "transformation": {"kind": "none"},
            "custody": {"state": "verified_available"},
        }
        independence = {
            "disclosure_id": "independence.unrelated.candidate",
            "evidence_id": evidence.evidence_id,
            "evidence_revision": evidence.revision,
            "model": {"profile": "fixture"},
            "exposure": {},
            "method": {"kind": "unrelated"},
            "sources": [],
            "implementation": {"shared": False},
            "environment": {},
            "correlation": {"known": []},
        }
        dependency = {
            "dependency_id": "dependency.unrelated.candidate",
            "kind": "unrelated_fixture_dependency",
        }
        closure = build_closure_manifest(
            closure_id="closure.unrelated.candidate",
            root=ClosureReference(
                "evidence",
                "evidence",
                evidence.evidence_id,
                evidence.revision,
            ),
            members=(
                ClosureMember(
                    "evidence",
                    evidence.evidence_id,
                    evidence.revision,
                    evidence_digest,
                    references=(
                        ClosureReference("blob", "blob", blob.sha256),
                        ClosureReference(
                            "provenance",
                            "provenance",
                            provenance["provenance_id"],
                            1,
                        ),
                        ClosureReference(
                            "independence_disclosure",
                            "independence_disclosure",
                            independence["disclosure_id"],
                            1,
                        ),
                        ClosureReference(
                            "dependency",
                            "dependency",
                            dependency["dependency_id"],
                            1,
                        ),
                    ),
                ),
                ClosureMember(
                    "provenance",
                    provenance["provenance_id"],
                    1,
                    hashlib.sha256(canonical_json_bytes(provenance)).hexdigest(),
                ),
                ClosureMember(
                    "independence_disclosure",
                    independence["disclosure_id"],
                    1,
                    hashlib.sha256(canonical_json_bytes(independence)).hexdigest(),
                ),
                ClosureMember(
                    "dependency",
                    dependency["dependency_id"],
                    1,
                    hashlib.sha256(canonical_json_bytes(dependency)).hexdigest(),
                ),
                ClosureMember("blob", blob.sha256, None, blob.sha256),
            ),
            blobs={blob.sha256: blob},
            cas=cas,
            canonical_pre_state=self.authority,
        )
        forged = AttemptEvidenceBinding(
            binding_id=f"evidence-binding.{result['attempt_id']}",
            attempt_id=result["attempt_id"],
            result_receipt_id=result_receipt["receipt_id"],
            result_digest=result_receipt["envelope_digest"],
            evidence_id=evidence.evidence_id,
            evidence_revision=evidence.revision,
            evidence_payload_digest=evidence_digest,
            closure_id=closure.closure_id,
            closure_digest=closure.manifest_sha256,
        )
        with self.assertRaisesRegex(
            WorkspaceIntegrityError,
            "attempt_evidence_semantic_mismatch",
        ):
            self.store.commit_verified_attempt_evidence_binding(
                closure=closure,
                evidence=evidence,
                blobs=(blob,),
                provenance=provenance,
                independence=independence,
                binding=forged,
                lease=self.lease,
                command_id="mission-attempt.unrelated-evidence",
                actor="mission-attempt-runtime",
                **self.preconditions(),
            )
        final_snapshot = self.store.read_mission_attempt_snapshot(
            session_id="session.1"
        )
        self.assertIsNone(final_snapshot.evidence_binding)
        self.assertIsNone(final_snapshot.settlement)
        connection = sqlite3.connect(self.store.paths.database)
        try:
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM evidence_item_revision WHERE evidence_id = ?",
                    (evidence.evidence_id,),
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM closure_manifest WHERE closure_id = ?",
                    (closure.closure_id,),
                ).fetchone()[0],
                0,
            )
        finally:
            connection.close()


if __name__ == "__main__":
    unittest.main()
