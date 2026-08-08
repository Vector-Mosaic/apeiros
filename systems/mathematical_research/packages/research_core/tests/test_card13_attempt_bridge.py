from __future__ import annotations

import hashlib
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from systems.workstation_control.packages.research_attempt_adapter import (  # noqa: E402
    AttemptJournal,
    AttemptState,
    FakeAttemptProvider,
    FakeProviderBackend,
    FakeSourceVerifier,
    OutputArtifact,
    ProviderObservation,
    ProviderState,
    QualificationScope,
    ResearchAttemptAdapter,
    sha256_file,
)
from systems.workstation_control.packages.research_attempt_adapter.errors import (  # noqa: E402
    ResearchAttemptAdapterError,
)

from research_core.card13_attempt_bridge import (  # noqa: E402
    AttemptRuntimeBinding,
    Card13AttemptBridge,
    Card13AttemptBridgeError,
)
from research_core.card13_contract import (  # noqa: E402
    card13_semantic_intent_digest,
    discovery_fitness_configuration_digest,
    discovery_fitness_manifest_digest,
    freeze_discovery_fitness_contracts,
)
from research_core.card13_lifecycle import (  # noqa: E402
    Card13Action,
    Card13AuthorizationScope,
    Card13LifecycleController,
    Card13Posture,
    Card13LifecycleWorkspacePort,
    CoordinationDispatchScope,
    CoordinationOwner,
    SemanticCoordinationEpoch,
    build_card13_authorization,
)
from research_core.json_support import canonical_json_bytes  # noqa: E402
from research_core.card13_qualification import (  # noqa: E402
    ArmSealHandle,
    ArmSealStage,
    Card13QualificationCoordinator,
    CaseBarrierHandle,
    MissionSupportArm,
    QualificationCasePlan,
    build_card13_qualification_plan,
)
from research_core.workspace_paths import WorkspacePaths  # noqa: E402
from research_core.workspace_store import WorkspaceStore  # noqa: E402
NOW = datetime(2026, 8, 8, 12, 0, tzinfo=timezone.utc)
COMMIT = "d" * 40


def digest(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


class FakeSealingPort:
    def seal_preselection(self, arm):
        return ArmSealHandle(
            arm_key=arm.arm_key,
            stage=ArmSealStage.PRESELECTION,
            seal_digest=digest(f"preselection:{arm.arm_key}"),
        )

    def seal_output(self, seal, *, output_digest):
        return ArmSealHandle(
            arm_key=seal.arm_key,
            stage=ArmSealStage.OUTPUT,
            seal_digest=digest(f"output:{seal.arm_key}:{output_digest}"),
        )

    def seal_post_disposition(self, seal, *, disposition_digest):
        return ArmSealHandle(
            arm_key=seal.arm_key,
            stage=ArmSealStage.POST_DISPOSITION,
            seal_digest=digest(f"post:{seal.arm_key}:{disposition_digest}"),
        )

    def close_case_barrier(self, case, *, seals):
        return CaseBarrierHandle(
            case_id=case.case_id,
            barrier_digest=digest(f"barrier:{case.case_id}"),
        )


class BridgeFixture:
    def __init__(self, *, scope: QualificationScope = QualificationScope.NONSECRET):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.work = self.root / "work"
        self.work.mkdir()
        self.output = self.root / "outputs"
        self.output.mkdir()
        self.case_ids = tuple(f"case.{index}" for index in range(1, 9))
        self.arm_ids = ("arm.minimal", "arm.orthogonal")
        self.context_digests = {
            "arm.minimal": digest("context:minimal"),
            "arm.orthogonal": digest("context:orthogonal"),
        }
        self.configuration, self.manifest = self._configuration_manifest()
        frozen = freeze_discovery_fitness_contracts(
            self.configuration,
            self.manifest,
            repo_root=REPO_ROOT,
        )
        if not frozen.ok or frozen.value is None:
            raise AssertionError(frozen.failure)
        self.freeze = frozen.value
        self.documents = {}
        self.runtime = {}
        cases = []
        for case_id in self.case_ids:
            arms = []
            for arm_id in self.arm_ids:
                prompt = self.root / f"{case_id}-{arm_id}.txt"
                prompt.write_text(f"sealed packet {case_id} {arm_id}\n", encoding="utf-8")
                packet_digest = sha256_file(prompt)
                preselection = digest(f"preselection:{case_id}:{arm_id}")
                raw = self._intent_document(case_id, arm_id, preselection)
                arm = MissionSupportArm(
                    case_id=case_id,
                    arm_id=arm_id,
                    session_id=raw["session_id"],
                    session_revision=raw["session_revision"],
                    packet_digest=packet_digest,
                    context_digest=self.context_digests[arm_id],
                    session_digest=digest(f"session:{case_id}:{arm_id}"),
                    execution_intent_digest=raw["semantic_intent_sha256"],
                    preselection_digest=preselection,
                )
                arms.append(arm)
                self.documents[arm.arm_key] = raw
                self.runtime[arm.arm_key] = AttemptRuntimeBinding(
                    arm_key=arm.arm_key,
                    working_directory=str(self.work),
                    prompt_path=str(prompt),
                    output_root=str(self.output),
                    qualification_scope=scope,
                )
            cases.append(
                QualificationCasePlan(
                    case_id=case_id,
                    manifest_digest=self.freeze.manifest.digest_sha256,
                    custody_digest=digest(f"custody:{case_id}"),
                    preregistered_arm_keys=tuple(arm.arm_key for arm in arms),
                    arms=tuple(arms),
                )
            )
        self.plan = build_card13_qualification_plan(
            configuration_digest=self.configuration["configuration_sha256"],
            reporting_contract_digest=self.manifest["reporting_consequence_sha256"],
            cases=cases,
        )
        self.campaign_epoch = SemanticCoordinationEpoch(
            epoch_id="epoch.campaign.1",
            sequence=1,
            owner=CoordinationOwner.CAMPAIGN,
            dispatch_scope=CoordinationDispatchScope.CAMPAIGN_INCUMBENT,
        )
        self.shadow_epoch = SemanticCoordinationEpoch(
            epoch_id="epoch.card13.2",
            sequence=2,
            owner=CoordinationOwner.SHADOW_QUALIFICATION,
            dispatch_scope=(
                CoordinationDispatchScope.CARD13_PREREGISTERED_ARMS_ONLY
            ),
            predecessor_epoch_id=self.campaign_epoch.epoch_id,
        )
        auth_scope = Card13AuthorizationScope(
            project_id="project.rh",
            operation_id="operation.card13.fixture",
            source_commit=COMMIT,
            configuration_digest=self.configuration["configuration_sha256"],
            qualification_plan_digest=self.plan.plan_digest,
            provider_id=self.configuration["provider_id"],
            provider_profile=self.configuration["provider_profile"],
            budget_digest=hashlib.sha256(
                canonical_json_bytes(self.configuration["budget_profile"])
            ).hexdigest(),
            arm_keys=self.plan.arm_keys,
        )
        self.authorization = build_card13_authorization(
            authorization_id="authorization.card13.fixture",
            task_authorization_ref="task.card13.fixture",
            scope=auth_scope,
            campaign_epoch=self.campaign_epoch,
            shadow_epoch=self.shadow_epoch,
            issued_at=NOW,
            expires_at=NOW + timedelta(hours=2),
        )
        self.workspace_store, self.workspace_lease = (
            WorkspaceStore.initialize_card13_nonsecret_qualification(
                WorkspacePaths.from_root(self.root / "lifecycle-workspace"),
                project_id=auth_scope.project_id,
                canonical_authority={"source_class": "card13-bridge-test"},
                actor="card13-qualification-coordinator",
                authorization=self.authorization,
                configuration=self.freeze.configuration,
                clock=lambda: NOW.isoformat().replace("+00:00", "Z"),
            )
        )
        lifecycle_port = Card13LifecycleWorkspacePort(
            store=self.workspace_store,
            lease=self.workspace_lease,
            actor="card13-qualification-coordinator",
            operation_id=auth_scope.operation_id,
            authorization_digest=self.authorization.authorization_digest,
        )
        self.lifecycle = Card13LifecycleController.bootstrap(
            self.authorization,
            now=NOW,
            checkpoint_store=lifecycle_port,
        )
        activation = self.lifecycle.derive_descendant(
            capability_id="capability.card13.fixture.activate",
            action=Card13Action.ACTIVATE_SHADOW,
            arm_keys=self.plan.arm_keys,
            issued_at=NOW,
            expires_at=NOW + timedelta(hours=1),
        )
        self.lifecycle.activate_shadow(activation, now=NOW)
        self.capability = self.lifecycle.derive_descendant(
            capability_id="capability.card13.fixture.dispatch",
            action=Card13Action.DISPATCH_PREREGISTERED_ARMS,
            arm_keys=self.plan.arm_keys,
            issued_at=NOW,
            expires_at=NOW + timedelta(hours=1),
        )
        self.backend = FakeProviderBackend()
        self.provider = FakeAttemptProvider(self.backend)
        self.journal = AttemptJournal(self.root / "attempts.sqlite")
        self.source_verifier = FakeSourceVerifier()
        self.adapter = ResearchAttemptAdapter(
            self.journal,
            [self.provider],
            source_verifier=self.source_verifier,
        )
        self.bridge = Card13AttemptBridge(
            repo_root=REPO_ROOT,
            attempt_adapter=self.adapter,
            freeze=self.freeze,
            plan=self.plan,
            authorization=self.authorization,
            lifecycle=self.lifecycle,
            dispatch_capability_digest=self.capability.capability_digest,
            intent_documents=self.documents,
            runtime_bindings=self.runtime,
        )
        self.coordinator = Card13QualificationCoordinator(
            plan=self.plan,
            authorization_port=self.lifecycle,
            dispatch_capability=self.capability,
            sealing_port=FakeSealingPort(),
        )

    def close(self) -> None:
        self.temp.cleanup()

    def _configuration_manifest(self):
        configuration = {
            "schema_version": 1,
            "qualification_id": "qualification.card13.fixture",
            "qualification_version": 1,
            "configuration_sha256": digest("placeholder-configuration"),
            "source_commit": COMMIT,
            "source_tree_sha256": digest("source-tree"),
            "canonical_authority_sha256": digest("canonical-authority"),
            "campaign_observation_sha256": digest("campaign-observation"),
            "process_rules_sha256": digest("process-rules"),
            "context_profiles": [
                {
                    "profile_id": "minimal",
                    "manifest_sha256": self.context_digests["arm.minimal"],
                    "treatment_sha256": digest("treatment:minimal"),
                },
                {
                    "profile_id": "orthogonal_program",
                    "manifest_sha256": self.context_digests["arm.orthogonal"],
                    "treatment_sha256": digest("treatment:orthogonal"),
                },
            ],
            "provider_id": "fake_provider",
            "provider_profile": "fake-provider.v1",
            "model_profile": "fake-model.v1",
            "tool_profile": ["read_fixture"],
            "network_policy": "denied",
            "budget_profile": {
                "attempts_per_arm": 1,
                "max_total_attempts": 16,
                "timeout_seconds": 60,
                "max_output_bytes": 65536,
                "max_cost_usd": 0,
            },
            "strategy_handling_sha256": digest("strategy-handling"),
            "review_protocol_sha256": digest("review-protocol"),
            "corpus_sha256": digest("corpus"),
            "manifest_sha256": digest("placeholder-manifest"),
            "reserve_order": list(self.case_ids),
            "operator_policy_sha256": digest("operator-policy"),
            "created_at": "2026-08-08T00:00:00Z",
            "expires_at": "2026-08-09T00:00:00Z",
            "no_effects": {
                "canonical": "none",
                "mathematical": "none",
                "strategy": "none",
                "public": "none",
                "mission_coordination": "inactive",
            },
        }
        configuration["configuration_sha256"] = (
            discovery_fitness_configuration_digest(configuration)
        )
        manifest = {
            "schema_version": 1,
            "manifest_id": "manifest.card13.fixture",
            "manifest_sha256": digest("placeholder-manifest"),
            "configuration_sha256": configuration["configuration_sha256"],
            "corpus_sha256": configuration["corpus_sha256"],
            "case_ids": list(self.case_ids),
            "arm_specs": [
                {
                    "arm_id": "arm.minimal",
                    "context_profile_id": "minimal",
                    "context_manifest_sha256": self.context_digests["arm.minimal"],
                    "session_contract_sha256": digest("session-contract:minimal"),
                    "intended_treatment_sha256": digest("treatment:minimal"),
                },
                {
                    "arm_id": "arm.orthogonal",
                    "context_profile_id": "orthogonal_program",
                    "context_manifest_sha256": self.context_digests[
                        "arm.orthogonal"
                    ],
                    "session_contract_sha256": digest("session-contract:orthogonal"),
                    "intended_treatment_sha256": digest("treatment:orthogonal"),
                },
            ],
            "matching_requirements_sha256": digest("matching"),
            "comparison_horizon_sha256": digest("horizon"),
            "prospective_predicates_sha256": digest("predicates"),
            "reporting_consequence_sha256": digest("reporting"),
            "protocol_invalidators": [
                "answer_leakage",
                "early_reveal",
                "cross_arm_contamination",
                "post_hoc_rubric",
                "unmatched_arm",
                "omitted_no_result",
                "best_of_repetition",
                "self_adjudication",
                "duplicate_as_diversity",
                "authority_leakage",
                "configuration_drift",
                "holdout_replacement",
            ],
            "mandatory_case_ids": list(self.case_ids),
            "reserve_order": list(self.case_ids),
            "frozen_at": "2026-08-08T00:00:00Z",
        }
        manifest["manifest_sha256"] = discovery_fitness_manifest_digest(manifest)
        configuration["manifest_sha256"] = manifest["manifest_sha256"]
        return configuration, manifest

    def _intent_document(self, case_id, arm_id, preselection):
        raw = {
            "schema_version": 2,
            "kind": "research_session_execution_intent",
            "adapter_state": "card13_shadow_active",
            "dispatch_authorized": True,
            "coordination_mode": "mission_shadow_qualification",
            "topology": "mission_support",
            "intent_id": f"intent.{case_id}.{arm_id}",
            "project_id": "project.rh",
            "coordination_epoch": "epoch.card13.2",
            "campaign_quiescence_sha256": digest("campaign-quiescence"),
            "mission_id": "mission.card13.fixture",
            "mission_revision": 1,
            "authorization_sha256": digest("upstream-session-authorization"),
            "control_revision": 1,
            "context_id": f"context.{case_id}.{arm_id}",
            "context_revision": 1,
            "session_id": f"session.{case_id}.{arm_id}",
            "session_revision": 1,
            "support_function": "known_mathematics_qualification",
            "input_references": [],
            "source_commit": COMMIT,
            "source_tree_sha256": self.configuration["source_tree_sha256"],
            "configuration_sha256": self.configuration["configuration_sha256"],
            "manifest_sha256": self.manifest["manifest_sha256"],
            "case_id": case_id,
            "arm_id": arm_id,
            "preselection_sha256": preselection,
            "semantic_intent_sha256": digest("placeholder-intent"),
            "requested_action": "execute_preregistered_qualification_arm",
            "role": "generator",
            "question_sha256": digest(f"question:{case_id}"),
            "output_contract_sha256": digest("output-contract"),
            "allowed_tools": list(self.configuration["tool_profile"]),
            "network_policy": "denied",
            "network_allowlist": [],
            "provider_id": self.configuration["provider_id"],
            "provider_profile": self.configuration["provider_profile"],
            "model_profile": self.configuration["model_profile"],
            "sandbox_policy": "read-only",
            "resource_request": {
                "vcpu": 1,
                "memory_mb": 512,
                "disk_mb": 128,
                "timeout_seconds": 60,
                "max_output_bytes": 65536,
            },
            "cancellation_policy": {
                "authorization_bound": True,
                "coordination_epoch_bound": True,
                "on_pause": "request_cancel",
                "on_revoke": "request_cancel",
                "retry_on_unknown": False,
            },
            "result_schema_version": 2,
            "created_at": "2026-08-08T00:01:00Z",
            "canonical_effect": "none",
            "mathematical_effect": "none",
            "strategy_effect": "none",
        }
        raw["semantic_intent_sha256"] = card13_semantic_intent_digest(raw)
        return raw


class Card13AttemptBridgeTests(unittest.TestCase):
    def test_partial_matrix_failure_aborts_every_bound_attempt_before_returning(self):
        fixture = BridgeFixture()
        try:
            class FailAfterSecondSubmit:
                def __init__(self, bridge):
                    self.bridge = bridge
                    self.count = 0

                def submit(self, arm, *, authorization_capability_digest, now):
                    receipt = self.bridge.submit(
                        arm,
                        authorization_capability_digest=(
                            authorization_capability_digest
                        ),
                        now=now,
                    )
                    self.count += 1
                    if self.count == 2:
                        raise RuntimeError("synthetic post-launch failure")
                    return receipt

                def abort_dispatch(self, *, reason, now):
                    return self.bridge.abort_dispatch(reason=reason, now=now)

            with self.assertRaisesRegex(RuntimeError, "post-launch failure"):
                fixture.coordinator.dispatch_all(
                    FailAfterSecondSubmit(fixture.bridge),
                    now=NOW,
                )
            self.assertEqual(fixture.coordinator.posture.value, "blocked")
            self.assertEqual(fixture.lifecycle.snapshot.posture, Card13Posture.PAUSED)
            self.assertFalse(fixture.lifecycle.snapshot.launch_allowed)
            self.assertEqual(fixture.backend.launch_calls, 2)
            self.assertEqual(fixture.backend.cancel_calls, 2)
            self.assertEqual(
                tuple(
                    fixture.journal.get_attempt(item.attempt_id).state
                    for item in fixture.lifecycle.snapshot.dispatch_bindings
                ),
                (AttemptState.FENCED, AttemptState.FENCED),
            )
        finally:
            fixture.close()

    def test_complete_frozen_matrix_persists_before_launch_and_admits_outputs(self):
        fixture = BridgeFixture()
        try:
            observed = []

            def on_launch(request):
                lifecycle_binding = next(
                    item
                    for item in fixture.lifecycle.snapshot.dispatch_bindings
                    if item.attempt_id == request.attempt_id
                )
                observed.append(
                    (
                        fixture.journal.get_attempt(request.attempt_id).state,
                        lifecycle_binding.arm_key,
                    )
                )

            fixture.backend.on_launch = on_launch
            with self.assertRaises(Card13AttemptBridgeError) as incomplete:
                _ = fixture.bridge.attempt_collection_sha256
            self.assertEqual(
                incomplete.exception.code, "attempt_collection_incomplete"
            )
            fixture.coordinator.dispatch_all(fixture.bridge, now=NOW)
            self.assertEqual(len(fixture.bridge.attempt_ids), 16)
            self.assertEqual(len(set(fixture.bridge.attempt_ids)), 16)
            self.assertEqual(
                observed,
                [
                    (AttemptState.LAUNCH_REQUESTED, arm_key)
                    for arm_key in fixture.plan.arm_keys
                ],
            )
            self.assertEqual(
                fixture.lifecycle.snapshot.dispatch_bindings,
                fixture.bridge.dispatch_bindings,
            )
            self.assertEqual(fixture.backend.launch_calls, 16)
            self.assertEqual(fixture.source_verifier.calls, 16)
            self.assertEqual(len(fixture.bridge.attempt_collection_sha256), 64)

            admissions = []
            for attempt_id in fixture.bridge.attempt_ids:
                record = fixture.journal.get_attempt(attempt_id)
                output_dir = Path(fixture.adapter.output_directory(record))
                output_dir.mkdir(parents=True, exist_ok=True)
                artifact_path = output_dir / "result.txt"
                artifact_path.write_text(
                    f"sealed result for {attempt_id}\n", encoding="utf-8"
                )
                fixture.provider.set_observation(
                    attempt_id,
                    ProviderObservation(
                        provider_id=fixture.provider.provider_id,
                        provider_ref=f"fake:{attempt_id}",
                        state=ProviderState.SUCCEEDED,
                        detail_code="fake_succeeded",
                        exit_code=0,
                        artifacts=(
                            OutputArtifact(
                                name="result",
                                path=str(artifact_path),
                                sha256=sha256_file(artifact_path),
                                size_bytes=artifact_path.stat().st_size,
                            ),
                        ),
                    ),
                )
                admissions.append(
                    fixture.bridge.ingest_eligible_result(
                        fixture.coordinator, attempt_id
                    )
                )
            self.assertTrue(all(item.admitted for item in admissions))
            self.assertEqual(len(fixture.coordinator.release_semantic_outputs()), 16)

            first = fixture.bridge.attempt_ids[0]
            record = fixture.journal.get_attempt(first)
            late_path = Path(fixture.adapter.output_directory(record)) / "late.txt"
            late_path.write_text("late evidence\n", encoding="utf-8")
            fixture.adapter.ingest_observation(
                first,
                ProviderObservation(
                    provider_id=fixture.provider.provider_id,
                    provider_ref=f"fake:{first}",
                    state=ProviderState.SUCCEEDED,
                    detail_code="fake_late",
                    exit_code=0,
                    artifacts=(
                        OutputArtifact(
                            name="late_result",
                            path=str(late_path),
                            sha256=sha256_file(late_path),
                            size_bytes=late_path.stat().st_size,
                        ),
                    ),
                ),
            )
            late = fixture.bridge.evidence_only_events(first)
            self.assertTrue(any(item.event_type == "late_result" for item in late))
        finally:
            fixture.close()

    def test_unknown_and_byte_identical_retry_remain_evidence_only(self):
        fixture = BridgeFixture()
        try:
            fixture.backend.next_launch_error = "unknown"
            fixture.coordinator.dispatch_all(fixture.bridge, now=NOW)
            first = fixture.bridge.attempt_ids[0]
            unknown = fixture.bridge.ingest_eligible_result(
                fixture.coordinator, first
            )
            self.assertFalse(unknown.admitted)
            self.assertEqual(unknown.reason, "unknown_or_fenced")
            self.assertTrue(unknown.evidence_only)
            self.assertEqual(fixture.coordinator.buffered_result_count, 0)

            second = fixture.bridge.attempt_ids[1]
            running = fixture.journal.get_attempt(second)
            fixture.provider.set_observation(
                second,
                ProviderObservation(
                    provider_id=fixture.provider.provider_id,
                    provider_ref=f"fake:{second}",
                    state=ProviderState.FAILED,
                    detail_code="fake_failed",
                    exit_code=1,
                ),
            )
            failed = fixture.adapter.reconcile(second)
            self.assertEqual(failed.state, AttemptState.FAILED)
            retry = fixture.bridge.retry_byte_identical(second)
            self.assertNotEqual(retry.attempt_id, running.attempt_id)
            self.assertEqual(retry.attempt_sequence, running.attempt_sequence + 1)
            self.assertEqual(retry.intent.binding_digest, running.intent.binding_digest)
            retry_admission = fixture.bridge.ingest_eligible_result(
                fixture.coordinator, retry.attempt_id
            )
            self.assertFalse(retry_admission.admitted)
            self.assertEqual(retry_admission.reason, "retry_evidence_only")
            self.assertTrue(retry_admission.evidence_only)
            self.assertNotIn(retry.attempt_id, fixture.bridge.attempt_ids)
        finally:
            fixture.close()

    def test_semantic_admission_rehashes_the_journal_sealed_artifact(self):
        fixture = BridgeFixture()
        try:
            fixture.coordinator.dispatch_all(fixture.bridge, now=NOW)
            attempt_id = fixture.bridge.attempt_ids[0]
            record = fixture.journal.get_attempt(attempt_id)
            output_dir = Path(fixture.adapter.output_directory(record))
            output_dir.mkdir(parents=True, exist_ok=True)
            artifact_path = output_dir / "result.txt"
            artifact_path.write_bytes(b"trusted-result")
            fixture.provider.set_observation(
                attempt_id,
                ProviderObservation(
                    provider_id=fixture.provider.provider_id,
                    provider_ref=f"fake:{attempt_id}",
                    state=ProviderState.SUCCEEDED,
                    detail_code="fake_succeeded",
                    exit_code=0,
                    artifacts=(
                        OutputArtifact(
                            name="result",
                            path=str(artifact_path),
                            sha256=sha256_file(artifact_path),
                            size_bytes=artifact_path.stat().st_size,
                        ),
                    ),
                ),
            )
            fixture.adapter.reconcile(attempt_id)
            terminal = fixture.journal.events(attempt_id)[-1]
            sealed_path = Path(terminal.artifacts[0].path)
            sealed_path.write_bytes(b"forged-result!")
            self.assertEqual(sealed_path.stat().st_size, terminal.artifacts[0].size_bytes)

            with self.assertRaises(ResearchAttemptAdapterError) as raised:
                fixture.bridge.ingest_eligible_result(fixture.coordinator, attempt_id)
            self.assertEqual(raised.exception.code, "artifact_digest_mismatch")
            self.assertEqual(fixture.coordinator.buffered_result_count, 0)
        finally:
            fixture.close()

    def test_restricted_scope_and_freeze_drift_fail_before_provider_launch(self):
        restricted = BridgeFixture(scope=QualificationScope.RESTRICTED)
        try:
            with self.assertRaises(Card13AttemptBridgeError) as raised:
                restricted.bridge.submit(
                    restricted.plan.arms[0],
                    authorization_capability_digest=(
                        restricted.capability.capability_digest
                    ),
                    now=NOW,
                )
            self.assertEqual(raised.exception.code, "restricted_scope_unauthorized")
            self.assertEqual(restricted.backend.launch_calls, 0)
            self.assertEqual(restricted.journal.list_attempts(), [])
        finally:
            restricted.close()

        fixture = BridgeFixture()
        try:
            documents = dict(fixture.documents)
            first_key = fixture.plan.arm_keys[0]
            drifted = dict(documents[first_key])
            drifted["allowed_tools"] = ["different_tool"]
            drifted["semantic_intent_sha256"] = card13_semantic_intent_digest(
                drifted
            )
            documents[first_key] = drifted
            with self.assertRaises(Card13AttemptBridgeError) as raised:
                Card13AttemptBridge(
                    repo_root=REPO_ROOT,
                    attempt_adapter=fixture.adapter,
                    freeze=fixture.freeze,
                    plan=fixture.plan,
                    authorization=fixture.authorization,
                    lifecycle=fixture.lifecycle,
                    dispatch_capability_digest=fixture.capability.capability_digest,
                    intent_documents=documents,
                    runtime_bindings=fixture.runtime,
                )
            self.assertIn(
                raised.exception.code,
                {"intent_freeze_mismatch", "tool_profile_mismatch"},
            )
            self.assertEqual(fixture.backend.launch_calls, 0)

            documents = dict(fixture.documents)
            drifted = dict(documents[first_key])
            drifted["provider_id"] = "other_provider"
            drifted["semantic_intent_sha256"] = card13_semantic_intent_digest(
                drifted
            )
            documents[first_key] = drifted
            with self.assertRaises(Card13AttemptBridgeError) as raised:
                Card13AttemptBridge(
                    repo_root=REPO_ROOT,
                    attempt_adapter=fixture.adapter,
                    freeze=fixture.freeze,
                    plan=fixture.plan,
                    authorization=fixture.authorization,
                    lifecycle=fixture.lifecycle,
                    dispatch_capability_digest=fixture.capability.capability_digest,
                    intent_documents=documents,
                    runtime_bindings=fixture.runtime,
                )
            self.assertEqual(raised.exception.code, "intent_freeze_mismatch")
            self.assertEqual(fixture.backend.launch_calls, 0)
        finally:
            fixture.close()


if __name__ == "__main__":
    unittest.main()
