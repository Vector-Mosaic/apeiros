from __future__ import annotations

import hashlib
import sqlite3
import sys
import unittest
from dataclasses import replace
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
TEST_ROOT = Path(__file__).resolve().parent
for value in (PACKAGE_ROOT, TEST_ROOT):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.evidence_store import (  # noqa: E402
    EvidenceCAS,
    EvidenceStoreError,
)
from research_core.canonical_snapshot import (  # noqa: E402
    load_legacy_campaign_snapshot,
)
from research_core.candidate_contract import (  # noqa: E402
    candidate_requires_a1,
    issue_candidate_revision_from_verified_output,
)
from research_core.mission_model import (  # noqa: E402
    MissionTransitionKind,
    issue_mission_state_transition,
    register_candidate_revision,
)
from research_core.mission_attempt_runtime import (  # noqa: E402
    dispatch_prepared_mission_session_attempt,
    prepare_mission_session_attempt,
)
from research_core.mission_runtime import (  # noqa: E402
    BranchWorkSessionRequest,
    plan_and_activate_branch_work_session,
)
from research_core.mission_semantic_output import (  # noqa: E402
    load_verified_session_semantic_output,
    validate_research_synthesis_outcome,
)
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.research_projections import (  # noqa: E402
    project_autonomous_context,
)
from research_core.workspace_schema import (  # noqa: E402
    IdentityKind,
    TypedWorkspaceId,
)
from research_core.workspace_store import (  # noqa: E402
    AuxiliaryTable,
    AuxiliaryWrite,
    RevisionCommandFamily,
    StaleCommandError,
    WorkspaceIntegrityError,
    WorkspaceStore,
    _issue_revision_command_authority,
)
from research_core.workspace_commands import (  # noqa: E402
    AlertClass,
    AlertEvent,
    AlertSummaryCode,
    prepare_alert_bundle,
)
from research_core_test_support import (  # noqa: E402
    autonomous_loop_commit_candidate_a1_intake,
    autonomous_loop_compose_store_context,
    current_attempt_reservations,
    current_single_attempt_policy,
    autonomous_loop_public_full_rh_admission_fixture,
    autonomous_loop_synthesis_document,
    autonomous_loop_store_bound_candidate_fixture,
    autonomous_loop_verified_output_variant,
    mission_bundle_document,
)


class CandidateStoreIntegrationTests(unittest.TestCase):
    def _issue_candidate_variant(
        self,
        verified,
        *,
        branch_id: str,
        revision: int,
        previous_candidate=None,
        lane: str,
    ):
        document = deep_thaw(verified.value.document)
        proposal = document["candidate"]
        proposal["branch_id"] = branch_id
        proposal["revision"] = revision
        proposal["previous_revision"] = (
            None
            if previous_candidate is None
            else int(previous_candidate.document["revision"])
        )
        proposal["genealogy"] = (
            []
            if previous_candidate is None
            else [deep_thaw(previous_candidate.to_reference())]
        )
        validated = validate_research_synthesis_outcome(
            document,
            repo_root=REPO_ROOT,
        )
        self.assertTrue(validated.ok, validated.failure)
        assert validated.value is not None
        variant = autonomous_loop_verified_output_variant(
            verified,
            validated.value,
            lane=lane,
            preserve_source_bindings=True,
        )
        issued = issue_candidate_revision_from_verified_output(
            variant,
            repo_root=REPO_ROOT,
        )
        self.assertTrue(issued.ok, issued.failure)
        assert issued.value is not None
        return issued.value

    def _register(self, fixture, candidate, *, command_id: str = "candidate.register.1"):
        snapshot = fixture.store.read_mission_runtime_snapshot()
        registered = register_candidate_revision(snapshot.mission_bundle, candidate)
        self.assertTrue(registered.ok, registered.failure)
        assert registered.value is not None
        issued = issue_mission_state_transition(
            snapshot.mission_bundle,
            registered.value,
            transition_kind=MissionTransitionKind.REGISTER_CANDIDATE_REVISION,
            parameters={
                "candidate_id": candidate.document["candidate_id"],
                "candidate_revision": candidate.document["revision"],
                "candidate_digest_sha256": candidate.digest_sha256,
            },
            candidate_revision=candidate,
        )
        self.assertTrue(issued.ok, issued.failure)
        assert issued.value is not None
        outcome = fixture.store.apply_mission_state_transition(
            issued.value,
            snapshot=snapshot,
            lease=fixture.lease,
            command_id=command_id,
            actor="candidate-store-test",
        )
        return snapshot, issued.value, outcome

    def _persist_intersecting_a2(self, fixture, binding) -> None:
        bundle = prepare_alert_bundle(
            AlertEvent(
                alert_id="alert:A2:candidate-integrity",
                alert_class=AlertClass.A2,
                project_id=fixture.store.project_id,
                trigger_digest="9" * 64,
                scope=(binding.candidate_id,),
                summary_code=AlertSummaryCode.INTEGRITY_RECONCILIATION_REQUIRED,
                closure_digest=binding.closure_digest,
            )
        )
        self.assertIsNotNone(bundle.hold)
        assert bundle.hold is not None
        auxiliary = (
            AuxiliaryWrite(
                AuxiliaryTable.ALERT_EVENT,
                {
                    "alert_id": bundle.event.alert_id,
                    "severity": bundle.event.alert_class.value,
                    "summary_json": {
                        "summary_code": bundle.event.summary_code.value,
                        "trigger_digest": bundle.event.trigger_digest,
                        "closure_digest": bundle.event.closure_digest,
                    },
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.ALERT_SCOPE,
                {
                    "alert_id": bundle.event.alert_id,
                    "ordinal": 0,
                    "scope_kind": "typed_reference",
                    "scope_id": binding.candidate_id,
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.ALERT_DELIVERY_INTENT,
                {
                    "delivery_intent_id": bundle.delivery_intent.delivery_intent_id,
                    "alert_id": bundle.event.alert_id,
                    "transport_kind": bundle.delivery_intent.channel,
                },
            ),
            AuxiliaryWrite(
                AuxiliaryTable.HOLD,
                {
                    "hold_id": bundle.hold.hold_id,
                    "alert_id": bundle.hold.alert_id,
                    "exact_scope_json": list(bundle.hold.scope),
                    "lifecycle": "open",
                },
            ),
        )
        command_id = "candidate-a1.alert.a2-integrity"
        request = {
            "alert_bundle_digest": hashlib.sha256(
                canonical_json_bytes(bundle.to_mapping())
            ).hexdigest()
        }
        result = {"accepted": True, "canonical_effect": "none"}
        preconditions = fixture.preconditions()
        authority = _issue_revision_command_authority(
            family=RevisionCommandFamily.OPERATOR,
            source=bundle,
            project_id=fixture.store.project_id,
            root_identity=fixture.store.paths.root_identity,
            command_id=command_id,
            actor="candidate-store-test",
            command_kind="persist_alert_bundle",
            request=request,
            writes=(),
            result=result,
            auxiliary_writes=auxiliary,
            **preconditions,
        )
        fixture.store.apply_revision_command(
            lease=fixture.lease,
            command_authority=authority,
            command_id=command_id,
            actor="candidate-store-test",
            command_kind="persist_alert_bundle",
            request=request,
            writes=(),
            result=result,
            auxiliary_writes=auxiliary,
            **preconditions,
        )

    def test_a1_classifier_catches_equivalent_global_rh_formulations(self) -> None:
        for statement, scope in (
            (
                "Every nontrivial zero of the Riemann zeta function has real part one half.",
                "an unconditional global theorem",
            ),
            ("The Riemann hypothesis.", "an unconditional global theorem"),
            ("RH is valid.", "the claimed global result"),
        ):
            with self.subTest(statement=statement):
                self.assertTrue(
                    candidate_requires_a1(
                        {
                            "full_rh_case": False,
                            "exact_statement": statement,
                            "claimed_scope": scope,
                        }
                    )
                )
        self.assertFalse(
            candidate_requires_a1(
                {
                    "full_rh_case": False,
                    "exact_statement": "A local transform estimate supports work toward RH.",
                    "claimed_scope": "one conditional local lemma",
                }
            )
        )

    def test_initial_registration_is_exact_replayable_and_reopenable(self) -> None:
        fixture, candidate, _verified = (
            autonomous_loop_store_bound_candidate_fixture(self)
        )

        snapshot, certificate, outcome = self._register(fixture, candidate)
        self.assertFalse(outcome.replayed)
        current = fixture.store.read_mission_runtime_snapshot()
        self.assertEqual(
            canonical_json_bytes(current.mission_bundle.document["candidates"]),
            canonical_json_bytes([candidate.document]),
        )
        head = fixture.store.get_head(
            TypedWorkspaceId(
                IdentityKind.CANDIDATE,
                str(candidate.document["candidate_id"]),
            )
        )
        self.assertIsNotNone(head)
        assert head is not None
        self.assertEqual(head.reference.revision, 1)
        self.assertEqual(head.payload_digest, candidate.digest_sha256)
        self.assertEqual(
            canonical_json_bytes(head.payload),
            canonical_json_bytes(candidate.document),
        )

        replay = fixture.store.apply_mission_state_transition(
            certificate,
            snapshot=snapshot,
            lease=fixture.lease,
            command_id="candidate.register.1",
            actor="candidate-store-test",
        )
        self.assertTrue(replay.replayed)

        authority = fixture.store.read_canonical_authority_binding()
        reopened = WorkspaceStore.open(
            fixture.store.paths,
            expected_project_id="project.rh",
            expected_canonical_authority=deep_thaw(authority.authority_document),
        )
        reopened_snapshot = reopened.read_mission_runtime_snapshot()
        self.assertEqual(
            canonical_json_bytes(reopened_snapshot.mission_bundle.document),
            canonical_json_bytes(current.mission_bundle.document),
        )
        reopened.verify_integrity()

    def test_stale_candidate_issuer_and_snapshot_fail_closed(self) -> None:
        fixture, candidate, _verified = (
            autonomous_loop_store_bound_candidate_fixture(self)
        )
        stale_snapshot, _certificate, _outcome = self._register(fixture, candidate)

        duplicate = register_candidate_revision(
            fixture.store.read_mission_runtime_snapshot().mission_bundle,
            candidate,
        )
        self.assertFalse(duplicate.ok)
        self.assertEqual(
            duplicate.failure.code,
            "candidate_producer_invalid",
        )
        self.assertEqual(
            duplicate.failure.location,
            "candidate_revision.producing_attempt_id",
        )
        with self.assertRaises(StaleCommandError):
            fixture.store.apply_mission_state_transition(
                _certificate,
                snapshot=stale_snapshot,
                lease=fixture.lease,
                command_id="candidate.register.stale-copy",
                actor="candidate-store-test",
            )

    def test_cross_branch_and_revision_from_stale_producer_fail_closed(
        self,
    ) -> None:
        fixture, candidate, verified = (
            autonomous_loop_store_bound_candidate_fixture(self)
        )
        cross_branch = self._issue_candidate_variant(
            verified,
            branch_id="branch.unowned",
            revision=1,
            lane="candidate-cross-branch",
        )
        rejected = register_candidate_revision(
            fixture.store.read_mission_runtime_snapshot().mission_bundle,
            cross_branch,
        )
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.failure.code, "candidate_cross_branch")

        self._register(fixture, candidate)
        revision = self._issue_candidate_variant(
            verified,
            branch_id=str(candidate.document["branch_id"]),
            revision=2,
            previous_candidate=candidate,
            lane="candidate-revision-without-frozen-input",
        )
        rejected = register_candidate_revision(
            fixture.store.read_mission_runtime_snapshot().mission_bundle,
            revision,
        )
        self.assertFalse(rejected.ok)
        self.assertEqual(
            rejected.failure.code,
            "candidate_producer_invalid",
        )
        self.assertEqual(
            rejected.failure.location,
            "candidate_revision.producing_attempt_id",
        )

    def test_public_controller_persists_exact_successor_revision(self) -> None:
        campaign = load_legacy_campaign_snapshot(REPO_ROOT)
        self.assertTrue(campaign.ok, campaign.failure)
        assert campaign.value is not None
        canonical = campaign.value.canonical_snapshot
        projected = project_autonomous_context(canonical)
        self.assertTrue(projected.ok, projected.failure)
        assert projected.value is not None
        vector = canonical.authority_vector
        canonical_authority = {
            "source_class": vector.source_class.value,
            "canonical_state_sha256": vector.canonical_state_sha256,
            "canonical_schema_version": vector.canonical_schema_version,
        }
        fixture, candidate, first_verified = (
            autonomous_loop_store_bound_candidate_fixture(
                self,
                canonical_authority=canonical_authority,
                session_count_ceiling=2,
                concurrent_attempt_ceiling=2,
            )
        )
        self._register(fixture, candidate)

        composed_context = autonomous_loop_compose_store_context(
            store=fixture.store,
            canonical_snapshot=canonical,
            projections=projected.value,
            topology="branch_work",
            session_id="session.candidate.revision.2",
            context_id="context.candidate.revision.2",
            semantic_output_kind="research_synthesis_outcome",
            strategy_id="strategy.theta.1",
            program_revision="program.theta@1",
            repo_root=REPO_ROOT,
        )
        request = BranchWorkSessionRequest(
            composed_context=composed_context,
            resource_reservations=current_attempt_reservations(
                identity_prefix="reservation.candidate.revision.2",
            ),
            attempt_policy=current_single_attempt_policy(),
        )
        handoff = plan_and_activate_branch_work_session(
            fixture.store,
            adapter=fixture.adapter,
            lease=fixture.lease,
            canonical_snapshot=canonical,
            projections=projected.value,
            request=request,
            actor="candidate-store-test",
        )
        self.assertTrue(handoff.launch_eligible)
        source_mission = (
            fixture.store.read_mission_runtime_snapshot().mission_bundle
        )
        session = next(
            item
            for item in source_mission.document["sessions"]
            if item["session_id"] == request.session_id
        )
        output = fixture.exact_output()
        update = autonomous_loop_synthesis_document(
            disposition="candidate_update"
        )
        for key in (
            "disposition",
            "candidate",
            "refutation",
            "open_questions",
            "no_result_reason",
        ):
            output[key] = deep_thaw(update[key])
        output.update(
            {
                "mission_id": session["mission_id"],
                "mission_revision": session["mission_revision"],
                "session_id": session["session_id"],
                "session_revision": session["revision"],
                "context_id": session["context_id"],
                "context_revision": session["context_revision"],
                "output_contract_sha256": session["output_contract_sha256"],
            }
        )
        proposal = output["candidate"]
        proposal["revision"] = 2
        proposal["previous_revision"] = 1
        proposal["genealogy"] = [deep_thaw(candidate.to_reference())]
        proposal["proposed_lifecycle"] = "ready_for_independent_review"
        proposal["gaps"] = []
        proposal["argument_steps"][0]["justification"] = (
            "the exact successor output Evidence records the revision"
        )
        proposal["argument_steps"][0]["evidence_refs"] = []
        proposal["component_evidence_refs"] = []
        fixture.arrange_output(output)
        configuration = replace(
            fixture.configuration,
            configuration_id="configuration.candidate.revision.2",
            output_root=str(fixture.root / "provider-output-revision-2"),
        )
        prepare_mission_session_attempt(
            store=fixture.store,
            lease=fixture.lease,
            adapter=fixture.adapter,
            mission_bundle=source_mission,
            session_id=request.session_id,
            configuration=configuration,
            repo_root=REPO_ROOT,
            actor="candidate-store-test",
        )
        outcome = dispatch_prepared_mission_session_attempt(
            store=fixture.store,
            lease=fixture.lease,
            adapter=fixture.adapter,
            mission_bundle=source_mission,
            session_id=request.session_id,
            repo_root=REPO_ROOT,
            actor="candidate-store-test",
        )
        self.assertEqual(outcome.status, "settled")
        verified = load_verified_session_semantic_output(
            store=fixture.store,
            cas=EvidenceCAS(fixture.store.paths),
            mission_bundle=fixture.store.read_mission_runtime_snapshot().mission_bundle,
            session_id=request.session_id,
            repo_root=REPO_ROOT,
            actor="candidate-store-test",
        )
        issued = issue_candidate_revision_from_verified_output(
            verified,
            repo_root=REPO_ROOT,
        )
        self.assertTrue(issued.ok, issued.failure)
        assert issued.value is not None
        self._register(
            fixture,
            issued.value,
            command_id="candidate.register.2",
        )
        head = fixture.store.get_head(
            TypedWorkspaceId(IdentityKind.CANDIDATE, "candidate.1")
        )
        self.assertIsNotNone(head)
        assert head is not None
        self.assertEqual(head.reference.revision, 2)
        self.assertEqual(head.payload_digest, issued.value.digest_sha256)
        fixture.store.verify_integrity()
        authority = fixture.store.read_canonical_authority_binding()
        reopened = WorkspaceStore.open(
            fixture.store.paths,
            expected_project_id="project.rh",
            expected_canonical_authority=deep_thaw(authority.authority_document),
        )
        reopened.verify_integrity()
        first_blob_path = EvidenceCAS(fixture.store.paths).path_for_digest(
            first_verified.blob_sha256
        )
        first_blob_path.chmod(0o600)
        first_blob_path.unlink()
        with self.assertRaises(EvidenceStoreError) as captured:
            reopened.verify_integrity()
        self.assertEqual(captured.exception.code, "blob_missing")

    def test_runtime_bootstrap_cannot_inject_candidate_document(self) -> None:
        fixture, _candidate, _verified = (
            autonomous_loop_store_bound_candidate_fixture(self)
        )
        document = mission_bundle_document()
        from research_core.mission_model import validate_mission_bundle

        validated = validate_mission_bundle(document)
        self.assertTrue(validated.ok, validated.failure)
        assert validated.value is not None
        with self.assertRaisesRegex(ValueError, "issuer-owned Candidate registration"):
            fixture.store.persist_mission_runtime_bundle(
                validated.value,
                lease=fixture.lease,
                command_id="candidate.bootstrap.bypass",
                actor="candidate-store-test",
                **fixture.preconditions(),
            )

    def test_missing_producing_cas_bytes_leave_candidate_state_empty(self) -> None:
        fixture, candidate, verified = (
            autonomous_loop_store_bound_candidate_fixture(self)
        )
        blob_path = EvidenceCAS(fixture.store.paths).path_for_digest(
            verified.blob_sha256
        )
        blob_path.chmod(0o600)
        blob_path.unlink()
        with self.assertRaises(EvidenceStoreError) as captured:
            self._register(
                fixture,
                candidate,
                command_id="candidate.register.missing-cas",
            )
        self.assertEqual(captured.exception.code, "blob_missing")
        snapshot = fixture.store.read_mission_runtime_snapshot()
        self.assertEqual(snapshot.mission_bundle.document["candidates"], ())
        self.assertIsNone(
            fixture.store.get_head(
                TypedWorkspaceId(IdentityKind.CANDIDATE, "candidate.1")
            )
        )

    def test_full_rh_false_label_requires_exact_open_a1_before_registration(
        self,
    ) -> None:
        fixture, candidate, _verified = (
            autonomous_loop_store_bound_candidate_fixture(self, full_rh=True)
        )
        self.assertTrue(candidate.document["full_rh_case"])
        with self.assertRaisesRegex(StaleCommandError, "purported-complete A1"):
            self._register(
                fixture,
                candidate,
                command_id="candidate.register.full-rh.missing-a1",
            )
        self.assertEqual(
            fixture.store.read_mission_runtime_snapshot().mission_bundle.document[
                "candidates"
            ],
            (),
        )

        package, _bundle = autonomous_loop_commit_candidate_a1_intake(
            fixture,
            candidate,
        )
        _snapshot, _certificate, outcome = self._register(
            fixture,
            candidate,
            command_id="candidate.register.full-rh",
        )
        self.assertFalse(outcome.replayed)
        binding = fixture.store.read_candidate_a1_binding(
            candidate_id=str(candidate.document["candidate_id"]),
            candidate_revision=int(candidate.document["revision"]),
            candidate_digest=candidate.digest_sha256,
        )
        binding.verify_issued()
        self.assertEqual(binding.package_digest, package.package_digest)
        self.assertEqual(binding.artifact_digest, candidate.digest_sha256)
        self.assertEqual(binding.hold_lifecycle, "open")
        self.assertIsNone(binding.resolution_id)
        open_snapshot = fixture.store.read_mission_runtime_snapshot()
        open_routes = open_snapshot.research_control.source_snapshot.document[
            "admission_a1_routes"
        ]
        self.assertEqual(len(open_routes), 1)
        self.assertEqual(open_routes[0]["hold_id"], binding.hold_id)
        with self.assertRaisesRegex(StaleCommandError, "not durably resolved"):
            fixture.store.read_candidate_a1_binding(
                candidate_id=str(candidate.document["candidate_id"]),
                candidate_revision=int(candidate.document["revision"]),
                candidate_digest=candidate.digest_sha256,
                require_resolved=True,
            )
        fixture.store.verify_integrity()

    def test_resolved_binding_is_decision_bound_and_guard_holds_writer_lock(
        self,
    ) -> None:
        admission = autonomous_loop_public_full_rh_admission_fixture(self)
        fixture = admission.fixture
        candidate = admission.candidate
        decision = admission.decision
        resolved = admission.resolved_a1_binding
        self.assertEqual(
            admission.case.document["preparer"]["context_id"],
            admission.case_output.context_id,
        )
        self.assertEqual(
            {
                review.document["review_role"]: review.document["reviewer"][
                    "context_id"
                ]
                for review in admission.reviews
            },
            {
                output.value.document["review_role"]: output.context_id
                for output in admission.review_outputs
            },
        )
        all_context_ids = {
            admission.producer_output.context_id,
            admission.case_output.context_id,
            *(output.context_id for output in admission.review_outputs),
            admission.decision_output.context_id,
        }
        self.assertEqual(len(all_context_ids), 8)
        self.assertEqual(
            fixture.store.read_admission_case(
                case_id=admission.case.document["case_id"],
                repo_root=fixture.repo_root,
            ).digest_sha256,
            admission.case.digest_sha256,
        )
        self.assertEqual(
            fixture.store.read_admission_decision(
                decision_id=decision.document["decision_id"],
                repo_root=fixture.repo_root,
            ).digest_sha256,
            decision.digest_sha256,
        )
        self.assertEqual(resolved.hold_lifecycle, "resolved")
        self.assertEqual(
            resolved.resolution_authorization[
                "resolution_authorization_digest"
            ],
            decision.digest_sha256,
        )
        self.assertEqual(
            resolved.resolution_authorization["review_context_id"],
            decision.document["admitter"]["context_id"],
        )
        resolved.verify_issued()
        resolved_snapshot = fixture.store.read_mission_runtime_snapshot()
        self.assertEqual(
            resolved_snapshot.research_control.source_snapshot.document[
                "admission_a1_routes"
            ],
            (),
        )
        connection = sqlite3.connect(fixture.store.paths.database)
        try:
            original_resolution = connection.execute(
                "SELECT resolution_json FROM hold_resolution WHERE hold_id = ?",
                (resolved.hold_id,),
            ).fetchone()
            self.assertIsNotNone(original_resolution)
            assert original_resolution is not None
            connection.execute(
                "UPDATE hold_resolution SET resolution_json = '{}' WHERE hold_id = ?",
                (resolved.hold_id,),
            )
            connection.commit()
            with self.assertRaisesRegex(
                WorkspaceIntegrityError,
                "does not bind its exact persisted Decision",
            ):
                fixture.store.read_mission_runtime_snapshot()
            connection.execute(
                "UPDATE hold_resolution SET resolution_json = ? WHERE hold_id = ?",
                (str(original_resolution[0]), resolved.hold_id),
            )
            connection.commit()
        finally:
            connection.close()
        with fixture.store.hold_resolved_candidate_a1_binding(
            candidate_id=str(candidate.document["candidate_id"]),
            candidate_revision=int(candidate.document["revision"]),
            candidate_digest=candidate.digest_sha256,
        ) as guarded:
            self.assertEqual(guarded.to_mapping(), resolved.to_mapping())
            self.assertEqual(guarded.digest_sha256, resolved.digest_sha256)
            contender = sqlite3.connect(
                fixture.store.paths.database,
                timeout=0,
            )
            try:
                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    contender.execute("BEGIN IMMEDIATE")
            finally:
                contender.close()
        self._persist_intersecting_a2(fixture, resolved)
        with self.assertRaisesRegex(StaleCommandError, "intersects an unresolved A2"):
            fixture.store.read_candidate_a1_binding(
                candidate_id=str(candidate.document["candidate_id"]),
                candidate_revision=int(candidate.document["revision"]),
                candidate_digest=candidate.digest_sha256,
                require_resolved=True,
            )
        with self.assertRaisesRegex(StaleCommandError, "intersects an unresolved A2"):
            with fixture.store.hold_resolved_candidate_a1_binding(
                candidate_id=str(candidate.document["candidate_id"]),
                candidate_revision=int(candidate.document["revision"]),
                candidate_digest=candidate.digest_sha256,
            ):
                self.fail("A2-contaminated Candidate binding must not be yielded")


if __name__ == "__main__":
    unittest.main()
