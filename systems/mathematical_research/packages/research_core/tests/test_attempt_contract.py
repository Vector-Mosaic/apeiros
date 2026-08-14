from __future__ import annotations

import hashlib
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from jsonschema import Draft202012Validator


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
WORKSTATION_PACKAGES = REPO_ROOT / "systems" / "workstation_control" / "packages"
for value in (PACKAGE_ROOT, WORKSTATION_PACKAGES, Path(__file__).resolve().parent):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from research_attempt_adapter import (  # noqa: E402
    AttemptIntent,
    AttemptJournal,
    AttemptTerminationClass,
    AttemptTerminationObservation,
    CancellationPolicy,
    EnforcementLevel,
    ExecutionFence,
    ExecutionPolicyRequirements,
    FakeAttemptProvider,
    FakeProviderBackend,
    FakeSourceVerifier,
    NetworkPolicy,
    OutputArtifact,
    ProviderObservation,
    ProviderState,
    ResearchAttemptAdapter,
    ResourceRequest,
    SandboxPolicy,
    sha256_file,
)

from research_core.attempt_contract import (  # noqa: E402
    ATTEMPT_RESULT_ENVELOPE_SCHEMA_REPO_PATH,
    ATTEMPT_RESULT_ENVELOPE_V5_SCHEMA_REPO_PATH,
    CURRENT_TERMINATION_OBSERVATION_CONTRACT,
    SESSION_EXECUTION_INTENT_SCHEMA_REPO_PATH,
    AttemptSettlementTransition,
    LegacyPreparedAttemptBinding,
    ResearchAttemptResultEnvelope,
    ResearchSessionExecutionIntent,
    decode_prepared_attempt_binding,
    derive_session_attempt_disposition_binding,
    execution_configuration_digest,
    execution_policy_requirements_digest,
    inactive_inbox_record,
    inactive_outbox_record,
    issue_attempt_settlement_transition,
    sealed_artifact_set_digest,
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


class _CurrentAttemptFixture:
    """Issue exact v5 intent/result facts through the real fake Workstation lane."""

    _PRE_EFFECT_CLASSES = {
        AttemptTerminationClass.CANCELLED_BEFORE_EFFECT,
        AttemptTerminationClass.PROVIDER_REJECTED_BEFORE_EFFECT,
        AttemptTerminationClass.FENCED_BEFORE_EFFECT,
    }

    def __init__(self, test_case: unittest.TestCase, root: Path, name: str) -> None:
        self.test_case = test_case
        self.root = root / name
        self.root.mkdir()
        self.work = self.root / "work"
        self.work.mkdir()
        self.output = self.root / "output"
        self.prompt = self.root / "prompt.txt"
        self.prompt.write_bytes(b"exact current attempt prompt\n")
        self.backend = FakeProviderBackend()
        self.provider = FakeAttemptProvider(self.backend)
        self.journal = AttemptJournal(self.root / "attempts.sqlite")
        self.adapter = ResearchAttemptAdapter(
            self.journal,
            [self.provider],
            source_verifier=FakeSourceVerifier(),
        )
        capability = self.provider.input_capability(
            "fake-provider.v1",
            "fake-model.v1",
        )
        self.intent_document = self._intent_document(capability.digest)
        validated = validate_session_execution_intent(
            self.intent_document,
            repo_root=REPO_ROOT,
        )
        test_case.assertTrue(validated.ok, validated.failure)
        self.intent = validated.value
        self.workstation_intent = AttemptIntent(
            intent_id=self.intent_document["intent_id"],
            intent_digest=self.intent.digest_sha256,
            project_id=self.intent_document["project_id"],
            project_digest=self.intent_document["project_digest"],
            mission_id=self.intent_document["mission_id"],
            mission_digest=self.intent_document["mission_digest"],
            branch_id=self.intent_document["branch_id"],
            branch_digest=self.intent_document["branch_digest"],
            strategy_id=self.intent_document["strategy_id"],
            strategy_digest=self.intent_document["strategy_digest"],
            session_id=self.intent_document["session_id"],
            session_digest=self.intent_document["session_digest"],
            context_id=self.intent_document["context_id"],
            context_digest=self.intent_document["context_digest"],
            semantic_work_unit_id=self.intent_document["semantic_work_unit_id"],
            semantic_work_unit_digest=self.intent_document[
                "semantic_work_unit_digest"
            ],
            configuration_id=self.intent_document["configuration_id"],
            configuration_digest=self.intent_document["configuration_digest"],
            coordination_id=self.intent_document["coordination_id"],
            coordination_digest=self.intent_document["coordination_digest"],
            authorization_id=self.intent_document["authorization_id"],
            authorization_digest=self.intent_document["authorization_digest"],
            source_commit=self.intent_document["source_commit"],
            source_digest=self.intent_document["source_tree_sha256"],
            provider_id=self.intent_document["provider_id"],
            provider_profile=self.intent_document["provider_profile"],
            model_profile=self.intent_document["model_profile"],
            reasoning_effort=self.intent_document["reasoning_effort"],
            sandbox_policy=SandboxPolicy.READ_ONLY,
            resource_request=ResourceRequest(
                **self.intent_document["resource_request"]
            ),
            allowed_tools=tuple(self.intent_document["allowed_tools"]),
            network_policy=NetworkPolicy.DENIED,
            network_allowlist=(),
            cancellation_policy=CancellationPolicy(),
            execution_policy_requirements=ExecutionPolicyRequirements(
                resource_minimum=EnforcementLevel.HARD,
                tool_minimum=EnforcementLevel.HARD,
                network_minimum=EnforcementLevel.HARD,
                sandbox_minimum=EnforcementLevel.HARD,
            ),
            execution_policy_sha256=self.intent_document[
                "execution_policy_sha256"
            ],
            context_composition_policy_sha256=self.intent_document[
                "context_composition_policy_sha256"
            ],
            provider_input_capability_sha256=self.intent_document[
                "provider_input_capability_sha256"
            ],
            source_attachments=(),
            working_directory=str(self.work),
            prompt_path=str(self.prompt),
            prompt_digest=self.intent_document["prompt_digest"],
            output_root=str(self.output),
        )
        self.fence = ExecutionFence(
            fence_id=self.intent_document["provider_fence_id"],
            provider_id=self.intent_document["provider_id"],
            coordination_id=self.intent_document["coordination_id"],
            coordination_digest=self.intent_document["coordination_digest"],
            authorization_id=self.intent_document["authorization_id"],
            authorization_digest=self.intent_document["authorization_digest"],
            source_commit=self.intent_document["source_commit"],
            source_digest=self.intent_document["source_tree_sha256"],
        )
        self.adapter.install_fence(self.fence)

    @staticmethod
    def _digest(label: str) -> str:
        return hashlib.sha256(label.encode("utf-8")).hexdigest()

    def _intent_document(self, capability_digest: str) -> dict:
        label = self.root.name
        document = {
            "schema_version": 5,
            "kind": "research_session_execution_intent",
            "intent_id": f"intent.{label}",
            "project_id": "project.rh",
            "project_digest": self._digest(f"{label}.project"),
            "coordination_id": f"coordination.{label}",
            "coordination_digest": self._digest(f"{label}.coordination"),
            "mission_id": f"mission.{label}",
            "mission_digest": self._digest(f"{label}.mission"),
            "mission_revision": 1,
            "authorization_id": f"authorization.{label}",
            "authorization_digest": self._digest(f"{label}.authorization"),
            "authorization_revision": 1,
            "control_revision": 1,
            "topology": "branch_work",
            "session_function": "independent_derivation",
            "input_references": [],
            "strategy_id": f"strategy.{label}",
            "strategy_digest": self._digest(f"{label}.strategy"),
            "strategy_revision": 1,
            "branch_id": f"branch.{label}",
            "branch_digest": self._digest(f"{label}.branch"),
            "branch_revision": 1,
            "context_id": f"context.{label}",
            "context_digest": self._digest(f"{label}.context"),
            "context_revision": 1,
            "session_id": f"session.{label}",
            "session_digest": self._digest(f"{label}.session"),
            "session_revision": 1,
            "semantic_work_unit_id": f"work-unit.{label}",
            "semantic_work_unit_digest": self._digest(f"{label}.work-unit"),
            "configuration_id": f"configuration.{label}",
            "configuration_digest": "0" * 64,
            "candidate_revisions": [
                {"candidate_id": f"candidate.{label}", "revision": 1}
            ],
            "explicit_no_candidate": False,
            "source_commit": "c" * 40,
            "source_tree_sha256": self._digest(f"{label}.source"),
            "semantic_intent_sha256": "0" * 64,
            "requested_action": "execute_session",
            "role": "independent_derivation",
            "question": "exercise the exact current Attempt contract",
            "output_contract_sha256": self._digest(f"{label}.output-contract"),
            "provider_fence_id": f"fence.{label}",
            "provider_id": "fake_provider",
            "provider_profile": "fake-provider.v1",
            "model_profile": "fake-model.v1",
            "reasoning_effort": "not_applicable",
            "sandbox_policy": "read-only",
            "resource_request": {
                "vcpu": 1,
                "memory_mb": 512,
                "disk_mb": 1024,
                "timeout_seconds": 60,
                "max_output_bytes": 1024 * 1024,
            },
            "allowed_tools": ["python"],
            "network_policy": "denied",
            "network_allowlist": [],
            "cancellation_policy": {
                "authorization_bound": True,
                "coordination_bound": True,
                "on_pause": "request_cancel",
                "on_revoke": "request_cancel",
                "retry_on_unknown": False,
            },
            "execution_policy_requirements": {
                "resource_minimum": "hard",
                "tool_minimum": "hard",
                "network_minimum": "hard",
                "sandbox_minimum": "hard",
            },
            "execution_policy_sha256": self._digest(f"{label}.policy"),
            "context_composition_policy_sha256": self._digest(
                f"{label}.context-policy"
            ),
            "provider_input_capability_sha256": capability_digest,
            "source_attachments": [],
            "working_directory": str(self.work),
            "prompt_path": str(self.prompt),
            "prompt_digest": sha256_file(self.prompt),
            "output_root": str(self.output),
            "result_schema_version": 5,
            "created_at": "2026-01-01T00:00:00Z",
            "canonical_effect": "none",
            "mathematical_effect": "none",
            "strategy_effect": "none",
        }
        document["configuration_digest"] = execution_configuration_digest(document)
        document["semantic_intent_sha256"] = session_semantic_intent_digest(document)
        return document

    def prepare(self):
        return self.adapter.prepare(
            self.workstation_intent,
            fence_id=self.fence.fence_id,
        )

    def terminate(self, termination_class: AttemptTerminationClass):
        prepared = self.prepare()
        if termination_class is AttemptTerminationClass.CANCELLED_BEFORE_EFFECT:
            record = self.adapter.cancel(prepared.attempt_id)
        elif termination_class is AttemptTerminationClass.FENCED_BEFORE_EFFECT:
            record = next(
                item
                for item in self.adapter.revoke_fence(self.fence.fence_id)
                if item.attempt_id == prepared.attempt_id
            )
        else:
            if termination_class is (
                AttemptTerminationClass.PROVIDER_REJECTED_BEFORE_EFFECT
            ):
                self.backend.next_launch_error = "rejected"
            record = self.adapter.dispatch(prepared.attempt_id)
            if termination_class in {
                AttemptTerminationClass.PROVIDER_SUCCEEDED,
                AttemptTerminationClass.PROVIDER_FAILED,
            }:
                artifacts = ()
                if termination_class is AttemptTerminationClass.PROVIDER_SUCCEEDED:
                    output = Path(self.adapter.output_directory(record)) / "result.txt"
                    output.write_bytes(b"verified output\n")
                    artifacts = (
                        OutputArtifact(
                            name="result",
                            path=str(output),
                            sha256=sha256_file(output),
                            size_bytes=output.stat().st_size,
                            media_type="text/plain",
                            encoding="utf-8",
                        ),
                    )
                provider_state = (
                    ProviderState.SUCCEEDED
                    if termination_class is AttemptTerminationClass.PROVIDER_SUCCEEDED
                    else ProviderState.FAILED
                )
                self.provider.set_observation(
                    record.attempt_id,
                    ProviderObservation(
                        provider_id=self.provider.provider_id,
                        provider_ref=f"fake:{record.attempt_id}",
                        state=provider_state,
                        detail_code=f"fake_{provider_state.value}",
                        exit_code=(0 if provider_state is ProviderState.SUCCEEDED else 1),
                        artifacts=artifacts,
                    ),
                )
                record = self.adapter.reconcile(record.attempt_id)
            elif termination_class is AttemptTerminationClass.PROVIDER_CANCELLED:
                record = self.adapter.cancel(record.attempt_id)
            elif termination_class is AttemptTerminationClass.FENCED_AFTER_EFFECT:
                record = next(
                    item
                    for item in self.adapter.revoke_fence(self.fence.fence_id)
                    if item.attempt_id == record.attempt_id
                )
            elif termination_class is AttemptTerminationClass.UNKNOWN_EFFECT:
                self.backend.next_cancel_error = "unknown"
                record = self.adapter.cancel(record.attempt_id)
        observation = self.adapter.issue_attempt_termination_observation(
            record.attempt_id
        )
        self.test_case.assertIs(observation.termination_class, termination_class)
        return observation

    def fail_prepared(self, prepared):
        running = self.adapter.dispatch(prepared.attempt_id)
        self.provider.set_observation(
            running.attempt_id,
            ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{running.attempt_id}",
                state=ProviderState.FAILED,
                detail_code="fake_failed",
                exit_code=1,
            ),
        )
        failed = self.adapter.reconcile(running.attempt_id)
        return self.adapter.issue_attempt_termination_observation(failed.attempt_id)

    def result_document(self, observation=None, *, record=None) -> dict:
        events = ()
        selected = None
        lifecycle_digest = None
        raw_measurement_refs = []
        started_at = None
        finished_at = None
        receipt_sha256 = None
        if observation is None:
            if record is None:
                record = self.prepare()
            lifecycle = record.state.value
            termination_class = None
            observation_material = None
            observation_digest = None
            provider_effect = "none"
            terminal = False
            late = False
        else:
            record = self.journal.get_attempt(observation.attempt_id)
            events = tuple(self.journal.events(observation.attempt_id))
            by_sequence = {event.sequence: event for event in events}
            termination = by_sequence[observation.termination_event_sequence]
            selected = (
                by_sequence[observation.late_observation_sequence]
                if observation.late_observation_sequence is not None
                else by_sequence[observation.primary_observation_sequence]
                if observation.primary_observation_sequence is not None
                else termination
            )
            event_payload = [
                {
                    "sequence": event.sequence,
                    "attempt_id": event.attempt_id,
                    "operation_key": event.operation_key,
                    "event_type": event.event_type,
                    "state": event.state.value,
                    "recorded_at": event.recorded_at,
                    "provider_ref": event.provider_ref,
                    "provider_state": (
                        event.provider_state.value
                        if event.provider_state is not None
                        else None
                    ),
                    "detail_code": event.detail_code,
                    "evidence_only": event.evidence_only,
                    "exit_code": event.exit_code,
                    "artifacts": [item.as_dict() for item in event.artifacts],
                }
                for event in events
            ]
            lifecycle_bytes = canonical_json_bytes(
                {
                    "schema": (
                        "mathematical_research.workstation_lifecycle_evidence.v1"
                    ),
                    "attempt_id": observation.attempt_id,
                    "events": event_payload,
                }
            )
            lifecycle_digest = hashlib.sha256(lifecycle_bytes).hexdigest()
            lifecycle = observation.attempt_state.value
            termination_class = observation.termination_class
            observation_material = observation.as_dict()
            observation_digest = observation.digest
            provider_effect = {
                "none": "none",
                "known": "known_terminal",
                "unknown": "unknown",
            }[observation.provider_effect_certainty.value]
            terminal = True
            late = observation.late_observation_sequence is not None
        pre_effect = termination_class in self._PRE_EFFECT_CLASSES
        artifacts = (
            [item.as_dict() for item in selected.artifacts]
            if selected is not None
            else []
        )
        if observation is not None:
            raw_measurement_refs = [
                {
                    "kind": "events",
                    "uri": f"workstation-journal://{record.attempt_id}/events",
                    "sha256": lifecycle_digest,
                    "byte_length": len(lifecycle_bytes),
                },
                *(
                    {
                        "kind": "final_output",
                        "uri": (
                            "workstation-artifact://"
                            f"{record.attempt_id}/{artifact.sha256}"
                        ),
                        "sha256": artifact.sha256,
                        "byte_length": artifact.size_bytes,
                    }
                    for artifact in selected.artifacts
                ),
            ]
            launch_event = next(
                (event for event in events if event.event_type == "launch_requested"),
                None,
            )
            started_at = (
                None
                if pre_effect
                else launch_event.recorded_at
                if launch_event is not None
                else None
            )
            finished_at = termination.recorded_at
            receipt_sha256 = hashlib.sha256(
                canonical_json_bytes(
                    {
                        "attempt_id": record.attempt_id,
                        "lifecycle": lifecycle,
                        "lifecycle_evidence_sha256": lifecycle_digest,
                        "sealed_artifacts": artifacts,
                    }
                )
            ).hexdigest()
        if lifecycle == "unknown":
            settlement_state = "blocked_unknown"
        elif lifecycle == "fenced" or late:
            settlement_state = "evidence_only"
        elif terminal:
            settlement_state = "eligible"
        else:
            settlement_state = "reserved"
        return {
            "schema_version": 5,
            "kind": "research_attempt_result_envelope",
            "attempt_owner": "workstation_control",
            "attempt_id": record.attempt_id,
            "attempt_chain_id": record.chain_id,
            "attempt_sequence": record.attempt_sequence,
            "retry_of_attempt_id": record.previous_attempt_id,
            "execution_intent_id": self.intent_document["intent_id"],
            "project_id": self.intent_document["project_id"],
            "mission_id": self.intent_document["mission_id"],
            "branch_id": self.intent_document["branch_id"],
            "strategy_id": self.intent_document["strategy_id"],
            "context_id": self.intent_document["context_id"],
            "session_id": self.intent_document["session_id"],
            "semantic_work_unit_id": self.intent_document[
                "semantic_work_unit_id"
            ],
            "configuration_id": self.intent_document["configuration_id"],
            "coordination_id": self.intent_document["coordination_id"],
            "coordination_digest": self.intent_document["coordination_digest"],
            "authorization_id": self.intent_document["authorization_id"],
            "authorization_digest": self.intent_document["authorization_digest"],
            "provider_fence_id": self.fence.fence_id,
            "provider_fence_digest": self.fence.binding_digest,
            "provider_id": self.intent_document["provider_id"],
            "provider_profile": self.intent_document["provider_profile"],
            "model_profile": self.intent_document["model_profile"],
            "reasoning_effort": self.intent_document["reasoning_effort"],
            "provider_attempt_ref": (
                selected.provider_ref if selected is not None else record.provider_ref
            ),
            "termination_observation_contract": (
                CURRENT_TERMINATION_OBSERVATION_CONTRACT
            ),
            "termination_observation": observation_material,
            "termination_observation_sha256": observation_digest,
            "lifecycle": lifecycle,
            "terminal": terminal,
            "late": late,
            "unknown_effect": lifecycle == "unknown",
            "provider_effect": provider_effect,
            "input_artifact_sha256": self.intent_document["source_tree_sha256"],
            "output_artifact_sha256": sealed_artifact_set_digest(artifacts),
            "receipt_sha256": receipt_sha256,
            "raw_measurement_refs": raw_measurement_refs,
            "sealed_artifacts": artifacts,
            "lifecycle_evidence_sha256": (
                lifecycle_digest or self._digest(f"{record.attempt_id}.prepared")
            ),
            "execution_policy_requirements_sha256": (
                execution_policy_requirements_digest(self.intent_document)
            ),
            "semantic_intent_sha256": self.intent_document[
                "semantic_intent_sha256"
            ],
            "started_at": started_at,
            "finished_at": finished_at,
            "settlement_state": settlement_state,
            "canonical_effect": "none",
            "mathematical_effect": "none",
            "strategy_effect": "none",
        }


class AttemptContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.intent_schema = loads_strict_json_object(
            (REPO_ROOT / SESSION_EXECUTION_INTENT_SCHEMA_REPO_PATH).read_bytes()
        )
        cls.result_schema = loads_strict_json_object(
            (REPO_ROOT / ATTEMPT_RESULT_ENVELOPE_SCHEMA_REPO_PATH).read_bytes()
        )
        cls.current_result_schema = loads_strict_json_object(
            (REPO_ROOT / ATTEMPT_RESULT_ENVELOPE_V5_SCHEMA_REPO_PATH).read_bytes()
        )
        Draft202012Validator.check_schema(cls.intent_schema)
        Draft202012Validator.check_schema(cls.result_schema)
        Draft202012Validator.check_schema(cls.current_result_schema)

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.current_root = Path(self.temporary.name).resolve()

    def current_fixture(self, name: str) -> _CurrentAttemptFixture:
        return _CurrentAttemptFixture(self, self.current_root, name)

    def test_legacy_prepared_binding_has_one_explicit_nonretry_decoder(self) -> None:
        document = {
            "kind": "prepared_attempt_binding",
            "binding_id": "binding.legacy.1",
            "intent_id": "intent.legacy.1",
            "intent_digest": "1" * 64,
            "project_id": "project.rh",
            "mission_id": "mission.legacy.1",
            "session_id": "session.legacy.1",
            "session_revision": 1,
            "attempt_id": "attempt.legacy.1",
            "attempt_chain_id": "chain.legacy.1",
            "attempt_sequence": 1,
            "fence_id": "fence.legacy.1",
            "fence_digest": "2" * 64,
            "coordination_id": "coordination.legacy.1",
            "coordination_digest": "3" * 64,
            "authorization_id": "authorization.legacy.1",
            "authorization_digest": "4" * 64,
            "prepared_record_digest": "5" * 64,
            "workstation_journal_schema_version": 4,
            "workstation_attempt_state": "prepared",
        }

        decoded = decode_prepared_attempt_binding(document)

        self.assertIs(type(decoded), LegacyPreparedAttemptBinding)
        self.assertEqual(deep_thaw(decoded.to_mapping()), document)
        partial_current = dict(document)
        partial_current["prepared_receipt_sha256"] = "6" * 64
        with self.assertRaisesRegex(ValueError, "neither the exact legacy-v6"):
            decode_prepared_attempt_binding(partial_current)

    def test_current_v5_result_schema_requires_exact_all_or_none_discriminator(
        self,
    ) -> None:
        fixture = self.current_fixture("schema_union")
        observation = fixture.terminate(AttemptTerminationClass.PROVIDER_FAILED)
        document = fixture.result_document(observation)
        validator = Draft202012Validator(self.current_result_schema)

        self.assertEqual(
            document["termination_observation_contract"],
            CURRENT_TERMINATION_OBSERVATION_CONTRACT,
        )
        self.assertFalse(list(validator.iter_errors(document)))
        accepted = validate_attempt_result_envelope(
            document,
            repo_root=REPO_ROOT,
            intent=fixture.intent,
            termination_observation=observation,
            attempt_adapter=fixture.adapter,
        )
        self.assertTrue(accepted.ok, accepted.failure)

        for omitted in (
            "termination_observation_contract",
            "termination_observation",
            "termination_observation_sha256",
        ):
            with self.subTest(omitted=omitted):
                partial = dict(document)
                partial.pop(omitted)
                self.assertTrue(list(validator.iter_errors(partial)))

        wrong_discriminator = dict(document)
        wrong_discriminator["termination_observation_contract"] = (
            "wc.research_attempt_termination_observation.v1"
        )
        self.assertTrue(list(validator.iter_errors(wrong_discriminator)))

        legacy_route = dict(document)
        for key in (
            "termination_observation_contract",
            "termination_observation",
            "termination_observation_sha256",
        ):
            legacy_route.pop(key)
        self.assertFalse(list(validator.iter_errors(legacy_route)))
        legacy = validate_attempt_result_envelope(
            legacy_route,
            repo_root=REPO_ROOT,
            intent=fixture.intent,
        )
        self.assertTrue(legacy.ok, legacy.failure)

    def test_current_nonterminal_result_has_discriminator_and_null_fact(self) -> None:
        fixture = self.current_fixture("nonterminal_null")
        prepared = fixture.prepare()
        document = fixture.result_document(record=prepared)

        self.assertEqual(document["lifecycle"], "prepared")
        self.assertFalse(document["terminal"])
        self.assertIsNone(document["termination_observation"])
        self.assertIsNone(document["termination_observation_sha256"])
        self.assertFalse(
            list(Draft202012Validator(self.current_result_schema).iter_errors(document))
        )
        accepted = validate_attempt_result_envelope(
            document,
            repo_root=REPO_ROOT,
            intent=fixture.intent,
        )
        self.assertTrue(accepted.ok, accepted.failure)

        wrong_authority = validate_attempt_result_envelope(
            document,
            repo_root=REPO_ROOT,
            intent=fixture.intent,
            attempt_adapter=fixture.adapter,
        )
        self.assertFalse(wrong_authority.ok)
        self.assertEqual(
            wrong_authority.failure.code,
            "attempt_termination_observation_invalid",
        )

    def test_current_terminal_result_requires_exact_intent_adapter_and_observation(
        self,
    ) -> None:
        fixture = self.current_fixture("exact_authority")
        observation = fixture.terminate(AttemptTerminationClass.PROVIDER_FAILED)
        document = fixture.result_document(observation)

        omitted_intent = validate_attempt_result_envelope(
            document,
            repo_root=REPO_ROOT,
            termination_observation=observation,
            attempt_adapter=fixture.adapter,
        )
        self.assertFalse(omitted_intent.ok)
        self.assertEqual(omitted_intent.failure.code, "attempt_intent_mismatch")

        wrong_type = validate_attempt_result_envelope(
            document,
            repo_root=REPO_ROOT,
            intent=object(),
            termination_observation=observation,
            attempt_adapter=fixture.adapter,
        )
        self.assertFalse(wrong_type.ok)
        self.assertEqual(wrong_type.failure.code, "attempt_intent_mismatch")

        wrong_fixture = self.current_fixture("wrong_exact_intent")
        wrong_issued_intent = validate_attempt_result_envelope(
            document,
            repo_root=REPO_ROOT,
            intent=wrong_fixture.intent,
            termination_observation=observation,
            attempt_adapter=fixture.adapter,
        )
        self.assertFalse(wrong_issued_intent.ok)
        self.assertEqual(
            wrong_issued_intent.failure.code,
            "attempt_termination_observation_invalid",
        )

        omitted_adapter = validate_attempt_result_envelope(
            document,
            repo_root=REPO_ROOT,
            intent=fixture.intent,
            termination_observation=observation,
        )
        self.assertFalse(omitted_adapter.ok)
        self.assertEqual(
            omitted_adapter.failure.code,
            "attempt_termination_observation_not_issued",
        )

        accepted = validate_attempt_result_envelope(
            document,
            repo_root=REPO_ROOT,
            intent=fixture.intent,
            termination_observation=observation,
            attempt_adapter=fixture.adapter,
        )
        self.assertTrue(accepted.ok, accepted.failure)

    def test_current_observation_is_closed_complete_and_tamper_evident(self) -> None:
        fixture = self.current_fixture("observation_tamper")
        observation = fixture.terminate(AttemptTerminationClass.PROVIDER_FAILED)
        document = fixture.result_document(observation)
        validator = Draft202012Validator(self.current_result_schema)

        for omitted in observation.as_dict():
            with self.subTest(omitted=omitted):
                incomplete = dict(document)
                incomplete_observation = dict(observation.as_dict())
                incomplete_observation.pop(omitted)
                incomplete["termination_observation"] = incomplete_observation
                self.assertTrue(list(validator.iter_errors(incomplete)))

        extra = dict(document)
        extra_observation = dict(observation.as_dict())
        extra_observation["derived_retry_authority"] = True
        extra["termination_observation"] = extra_observation
        self.assertTrue(list(validator.iter_errors(extra)))

        structural = AttemptTerminationObservation(**observation.as_dict())
        structural_result = validate_attempt_result_envelope(
            fixture.result_document(structural),
            repo_root=REPO_ROOT,
            intent=fixture.intent,
            termination_observation=structural,
            attempt_adapter=fixture.adapter,
        )
        self.assertFalse(structural_result.ok)
        self.assertEqual(
            structural_result.failure.code,
            "attempt_termination_observation_not_issued",
        )

        altered = replace(observation, event_history_sha256="0" * 64)
        altered_result = validate_attempt_result_envelope(
            fixture.result_document(altered),
            repo_root=REPO_ROOT,
            intent=fixture.intent,
            termination_observation=altered,
            attempt_adapter=fixture.adapter,
        )
        self.assertFalse(altered_result.ok)
        self.assertEqual(
            altered_result.failure.code,
            "attempt_termination_observation_not_issued",
        )

    def test_all_current_terminal_classes_bind_exact_operational_semantics(
        self,
    ) -> None:
        terminal_classes = tuple(AttemptTerminationClass)
        self.assertEqual(len(terminal_classes), 8)
        pre_effect = {
            AttemptTerminationClass.CANCELLED_BEFORE_EFFECT,
            AttemptTerminationClass.PROVIDER_REJECTED_BEFORE_EFFECT,
            AttemptTerminationClass.FENCED_BEFORE_EFFECT,
        }

        for termination_class in terminal_classes:
            with self.subTest(termination_class=termination_class.value):
                fixture = self.current_fixture(
                    f"terminal_{termination_class.value}"
                )
                observation = fixture.terminate(termination_class)
                document = fixture.result_document(observation)
                accepted = validate_attempt_result_envelope(
                    document,
                    repo_root=REPO_ROOT,
                    intent=fixture.intent,
                    termination_observation=observation,
                    attempt_adapter=fixture.adapter,
                )
                self.assertTrue(accepted.ok, accepted.failure)
                self.assertTrue(accepted.value.document["terminal"])
                self.assertEqual(
                    accepted.value.document["lifecycle"],
                    observation.attempt_state.value,
                )
                self.assertEqual(
                    accepted.value.document["termination_observation"][
                        "termination_class"
                    ],
                    termination_class.value,
                )

                if termination_class in pre_effect:
                    self.assertIsNone(document["started_at"])
                    self.assertIsNone(document["provider_attempt_ref"])
                    substituted_start = dict(document)
                    substituted_start["started_at"] = document["finished_at"]
                    blocked = validate_attempt_result_envelope(
                        substituted_start,
                        repo_root=REPO_ROOT,
                        intent=fixture.intent,
                        termination_observation=observation,
                        attempt_adapter=fixture.adapter,
                    )
                    self.assertFalse(blocked.ok)
                    substituted_provider_ref = dict(document)
                    substituted_provider_ref["provider_attempt_ref"] = (
                        f"fake:{observation.attempt_id}"
                    )
                    blocked = validate_attempt_result_envelope(
                        substituted_provider_ref,
                        repo_root=REPO_ROOT,
                        intent=fixture.intent,
                        termination_observation=observation,
                        attempt_adapter=fixture.adapter,
                    )
                    self.assertFalse(blocked.ok)

    def test_current_result_rejects_journal_evidence_artifact_and_timing_substitution(
        self,
    ) -> None:
        fixture = self.current_fixture("evidence_projection")
        observation = fixture.terminate(AttemptTerminationClass.PROVIDER_SUCCEEDED)
        document = fixture.result_document(observation)
        accepted = validate_attempt_result_envelope(
            document,
            repo_root=REPO_ROOT,
            intent=fixture.intent,
            termination_observation=observation,
            attempt_adapter=fixture.adapter,
        )
        self.assertTrue(accepted.ok, accepted.failure)

        substituted_artifact = dict(document)
        forged_artifact = dict(document["sealed_artifacts"][0])
        forged_artifact["name"] = "substituted"
        substituted_artifact["sealed_artifacts"] = [forged_artifact]
        substituted_artifact["output_artifact_sha256"] = (
            sealed_artifact_set_digest(substituted_artifact["sealed_artifacts"])
        )

        substituted_timing = dict(document)
        substituted_timing["started_at"] = document["finished_at"]

        substituted_evidence = dict(document)
        substituted_evidence["lifecycle_evidence_sha256"] = "0" * 64
        substituted_evidence["raw_measurement_refs"] = [
            dict(item) for item in document["raw_measurement_refs"]
        ]
        substituted_evidence["raw_measurement_refs"][0]["sha256"] = "0" * 64
        substituted_evidence["receipt_sha256"] = hashlib.sha256(
            canonical_json_bytes(
                {
                    "attempt_id": document["attempt_id"],
                    "lifecycle": document["lifecycle"],
                    "lifecycle_evidence_sha256": "0" * 64,
                    "sealed_artifacts": document["sealed_artifacts"],
                }
            )
        ).hexdigest()

        for name, substituted in (
            ("artifact", substituted_artifact),
            ("timing", substituted_timing),
            ("evidence", substituted_evidence),
        ):
            with self.subTest(substitution=name):
                blocked = validate_attempt_result_envelope(
                    substituted,
                    repo_root=REPO_ROOT,
                    intent=fixture.intent,
                    termination_observation=observation,
                    attempt_adapter=fixture.adapter,
                )
                self.assertFalse(blocked.ok)
                self.assertEqual(
                    blocked.failure.code,
                    "attempt_result_evidence_mismatch",
                )

    def test_current_unknown_with_late_provider_fact_stays_unknown_and_blocked(
        self,
    ) -> None:
        fixture = self.current_fixture("unknown_late")
        before_late = fixture.terminate(AttemptTerminationClass.UNKNOWN_EFFECT)
        before_document = fixture.result_document(before_late)
        before = validate_attempt_result_envelope(
            before_document,
            repo_root=REPO_ROOT,
            intent=fixture.intent,
            termination_observation=before_late,
            attempt_adapter=fixture.adapter,
        )
        self.assertTrue(before.ok, before.failure)
        self.assertEqual(
            inactive_inbox_record(before.value).semantic_settlement,
            "blocked_unknown",
        )
        blocked_disposition = derive_session_attempt_disposition_binding(
            before_late,
            attempt_adapter=fixture.adapter,
            attempt_policy={
                "schema_version": 1,
                "max_attempts": 2,
                "retryable_termination_classes": ["provider_failed"],
            },
            execution_chain_entry={
                "attempt_id": before_late.attempt_id,
                "current_disposition": None,
            },
            disposition_id="disposition.unknown",
            transition_sequence=1,
        )
        self.assertTrue(blocked_disposition.ok, blocked_disposition.failure)
        self.assertEqual(blocked_disposition.value["action"], "blocked_unknown")

        fixture.provider.set_observation(
            before_late.attempt_id,
            ProviderObservation(
                provider_id=fixture.provider.provider_id,
                provider_ref=f"fake:{before_late.attempt_id}",
                state=ProviderState.SUCCEEDED,
                detail_code="fake_succeeded",
                exit_code=0,
            ),
        )
        fixture.adapter.reconcile(before_late.attempt_id)
        after_late = fixture.adapter.issue_attempt_termination_observation(
            before_late.attempt_id
        )

        stale = validate_attempt_result_envelope(
            before_document,
            repo_root=REPO_ROOT,
            intent=fixture.intent,
            termination_observation=before_late,
            attempt_adapter=fixture.adapter,
        )
        self.assertFalse(stale.ok)
        self.assertEqual(
            stale.failure.code,
            "attempt_termination_observation_not_issued",
        )

        after_document = fixture.result_document(after_late)
        after = validate_attempt_result_envelope(
            after_document,
            repo_root=REPO_ROOT,
            intent=fixture.intent,
            termination_observation=after_late,
            attempt_adapter=fixture.adapter,
        )
        self.assertTrue(after.ok, after.failure)
        self.assertEqual(after.value.document["lifecycle"], "unknown")
        self.assertTrue(after.value.document["terminal"])
        self.assertTrue(after.value.document["late"])
        self.assertTrue(after.value.document["unknown_effect"])
        self.assertEqual(after.value.document["provider_effect"], "unknown")
        self.assertEqual(
            after.value.document["settlement_state"],
            "blocked_unknown",
        )
        retry = validate_retry_result(before.value, before.value)
        self.assertFalse(retry.ok)
        self.assertEqual(retry.failure.code, "attempt_unknown_blocks")
        recovered_disposition = derive_session_attempt_disposition_binding(
            after_late,
            attempt_adapter=fixture.adapter,
            attempt_policy={
                "schema_version": 1,
                "max_attempts": 2,
                "retryable_termination_classes": ["provider_failed"],
            },
            execution_chain_entry={
                "attempt_id": after_late.attempt_id,
                "current_disposition": None,
            },
            disposition_id="disposition.unknown.recovered",
            transition_sequence=2,
        )
        self.assertTrue(recovered_disposition.ok, recovered_disposition.failure)
        self.assertEqual(recovered_disposition.value["action"], "blocked_unknown")
        self.assertTrue(
            recovered_disposition.metrics["late_observation_evidence_only"]
        )

        late_disposition = derive_session_attempt_disposition_binding(
            after_late,
            attempt_adapter=fixture.adapter,
            attempt_policy={
                "schema_version": 1,
                "max_attempts": 2,
                "retryable_termination_classes": ["provider_failed"],
            },
            execution_chain_entry={
                "attempt_id": after_late.attempt_id,
                "current_disposition": blocked_disposition.value,
            },
            disposition_id="disposition.unknown.late",
            transition_sequence=3,
        )
        self.assertIsNone(late_disposition.failure)
        self.assertIsNone(late_disposition.value)
        self.assertTrue(late_disposition.metrics["late_observation_evidence_only"])

        mismatched_entry = derive_session_attempt_disposition_binding(
            after_late,
            attempt_adapter=fixture.adapter,
            attempt_policy={
                "schema_version": 1,
                "max_attempts": 2,
                "retryable_termination_classes": ["provider_failed"],
            },
            execution_chain_entry={
                "attempt_id": "attempt.different",
                "current_disposition": None,
            },
            disposition_id="disposition.unknown.mismatched",
            transition_sequence=3,
        )
        self.assertFalse(mismatched_entry.ok)
        self.assertEqual(
            mismatched_entry.failure.code,
            "attempt_disposition_invalid",
        )

        malformed_entry = derive_session_attempt_disposition_binding(
            after_late,
            attempt_adapter=fixture.adapter,
            attempt_policy={
                "schema_version": 1,
                "max_attempts": 2,
                "retryable_termination_classes": ["provider_failed"],
            },
            execution_chain_entry={
                "attempt_id": after_late.attempt_id,
                "current_disposition": {"action": "blocked_unknown"},
            },
            disposition_id="disposition.unknown.malformed",
            transition_sequence=3,
        )
        self.assertFalse(malformed_entry.ok)
        self.assertEqual(
            malformed_entry.failure.code,
            "attempt_disposition_invalid",
        )

        conflicting_disposition = dict(recovered_disposition.value)
        conflicting_disposition["action"] = "retry_authorized"
        conflicting_entry = derive_session_attempt_disposition_binding(
            after_late,
            attempt_adapter=fixture.adapter,
            attempt_policy={
                "schema_version": 1,
                "max_attempts": 2,
                "retryable_termination_classes": ["provider_failed"],
            },
            execution_chain_entry={
                "attempt_id": after_late.attempt_id,
                "current_disposition": conflicting_disposition,
            },
            disposition_id="disposition.unknown.conflict",
            transition_sequence=3,
        )
        self.assertFalse(conflicting_entry.ok)
        self.assertEqual(
            conflicting_entry.failure.code,
            "attempt_disposition_conflict",
        )

    def test_current_retry_is_failed_only_and_disposition_enforces_ceiling(
        self,
    ) -> None:
        fixture = self.current_fixture("retry_policy")
        first_observation = fixture.terminate(
            AttemptTerminationClass.PROVIDER_FAILED
        )
        first = validate_attempt_result_envelope(
            fixture.result_document(first_observation),
            repo_root=REPO_ROOT,
            intent=fixture.intent,
            termination_observation=first_observation,
            attempt_adapter=fixture.adapter,
        )
        self.assertTrue(first.ok, first.failure)
        policy = {
            "schema_version": 1,
            "max_attempts": 2,
            "retryable_termination_classes": ["provider_failed"],
        }
        retry_disposition = derive_session_attempt_disposition_binding(
            first_observation,
            attempt_adapter=fixture.adapter,
            attempt_policy=policy,
            execution_chain_entry={
                "attempt_id": first_observation.attempt_id,
                "current_disposition": None,
            },
            disposition_id="disposition.retry.1",
            transition_sequence=1,
        )
        self.assertTrue(retry_disposition.ok, retry_disposition.failure)
        self.assertEqual(retry_disposition.value["action"], "retry_authorized")

        retry_prepared = fixture.adapter.retry(first_observation.attempt_id)
        prepared_retry = validate_attempt_result_envelope(
            fixture.result_document(record=retry_prepared),
            repo_root=REPO_ROOT,
            intent=fixture.intent,
        )
        self.assertTrue(prepared_retry.ok, prepared_retry.failure)
        validated_retry = validate_retry_result(first.value, prepared_retry.value)
        self.assertTrue(validated_retry.ok, validated_retry.failure)

        second_observation = fixture.fail_prepared(retry_prepared)
        self.assertEqual(second_observation.attempt_sequence, 2)
        second = validate_attempt_result_envelope(
            fixture.result_document(second_observation),
            repo_root=REPO_ROOT,
            intent=fixture.intent,
            termination_observation=second_observation,
            attempt_adapter=fixture.adapter,
        )
        self.assertTrue(second.ok, second.failure)
        validated_terminal_retry = validate_retry_result(first.value, second.value)
        self.assertTrue(validated_terminal_retry.ok, validated_terminal_retry.failure)

        at_ceiling = derive_session_attempt_disposition_binding(
            second_observation,
            attempt_adapter=fixture.adapter,
            attempt_policy=policy,
            execution_chain_entry={
                "attempt_id": second_observation.attempt_id,
                "current_disposition": None,
            },
            disposition_id="disposition.retry.2",
            transition_sequence=2,
        )
        self.assertTrue(at_ceiling.ok, at_ceiling.failure)
        self.assertEqual(at_ceiling.value["action"], "terminal_operational")

        over_ceiling = derive_session_attempt_disposition_binding(
            second_observation,
            attempt_adapter=fixture.adapter,
            attempt_policy={
                "schema_version": 1,
                "max_attempts": 1,
                "retryable_termination_classes": [],
            },
            execution_chain_entry={
                "attempt_id": second_observation.attempt_id,
                "current_disposition": None,
            },
            disposition_id="disposition.over-ceiling",
            transition_sequence=2,
        )
        self.assertFalse(over_ceiling.ok)
        self.assertEqual(over_ceiling.failure.code, "attempt_policy_invalid")

        cancelled_fixture = self.current_fixture("retry_cancelled")
        cancelled_observation = cancelled_fixture.terminate(
            AttemptTerminationClass.PROVIDER_CANCELLED
        )
        cancelled = validate_attempt_result_envelope(
            cancelled_fixture.result_document(cancelled_observation),
            repo_root=REPO_ROOT,
            intent=cancelled_fixture.intent,
            termination_observation=cancelled_observation,
            attempt_adapter=cancelled_fixture.adapter,
        )
        self.assertTrue(cancelled.ok, cancelled.failure)
        rejected_retry = validate_retry_result(cancelled.value, prepared_retry.value)
        self.assertFalse(rejected_retry.ok)
        self.assertEqual(rejected_retry.failure.code, "attempt_retry_invalid")
        self.assertEqual(
            rejected_retry.failure.location,
            "original_attempt.termination_observation.termination_class",
        )

    def test_inactive_intent_is_strict_and_non_dispatching(self) -> None:
        result = validate_session_execution_intent(intent_document(), repo_root=REPO_ROOT)
        self.assertTrue(result.ok, result.failure)
        outbox = inactive_outbox_record(result.value)
        self.assertEqual(outbox.state, "inactive")
        self.assertFalse(outbox.delivery_allowed)
        self.assertFalse(result.value.document["dispatch_authorized"])
        self.assertEqual(result.value.document["coordination_mode"], "campaign_v4_incumbent")
        result.value.verify_issued()
        with self.assertRaisesRegex(ValueError, "explicit-source validation"):
            ResearchSessionExecutionIntent(
                result.value.document,
                result.value.digest_sha256,
            )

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
        result.value.verify_issued()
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
        with self.assertRaisesRegex(
            ValueError,
            "explicit-source validation",
        ):
            ResearchAttemptResultEnvelope(
                forged_document,
                hashlib.sha256(canonical_json_bytes(forged_document)).hexdigest(),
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
